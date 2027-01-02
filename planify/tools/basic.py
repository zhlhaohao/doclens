"""基础工具函数 (s02)

提供文件操作和命令执行基础工具。

所有路径操作都通过安全检查，确保工作目录不被逃逸。
命令执行具有以下安全措施：
- 危险命令过滤（rm -rf /, sudo, shutdown, 等）
- 超时保护（``PLANIFY_SHELL_TIMEOUT`` 可调，默认 120 秒；bash/powershell 统一）
  ——超时击杀**整个进程树**（不只是直接子进程）：Windows 上孙进程持有
  stdout 管道写端时，仅 kill 子进程会让 communicate() 排空管道永久阻塞
  （2026-10-05 事故：``playwright run-server`` 常驻孙进程挂起会话 38 分钟）
- 输出截断（50000 字符）
- 会话级进程登记（``kill_session_shell_procs``）：宿主「停止」可立即击杀
  该会话在跑的 shell 进程树，工具调用即刻返回——中断不再等到超时

"""

import logging
import os
import platform
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable

from ..skills.access_state import get_current_session_id
from .process_guard import check_kill_command

logger = logging.getLogger(__name__)

# shell 工具超时默认值（秒）。经 env ``PLANIFY_SHELL_TIMEOUT`` 调整（调用期
# 现读，改 .env 重启即生效）；非法/非正值回落默认。长命令的正道是改用
# background_run 后台启动 + check_background 轮询，而非调大本值硬等。
_DEFAULT_SHELL_TIMEOUT = 120


def shell_timeout() -> int:
    """读 PLANIFY_SHELL_TIMEOUT（非法/非正回落默认 120）。"""
    try:
        t = int(os.getenv("PLANIFY_SHELL_TIMEOUT", "").strip())
    except ValueError:
        return _DEFAULT_SHELL_TIMEOUT
    return t if t > 0 else _DEFAULT_SHELL_TIMEOUT


#: 工具描述里的超时占位符——构建期写占位符、发送给 LLM 前现值替换。
#: 不在 ``build_tool_registry`` 构建时直接拼死数字：该 env 是热生效配置
#: （调用期现读），构建期固化会让用户改配置后描述过期说谎。
SHELL_TIMEOUT_PLACEHOLDER = "{PLANIFY_SHELL_TIMEOUT}"


def interpolate_tool_description(description: str) -> str:
    """把工具描述里的 SHELL_TIMEOUT_PLACEHOLDER 替换为现读超时值。

    用 ``str.replace`` 而非 ``str.format``——工具描述可能含其他花括号
    （如代码示例），format 会 KeyError/误吞。
    """
    return description.replace(SHELL_TIMEOUT_PLACEHOLDER, str(shell_timeout()))


def to_tool_defs(tools):
    """注册表工具 dict 列表 → LLM Provider 的 ``Tool`` dataclass 列表。

    统一 4 处调用点（streaming/agent/subagent runner + teammate_manager）
    的相同转换逻辑；转换时对 description 做占位符现值替换（热生效）。
    惰性导入 ``Tool`` 避免模块级循环依赖（tools 包被 runner 们反向引用）。
    """
    from ..core.llm.types import Tool

    return [
        Tool(
            name=t["name"],
            description=interpolate_tool_description(t.get("description", "")),
            input_schema=t.get("input_schema", {"type": "object"}),
        )
        for t in tools
    ]


def timeout_message(residual_output: str = "") -> str:
    """超时返回文案：带实际秒数 + 引导模型改用后台工具（而非反复重试）。

    residual_output 非空时附上（截断 2000 字符）——超时前命令可能已完成
    实际工作（GIMP 案例教训：进程挂起但输出已写出），残余输出是模型
    自行诊断恢复的关键信号。
    """
    msg = (
        f"Error: Timeout ({shell_timeout()}s). For long-running commands, "
        "use background_run to start the task in the background, "
        "then check_background to poll its output."
    )
    if residual_output:
        msg += (
            f"\n\nPartial output before timeout (may contain the reason, "
            f"e.g. work already written to disk):\n{residual_output[:2000]}"
        )
    return msg


# ---------------------------------------------------------------------------
# 会话级 shell 进程登记表
#
# 动机（2026-10-05 事故复盘）：中断检查点在 LLM 流式循环里，工具执行期
# （尤其 shell 卡在常驻进程上）到不了检查点——用户「停止」只能干等超时。
# 登记表把每个会话在跑的 shell Popen 暴露给宿主（经中断 hook 调用
# kill_session_shell_procs），使停止 = 立即击杀进程树 = 工具线程即刻返回。
#
# 线程安全：web 多请求并发（每工具一线程），读写均持锁。
# session_id 为空（CLI/TUI/子代理未透传）时登记在 "" 键下，kill ""
# 即击杀无会话上下文的 shell——宿主不会这么调，注册表只是兜底不留孤儿。
# ---------------------------------------------------------------------------
_session_procs_lock = threading.Lock()
_session_procs: dict[str, set[subprocess.Popen]] = {}


def _register_session_proc(proc: subprocess.Popen) -> None:
    sid = get_current_session_id()
    with _session_procs_lock:
        _session_procs.setdefault(sid, set()).add(proc)


def _unregister_session_proc(proc: subprocess.Popen) -> None:
    sid = get_current_session_id()
    with _session_procs_lock:
        procs = _session_procs.get(sid)
        if procs is not None:
            procs.discard(proc)
            if not procs:
                _session_procs.pop(sid, None)


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    """击杀整个进程树（父 + 全部后代）——跨平台尽力而为，异常吞掉。

    Windows：taskkill /F /T /PID（杀树是原生语义）；
    Unix：进程组 killpg（shell 以 start_new_session 启动，组长 = shell），
          回退仅 kill 直接子进程。
    """
    try:
        if proc.poll() is not None:
            return  # 已退出（含此前超时路径已杀过）
        if platform.system() == "Windows":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=15,
            )
        else:
            import signal

            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (AttributeError, PermissionError, ProcessLookupError):
                proc.kill()
    except Exception:  # noqa: BLE001
        logger.debug("[shell] kill_proc_tree 兜底 proc.kill()", exc_info=True)
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass


def kill_session_shell_procs(session_id: str) -> int:
    """击杀 ``session_id`` 当前在跑的全部 shell 进程树（宿主「停止」入口）。

    只杀该会话登记的进程——并发多会话互不影响。Popen 句柄属本进程，
    进程退出与否检查可靠，无 PID 复用误杀风险。

    Returns:
        被发起击杀的进程数（含已自然退出但未摘除的，皆无副作用）。
    """
    with _session_procs_lock:
        procs = list(_session_procs.pop(session_id, ()))
    killed = 0
    for proc in procs:
        _kill_proc_tree(proc)
        killed += 1
    if killed:
        logger.info("[shell] kill_session_shell_procs(%s): 击杀 %d 个进程树",
                    session_id, killed)
    return killed


def run_shell_with_tree_kill(argv, workdir: Path, timeout: int) -> tuple[str, bool]:
    """Popen 执行 + 超时杀进程树 + 会话登记。

    替代 ``subprocess.run(..., timeout=)``：后者超时只杀直接子进程，Windows
    下孙进程持有 stdout 管道写端不退出时，内部 communicate() 排空管道
    永久阻塞（kill 后无 EOF）——本函数超时先杀树再排空，管道随全部写端
    关闭而 EOF，communicate 立即返回。

    Args:
        argv: 命令参数列表（shell=False 形态）
        workdir: 工作目录
        timeout: 超时秒数

    Returns:
        (合并输出文本, 是否超时)。超时时输出为空串（调用方给标准文案）。
    """
    is_unix = platform.system() != "Windows"
    proc = subprocess.Popen(
        argv,
        shell=False,
        cwd=str(workdir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        # Unix：新会话/进程组（组长 = shell），超时可 killpg 整组；
        # Windows：CREATE_NEW_PROCESS_GROUP 不影响 taskkill /T，不传。
        start_new_session=is_unix,
    )
    _register_session_proc(proc)
    try:
        out, err = proc.communicate(timeout=timeout)
        text = (
            out.decode("utf-8", errors="replace")
            + err.decode("utf-8", errors="replace")
        ).strip()
        return text, False
    except subprocess.TimeoutExpired:
        _kill_proc_tree(proc)
        # 杀树后全部管道写端关闭 → EOF，communicate 立即返回残留输出
        try:
            out, err = proc.communicate(timeout=15)
            text = (
                out.decode("utf-8", errors="replace")
                + err.decode("utf-8", errors="replace")
            ).strip()
        except Exception:  # noqa: BLE001
            text = ""
        return text, True
    finally:
        _unregister_session_proc(proc)


# 危险命令：单词按整词匹配（避免 "dd" 误伤 "yyyy-MM-dd"）
_DANGEROUS_WORDS = {"sudo", "shutdown", "reboot", "mkfs", "dd"}
#: 直接写设备节点（``> /dev/sda``）；``2>/dev/null`` 不算——旧规则按子串
#: ``"> /dev/"`` 匹配会把它一并拦掉（2026-12-18 会话库审计：11 条
#: ``rm -rf … 2>/dev/null`` 被误拦，agent 随即去掉重定向重发了事）。
_DEVICE_SINK = re.compile(r"(?<![0-9<>])>{1,2}\s*/dev/(?!null\b|zero\b|stdout\b|stderr\b)\S+")
#: 命令位置的 rm（行首 / ; & | ( ` 之后，或 then/do/time/exec 之后）；
#: ``git rm``、``npm rm``、``docker rm`` 不算——它们的语义由各自工具约束。
#: 捕获组 = rm 之后到下一个控制符为止的参数串。
_RM_CMD = re.compile(r"(?:^|[\n;&|(`]|\b(?:then|do|time|exec)\b)\s*rm\s+([^\n;&|)`]*)")
#: 家目录前缀：``~`` / ``$HOME`` / ``${HOME}`` / ``$USERPROFILE`` / ``%USERPROFILE%``
_HOME_PREFIX = r"(?:~|\$\{?HOME\}?|\$\{?USERPROFILE\}?|%USERPROFILE%)"
#: 禁删目标（整串匹配）。``[\\/]`` 同时接受两种分隔符。
#: 宿主数据目录**不在框架硬编码**（模块边界规则 5：引擎/框架代码中性化）——
#: 宿主通过 ``register_protected_rm_paths()`` 注入，见下。
_FORBIDDEN_RM_TARGET = re.compile(
    r"(?:"
    r"/+"                                              # / //
    r"|[A-Za-z]:(?:[\\/]+)?"                           # C: C:/ C:\
    r"|" + _HOME_PREFIX + r"(?:[\\/]+)?"               # ~ ~/ $HOME
    r"|[\\/](?:c|Users|mnt|home)(?:[\\/]+)?"           # /c /Users /mnt /home
    r"|[\\/]c[\\/]Users(?:[\\/]+)?"
    r"|[\\/]c[\\/]Users[\\/][^\\/]+(?:[\\/]+)?"        # /c/Users/<user>
    r"|[\\/](?:bin|etc|usr|var|tmp|boot|dev|proc|root)(?:[\\/]+)?"
    r"|\.git(?:[\\/]+)?"                               # .git（相对）
    r")\s*\Z"
)
#: 家目录下任意一级隐藏目录（``~/.config``、``~/.ssh`` …）整体删除——
#: 等于清掉用户配置；子路径（``~/.config/x``）不在内。
_FORBIDDEN_RM_HOME_HIDDEN = re.compile(_HOME_PREFIX + r"[\\/]+\.\w+[\\/]*\Z")
#: 宿主注入的受保护路径（相对 workdir 的目录名或家目录下的目录名）。
#: 框架自身只认 ``.git``；宿主的数据目录（名字随运行形态变化）由宿主注册。
_protected_rm_paths: tuple = (".git",)


def register_protected_rm_paths(*names: str) -> None:
    """宿主注册「rm 不得整体删除」的路径名（相对 workdir 或家目录下的一级）。

    幂等；重复注册不叠加。框架不硬编码宿主数据目录名（模块边界规则 5），
    由宿主在启动时调用本接口把自己的数据目录（开发态 / 发行态不同）注入。
    """
    global _protected_rm_paths
    merged = {_protected_rm_paths[i] for i in range(len(_protected_rm_paths))}
    merged.update(n.strip("/") for n in names if n and n.strip("/"))
    _protected_rm_paths = tuple(sorted(merged))


def _protected_path_match(t: str) -> bool:
    """``t`` 是否恰为某个受保护目录（允许前导 ``./`` 或家目录前缀）。"""
    body = re.sub(r"^(?:\.[\\/])+|^(?:" + _HOME_PREFIX + r")[\\/]+", "", t)
    return body in _protected_rm_paths


def _rm_target_forbidden(target: str) -> bool:
    """rm 的单个目标是否落在禁区。

    禁区 = 根 / 盘符根 / 家目录 / 用户目录 / 系统顶层目录 / ``.git`` /
    宿主注册的受保护目录 / 家目录下一级隐藏目录。
    只做引号剥除 + 尾部分隔符去除，**不做变量展开**——``$X`` 这类看不出
    指向的变量按「不拦」处理（拦下来会误伤正常的 ``rm -rf "$T/x"``），
    由写门禁（guard）在外层按解析后的真实路径把关。
    """
    t = target.strip().strip("\"'")
    t = re.sub(r"^\((.*)\)$", r"\1", t).strip()
    t = re.sub(r"^(?:\.[\\/])+", "", t)  # 去前导 ./
    if not t:
        return False  # 只可能来自被抹掉引号的占位 ""，不是真目标
    t = t.rstrip("\\/")
    if not t:
        return True  # 原目标全是分隔符 = 根
    if _FORBIDDEN_RM_TARGET.fullmatch(t) or _FORBIDDEN_RM_HOME_HIDDEN.fullmatch(t):
        return True
    if _protected_path_match(t):
        return True
    # ``rm -rf ../..``：相对路径一路向上到根
    if re.fullmatch(r"(?:\.\.[\\/])+\.\.", t):
        return True
    return False


def _strip_heredocs(command: str) -> str:
    """抹掉 heredoc 正文，只保留 ``<<TAG`` 那一行。

    支持 ``<<TAG`` / ``<<-TAG`` / ``<<'TAG'`` / ``<<"TAG"``；结束行是单独
    一行 ``TAG``（``<<-`` 允许前导 tab）。未闭合的 heredoc 抹到末尾。
    """
    lines = command.split("\n")
    out: list[str] = []
    i = 0
    opener = re.compile(r"<<-?\s*(['\"]?)(\w+)\1")
    while i < len(lines):
        line = lines[i]
        out.append(line)
        m = opener.search(line)
        if m:
            tag = m.group(2)
            i += 1
            while i < len(lines) and lines[i].lstrip("\t") != tag:
                i += 1
            i += 1  # 跳过结束行
            continue
        i += 1
    return "\n".join(out)


def _has_forbidden_rm_target(command: str) -> bool:
    """命令里是否存在目标落在禁区的 rm。

    先处理单/双引号：引号内**含空白或控制符**的整段抹成空串（那是字符串
    字面量，``echo "rm -rf /"``、heredoc 里的 Python 都不是在执行 rm）；
    引号内无空白的只去引号保留内容（``rm -rf "$HOME/.doclens"`` 的目标
    带引号，必须能看到）。再把 heredoc 正文（``<<TAG`` 到结束行 ``TAG``）
    整段抹掉——那是数据不是命令（``git commit -F -`` 的提交说明、
    ``python - <<'EOF'`` 的脚本正文都可能含 rm 字样）。
    """
    command = _strip_heredocs(command)

    def _unquote(m: "re.Match[str]") -> str:
        inner = m.group(1) or m.group(2) or ""
        return inner if not re.search(r"\s|[;&|()`]", inner) else '""'

    stripped = re.sub(r"\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)'", _unquote, command)
    for m in _RM_CMD.finditer(stripped):
        args = re.sub(r"\d?>>?\s*\S+", "", m.group(1))  # 去重定向
        for tok in args.split():
            if tok.startswith("-"):
                continue
            if _rm_target_forbidden(tok):
                return True
    return False


def is_dangerous_command(command: str) -> bool:
    """检查命令是否命中危险命令过滤（公共入口，宿主/测试可直接调用）

    三类规则：
    1. 整词匹配的破坏性命令（sudo / shutdown / reboot / mkfs / dd）；
    2. 输出直接写设备节点（``> /dev/sda``），``2>/dev/null`` 不算；
    3. ``rm`` 的目标落在禁区：根 / 盘符根 / 家目录 / 用户目录 / ``.git`` /
       宿主数据目录 / 家目录下一级隐藏目录。``git rm`` 等由各自工具约束。
    """
    if _DEVICE_SINK.search(command):
        return True
    if _has_forbidden_rm_target(command):
        return True
    tokens = set(command.replace(";", " ").replace("&", " ").replace("|", " ").split())
    return bool(tokens & _DANGEROUS_WORDS)


# 兼容别名（AP-22 公共化；别名定义行不属于跨模块私有 import）
_is_dangerous = is_dangerous_command


def find_bash_path() -> str:
    """查找 bash 可执行文件路径

    Windows 环境下依次尝试：
    1. 常见 Git Bash 安装路径
    2. shutil.which() 查找 PATH 中的 bash（兜底，可能命中 WSL 的 bash）
    """
    # 1. 优先匹配常见 Git Bash 安装路径（避免误用 WSL 的 bash.exe）
    possible_paths = [
        r"C:\Program Files\Git\usr\bin\bash.exe",
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files (x86)\Git\bin\bash.exe",
        os.path.expanduser(r"~\AppData\Local\Programs\Git\bin\bash.exe"),
    ]
    for path in possible_paths:
        if os.path.isfile(path):
            return path

    # 2. 兜底：PATH 查找，排除 WSL 的 bash（System32 下的 bash.exe 是 WSL 启动器）
    bash_path = shutil.which("bash") or shutil.which("bash.exe")
    if bash_path and "system32" not in bash_path.lower():
        return bash_path

    return None



# 兼容别名（AP-22 公共化；别名定义行不属于跨模块私有 import）
_shell_timeout = shell_timeout
_timeout_message = timeout_message
_find_bash_path = find_bash_path

def _find_windows_shell() -> tuple:
    """查找 Windows 原生 shell 可执行文件

    按优先级依次尝试：
    1. PowerShell 7 (pwsh.exe)
    2. Windows PowerShell 5.1 (powershell.exe)
    3. cmd.exe（必然存在）

    Returns:
        (exe_path, kind) 元组，kind ∈ {"pwsh", "powershell", "cmd"}；
        非 Windows 平台返回 None
    """
    if platform.system() != "Windows":
        return None

    # 1. PowerShell 7
    pwsh_path = shutil.which("pwsh") or shutil.which("pwsh.exe")
    if not pwsh_path:
        candidate = r"C:\Program Files\PowerShell\7\pwsh.exe"
        if os.path.isfile(candidate):
            pwsh_path = candidate
    if pwsh_path:
        return (pwsh_path, "pwsh")

    # 2. Windows PowerShell 5.1（固定在 SystemRoot 下，PATH 不一定包含）
    powershell_path = shutil.which("powershell") or shutil.which("powershell.exe")
    if not powershell_path:
        candidate = os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"),
            r"System32\WindowsPowerShell\v1.0\powershell.exe",
        )
        if os.path.isfile(candidate):
            powershell_path = candidate
    if powershell_path:
        return (powershell_path, "powershell")

    # 3. cmd 兜底
    return (os.environ.get("COMSPEC", "cmd.exe"), "cmd")


def _build_shell_argv(exe_path: str, kind: str, command: str) -> list:
    """按 shell 类型构建命令行参数

    统一强制 UTF-8 输出，避免中文系统 GBK 代码页导致解码乱码；
    PowerShell 7 同时关闭 ANSI 颜色渲染，保证输出为纯文本。
    """
    if kind in ("pwsh", "powershell"):
        wrapped = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "if ($PSStyle) { $PSStyle.OutputRendering = 'PlainText' }; "
            f"{command}"
        )
        return [exe_path, "-NoProfile", "-NonInteractive", "-Command", wrapped]
    # cmd：先切 UTF-8 代码页再执行
    return [exe_path, "/c", f"chcp 65001>nul & {command}"]


def safe_path(p: str, workdir: Path) -> Path:
    """
    安全路径解析

    将相对路径解析为绝对路径，并检查是否在工作目录内。
    防止路径遍历攻击（如 ../../../etc/passwd）。

    Args:
        p: 相对路径字符串
        workdir: 工作目录，用于限制路径

    Returns:
        解析后的绝对路径

    Raises:
        ValueError: 如果路径逃逸工作空间
    """
    path = (workdir / p).resolve()
    if not path.is_relative_to(workdir):
        raise ValueError(f"Path escapes workspace: {p}")
    return path


def _resolve_tool_path(
    path: str,
    workdir: Path,
    resolve,
    write: bool,
) -> tuple:
    """结构化工具的路径解析（含门禁注入通路）。

    Args:
        path: 工具入参路径
        workdir: 工作目录
        resolve: 门禁解析函数（guard.resolve_guarded_path）；None = 旧
            safe_path 硬拒绝行为（默认，非门禁链路保持不变）
        write: 是否写语义（门禁查写账本）

    Returns:
        (Path, None) 放行；(None, error_msg) 拒绝
    """
    if resolve is not None:
        return resolve(path, workdir, write)
    try:
        return safe_path(path, workdir), None
    except Exception as e:
        return None, f"Error: {e}".encode("utf-8", errors="replace").decode("utf-8")


def _run_bash_impl(command: str, workdir: Path) -> str:
    """
    执行 shell 命令

    在沙盒环境中执行命令，包含以下安全措施：
    - 危险命令过滤（rm -rf /, sudo, shutdown, reboot 等）
    - 超时保护（PLANIFY_SHELL_TIMEOUT，默认 120 秒，Windows/Unix 统一）
    - 输出截断（50000 字符）

    Args:
        command: 要执行的 shell 命令
        workdir: 命令执行的工作目录

    Returns:
        命令的 stdout 和 stderr，或错误信息
    """
    if _is_dangerous(command):
        return "Error: Dangerous command blocked"

    kill_block = check_kill_command(command)
    if kill_block:
        return kill_block

    try:
        workdir = Path(workdir)
        if not workdir.exists():
            workdir.mkdir(parents=True, exist_ok=True)

        # 检测 Windows 环境并使用 bash 包装命令
        if platform.system() == "Windows":
            bash_path = find_bash_path()
            if not bash_path:
                # 没有 Git Bash，回退到 Windows 原生 shell（pwsh → powershell → cmd）
                return run_powershell(command, workdir)
            # 使用 bash -c 包装命令（进程树击杀语义见 run_shell_with_tree_kill）
            text, timed_out = run_shell_with_tree_kill(
                [bash_path, "-c", command], workdir, shell_timeout()
            )
        else:
            # Unix 环境直接使用 shell
            text, timed_out = run_shell_with_tree_kill(
                ["sh", "-c", command], workdir, shell_timeout()
            )

        if timed_out:
            return timeout_message(text)
        return text[:50000] if text else "(no output)"
    except Exception as e:
        return f"Error: {str(e).encode('utf-8', errors='replace').decode('utf-8')}"


def _run_powershell_impl(command: str, workdir: Path) -> str:
    """
    执行 Windows 原生 shell 命令

    按优先级选择 shell：PowerShell 7 (pwsh) → Windows PowerShell → cmd。
    安全措施与 run_bash 一致：
    - 危险命令过滤
    - 超时保护（PLANIFY_SHELL_TIMEOUT，默认 120 秒）
    - 输出截断（50000 字符）

    Args:
        command: 要执行的命令（PowerShell 或 cmd 语法，取决于解析到的 shell）
        workdir: 命令执行的工作目录

    Returns:
        命令的 stdout 和 stderr，或错误信息
    """
    if platform.system() != "Windows":
        return "Error: powershell tool is only available on Windows"

    if _is_dangerous(command):
        return "Error: Dangerous command blocked"

    kill_block = check_kill_command(command)
    if kill_block:
        return kill_block

    shell = _find_windows_shell()
    if not shell:
        return "Error: no Windows shell found"
    exe_path, kind = shell

    try:
        workdir = Path(workdir)
        if not workdir.exists():
            workdir.mkdir(parents=True, exist_ok=True)

        argv = _build_shell_argv(exe_path, kind, command)
        text, timed_out = run_shell_with_tree_kill(argv, workdir, shell_timeout())

        if timed_out:
            return timeout_message(text)
        return text[:50000] if text else "(no output)"
    except Exception as e:
        return f"Error: {str(e).encode('utf-8', errors='replace').decode('utf-8')}"


# 审计日志：shell 工具的 call/result 按 INFO 落盘（供宿主审计）。
# 命令全文记录；结果压平换行（换行符转义为字面 \n，保单行日志可 grep）
# 并截断到 _AUDIT_RESULT_MAX_CHARS，超出以省略标记结尾——日志体积防线
# （轮转兜底之外）。
_AUDIT_RESULT_MAX_CHARS = 2000


def _audit_snippet(text: str) -> str:
    """审计片段：换行压平 + 截断标记。"""
    flat = text.replace("\r", "").replace("\n", "\\n")
    if len(flat) <= _AUDIT_RESULT_MAX_CHARS:
        return flat
    return flat[:_AUDIT_RESULT_MAX_CHARS] + f" ...(truncated, total {len(flat)} chars)"


def _audit_shell(tool: str, command: str, workdir, fn, *args):
    """shell 工具审计包装：入口记 call、出口记 result（所有路径恰好一次：
    成功 / 危险拦截 / 超时 / 异常均覆盖——拦截与错误也以 result 形态落盘）。"""
    logger.info("[audit][%s] call | cwd=%s | command=%s", tool, workdir, command)
    result = fn(*args)
    logger.info("[audit][%s] result | %s", tool, _audit_snippet(result))
    return result


def run_bash(command: str, workdir: Path) -> str:
    """执行 shell 命令（对外入口；审计包装 _run_bash_impl）。

    安全措施：危险命令过滤、超时保护（PLANIFY_SHELL_TIMEOUT，默认 120 秒）、
    输出截断（50000 字符）、call/result 审计落盘（INFO）。
    """
    return _audit_shell("bash", command, workdir, _run_bash_impl, command, workdir)


def run_powershell(command: str, workdir: Path) -> str:
    """执行 Windows 原生 shell 命令（对外入口；审计包装 _run_powershell_impl）。

    安全措施与 run_bash 一致（危险过滤 / 超时 / 截断 / 审计落盘）。
    """
    return _audit_shell("powershell", command, workdir, _run_powershell_impl, command, workdir)


# CJK 统一表意文字 + 扩展A + 兼容表意 + 日文假名 + 谚文（中文一字一词的判定范围）
_CJK_RANGES = (
    (0x4E00, 0x9FFF),    # CJK 统一表意文字
    (0x3400, 0x4DBF),    # 扩展 A
    (0xF900, 0xFAFF),    # 兼容表意
    (0x3040, 0x30FF),    # 日文假名
    (0xAC00, 0xD7AF),    # 谚文音节
)


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _CJK_RANGES)


def _make_cjk_mask() -> bytearray:
    """预计算 [0, 0x10000) BMP 的 CJK 判定掩码（一次性构建，查表 O(1)）。

    2026-10-27 性能改造：doclens scoring 热路径经 word_window →
    split_words_with_seps 逐字符调 _is_cjk（any+生成器），真实语料
    profile 实测 912 万次调用占 scoring 大头。掩码把判定降为一次
    下标访问；范围表变更需重建（当前为冻结常量）。
    """
    mask = bytearray(0x10000)
    for lo, hi in _CJK_RANGES:
        for cp in range(lo, hi + 1):
            mask[cp] = 1
    return mask


_CJK_MASK = _make_cjk_mask()


def split_words_with_seps(text: str) -> list[tuple[str, str]]:
    """切词（保留分隔符）：CJK 每字一词；非 CJK 连续段按空白切分。

    返回 (word, sep) 列表，sep 为该词后随的原始空白串（含换行/缩进）——
    切片后 join 可无损还原原文格式。序号对同一文本确定（无词典依赖）。

    注意：planify 的 read_file 已改用 offset/limit 按行分块（2026-09-17，
    ADR-0024），本函数仅供 doclens 的 read_document 词序号体系使用
    （doclens/kb_tools.py 导入，属有意的单一真相源），planify 内部勿新增消费方。
    """
    mask = _CJK_MASK
    words: list[tuple[str, str]] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        start = i
        # 快路径：掩码下标判 CJK，绕过 _is_cjk 的 any 生成器
        #（ord >= 0x10000 的非 BMP 字符按非 CJK 处理——与 _CJK_RANGES 口径一致）
        cp = ord(text[i])
        if cp < 0x10000 and mask[cp]:
            i += 1  # CJK 单字词
        else:
            while i < n and not text[i].isspace():
                cp = ord(text[i])
                if cp < 0x10000 and mask[cp]:
                    break
                i += 1
        j = i
        while j < n and text[j].isspace():
            j += 1
        words.append((text[start:i], text[i:j]))
        i = j
    return words


def join_word_slice(pairs: list[tuple[str, str]]) -> str:
    """把 (word, sep) 切片拼回文本：词间保留原始分隔符，无损还原格式。"""
    return "".join(w + s for w, s in pairs).rstrip()


# ---- 二进制守卫（2026-12-15）------------------------------------------------
# 起因：7861 定时任务「配三张图」验收时编排者对 3 张 PNG 调 read_file，当量词
# 预算按空白切词——乱码行无空白，几千字符的乱码行算 1 个词，5 万词预算在 PNG
# 上等于 80 万字符/张，三张进上下文直接把 GLM 顶到 400 [1261] prompt is too
# long。read_file 只服务文本，二进制一律拒读并指路：
#   - 图片 → inspect_image（看图通道，ADR-0073）
#   - 文档（pdf/docx/pptx/xlsx…）→ read_document
#   - 其他二进制 → bash 按需处理（file/hexdump/strings）
_BINARY_SNIFF_BYTES = 8192
_BINARY_EXT_HINT = {
    ".png": "inspect_image",
    ".jpg": "inspect_image",
    ".jpeg": "inspect_image",
    ".webp": "inspect_image",
    ".gif": "inspect_image",
    ".bmp": "inspect_image",
    ".tiff": "inspect_image",
    ".avif": "inspect_image",
}
_DOC_EXT_HINT = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".epub", ".mhtml", ".pst", ".doc", ".ppt", ".xls",
}


def _binary_guard(file_path: Path, path: str) -> str | None:
    """二进制文件拒读并返回指路文案；文本文件返回 None。

    判据：按扩展名已知二进制（图片 / 文档 / 媒体 / 压缩包）**或**文件头
    8KB 内含 NUL 字节（通用嗅探——UTF-8/UTF-16 文本不会出现 NUL）。
    返回的文案以「（…）」开头，与 run_read 其他非错误短路返回同形。
    """
    ext = file_path.suffix.lower()
    head = b""
    try:
        with file_path.open("rb") as f:
            head = f.read(_BINARY_SNIFF_BYTES)
    except OSError:
        return None  # 读不了就让后面的 read_text 报错
    is_binary = ext in _BINARY_EXT_HINT or ext in _DOC_EXT_HINT or (b"\x00" in head)
    if not is_binary:
        return None
    size_kb = max(file_path.stat().st_size, 0) / 1024
    if ext in _BINARY_EXT_HINT:
        target = f"`inspect_image`（看图通道）"
    elif ext in _DOC_EXT_HINT:
        target = "`read_document`（文档解析）"
    else:
        target = "`bash`（file / hexdump / strings 按需查看）"
    return (
        f"（{path} 是二进制文件（{ext or '无扩展名'}，{size_kb:.0f} KB），read_file 只读取纯文本。"
        f"要看内容请用 {target}；不要用 read_file 读二进制——乱码会撑爆上下文。）"
    )


# read_file 输出预算（当量词：非 CJK 词计 1，CJK 字计 0.5——1 英文词 ≈
# 2 汉字，中英文同预算信息量对齐；与 doclens 侧预算口径同构，因模块
# 边界禁止反向依赖，此处为独立副本）。旧字符口径 50000 字符对中文文件
# 意味着 5 万字、对英文文件仅约 8000 词——中文信息量被隐性放大 6 倍。
READ_FILE_MAX_WORDS = 50000

# read_file 字符数硬上限（含行号前缀）：词预算对无空白超长行失效时的兜底，
# 见 run_read 内注释。取 20 万字符 ≈ 5 万词 × 4 字符的保守上界，正常中英文文本
# 总是先触词预算（中文 1 词 = 2 字符，英文 1 词 ≈ 5-6 字符含空格），此线只在
# 乱码 / base64 / minified 这类畸形行上生效。
READ_FILE_MAX_CHARS = 200_000

# 当量词权重（口径副本，勿跨包引用 doclens.word_window——分层红线）
_CJK_WORD_WEIGHT = 0.5

# 超长 Markdown 结构摘要（2026-12-09；2027-01-01 带 offset/limit 首读也附骨架）：
# .md 超过阈值时——
#   1. 不传 offset/limit：不默认读到预算上限，返回标题树 + 每节行范围/词量（原行为）；
#   2. 传了 offset/limit：正常返回片段正文；且当本会话尚未读过该文件（或文件
#      mtime 已变）时，在正文前附一次标题树，会话内后续片段读不再重复附。
# 发行版实测 CONTEXT.md（462 行 / 220 KB）两次顶格读取各 4.3 万 / 5.8 万当量词；
# read_file 的 p99 仅 6648，8000 以上的 md 读取全是标题结构清晰的文档，标题树足够
# 定位。2027-01-01 统计：md 是 read_file 读取量第二大的类型，且与代码同样几乎
# 只被带窗读（SKILL.md / CLAUDE.md 被分 4~6 个小窗乱读），故并入同一机制。
# 「大文件」门槛沿用词量阈值（md 行长差异太大，行数不可靠）；无标题的 md 不附。
MD_OUTLINE_THRESHOLD_WORDS = 8000
# 标题树自身的输出上限（当量词）：极端上千标题的文件只列到 ## 级
MD_OUTLINE_MAX_WORDS = 3000
# 叶子节数下限：少于此数视为「层次不足」，摘要无定位价值，不附（2027-01-01）
MD_OUTLINE_MIN_LEAVES = 4
_MD_EXTS = (".md", ".markdown")
_ATX_HEADING_RE = re.compile(r"^(#{1,6})\s*(.*?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")

# 代码签名摘要（2026-12-09 初版；2026-12-29 改为「会话内首次读必附骨架」）：
# 原规则只在「不传 offset/limit 首读」时返回摘要，实测模型几乎总是直接带
# offset/limit 开片段窗（employee_runner.py 176/176、chat-view.ts 49/49），摘要
# 触发率为 0，模型拿不到全局结构、围着目标函数反复补读相邻小窗。
# 现规则：py/ts 超 500 行时（md 超词量阈值同理，见上）——
#   1. 不传 offset/limit：只返回结构摘要（与原行为一致，避免整读撑爆上下文）；
#   2. 传了 offset/limit：正常返回片段正文；且当本会话尚未读过该文件（或文件
#      mtime 已变）时，在正文前附一次结构摘要，会话内后续片段读不再重复附。
# 会话键取 ContextVar 的 session_id；未设置 session_id 时（单测/独立 CLI）退化为
# 每次带窗读取都附骨架，保证单测互不污染。
CODE_OUTLINE_THRESHOLD_LINES = 500
CODE_OUTLINE_MAX_WORDS = 4000
_PY_EXTS = (".py",)
_TS_EXTS = (".ts", ".tsx", ".js", ".mjs", ".cjs", ".mts", ".cts")

_outline_seen_lock = threading.Lock()
# (session_id, resolved_path_str) -> 附骨架时的文件 mtime_ns；文件改后重附一次
_outline_seen: dict[tuple[str, str], int] = {}


def _already_outlined_or_mark(sid: str, fp: Path, *, mark: bool) -> bool:
    """查询/标记该 (会话, 文件) 是否已附过骨架（按 mtime 失效）。有界防膨胀。"""
    try:
        mtime = fp.stat().st_mtime_ns
    except OSError:
        mtime = 0
    key = (sid, str(fp))
    with _outline_seen_lock:
        if _outline_seen.get(key) == mtime:
            return True
        if mark:
            if len(_outline_seen) >= 4096:
                _outline_seen.clear()
            _outline_seen[key] = mtime
        return False


def _py_outline(path: str, lines: list[str], total: int) -> str:
    """Python 签名摘要：ast 解析顶层 Class / Function 及其方法，附装饰器与行范围。"""
    import ast

    try:
        tree = ast.parse("\n".join(lines))
    except SyntaxError:
        return ""
    rows: list[str] = []
    width = len(str(total))

    def emit(node: ast.stmt, indent: str = "") -> None:
        end = getattr(node, "end_lineno", None) or node.lineno
        deco = ""
        if getattr(node, "decorator_list", None):
            names = []
            for d in node.decorator_list:
                target = d.func if isinstance(d, ast.Call) else d  # type: ignore[attr-defined]
                names.append(("@" + ast.unparse(target)) if hasattr(ast, "unparse") else "@…")
            deco = " ".join(names) + " "
        if isinstance(node, ast.ClassDef):
            bases = ""
            if node.bases:
                bases = "(" + ", ".join(ast.unparse(b) for b in node.bases) + ")"
            rows.append(f"{str(node.lineno).rjust(width)}  {indent}{deco}class {node.name}{bases}   (L{node.lineno}–{end})")
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    emit(child, indent + "    ")
        else:
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            rows.append(f"{str(node.lineno).rjust(width)}  {indent}{deco}{prefix} {node.name}(...)   (L{node.lineno}–{end})")

    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            emit(node)
    if not rows:
        return ""
    return (
        f"[Python 结构摘要] {path} — {total} 行。未默认整读；按行号用 offset/limit 读取目标类/函数。"
        "方法缩进一级。\n\n" + "\n".join(rows)
    )


# TS/JS 签名摘要的行规则。只认「顶层」声明（列 0）与「类成员」（恰 2 格缩进且带修饰符）。
_TS_TOP_RE = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(?:abstract\s+)?"
    r"(?P<kind>class|function|async\s+function|interface|type|enum|const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)"
)
_TS_MEMBER_RE = re.compile(
    r"^  (?P<mods>(?:(?:public|private|protected|static|override|readonly|abstract|get|set|async)\s+)+)"
    r"(?P<name>[A-Za-z_$][\w$]*)\s*(?:[<(=]|$)"
)
# 同一行「@decorator(...) 修饰符 name = ...」：Lit 类字段常见写法
_TS_DECO_MEMBER_RE = re.compile(
    r"^  (?P<deco>@[A-Za-z_][\w.]*)\s*(?:\([^)]*\))?\s+"
    r"(?P<mods>(?:(?:public|private|protected|static|override|readonly)\s+)*)"
    r"(?P<name>[A-Za-z_$][\w$]*)\s*(?:[<(=]|$)"
)
# 无修饰符的类方法：恰 2 格缩进 + name(...) + { ，排除控制流关键字
_TS_METHOD_RE = re.compile(r"^  (?P<name>[A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\([^)]*\)\s*(?::\s*[^{;]+)?\{")
_TS_DECOR_RE = re.compile(r"^  @[A-Za-z_][\w.]*")
_TS_CONTROL = {"if", "for", "while", "switch", "catch", "return", "else", "do", "try", "with"}


def _ts_outline(path: str, lines: list[str], total: int) -> str:
    """TS/JS 签名摘要：顶层 class/function/interface/type/const + 两格缩进的类成员（方法/访问器/字段）。"""
    rows: list[str] = []
    width = len(str(total))
    pending_deco: list[str] = []
    pending_member_deco: list[str] = []
    marks: list[tuple[int, int, str, str]] = []  # (lineno, indent_level, text, deco)

    for i, line in enumerate(lines, 1):
        m = _TS_TOP_RE.match(line)
        if m:
            marks.append((i, 0, f"{m.group('kind')} {m.group('name')}", " ".join(pending_deco)))
            pending_deco = []
            pending_member_deco = []
            continue
        dm = _TS_DECO_MEMBER_RE.match(line)
        if dm and dm.group("name") not in _TS_CONTROL:
            pending_member_deco = []
            mods = (dm.group("mods") or "").strip()
            text = f"{mods} {dm.group('name')}" if mods else dm.group("name")
            marks.append((i, 1, text, dm.group("deco")))
            continue
        if _TS_DECOR_RE.match(line):
            # 单独一行的类成员装饰器（下一行是声明）；只留最近一条
            pending_member_deco = [line.strip().split("(")[0]]
            continue
        mm = _TS_MEMBER_RE.match(line)
        if not mm:
            meth = _TS_METHOD_RE.match(line)
            if meth and meth.group("name") not in _TS_CONTROL:
                mm = meth
                mods = ""
            else:
                mm = None
        if mm:
            deco = " ".join(pending_member_deco)
            pending_member_deco = []
            mods = mm.groupdict().get("mods") or ""
            mods = mods.strip() if isinstance(mods, str) else ""
            text = f"{mods} {mm.group('name')}" if mods else mm.group("name")
            # 字段声明只保留名字（不含初始化表达式）；方法/访问器保留修饰符
            marks.append((i, 1, text, deco))
            continue
        if line and not line[0].isspace():
            pending_deco = [line.strip()] if line.startswith("@") else []
            if not line.startswith(("/", "}", ")", "]")):
                pending_member_deco = []
        elif line.startswith("    ") and pending_member_deco:
            pending_member_deco = []  # 装饰器后面跟的是多行初始化而不是声明，丢弃

    if not marks:
        return ""
    # 行范围：当前标记到下一个同级或更浅标记之前
    for idx, (ln, lvl, text, deco) in enumerate(marks):
        end = total
        for ln2, lvl2, _t, _d in marks[idx + 1 :]:
            if lvl2 <= lvl:
                end = ln2 - 1
                break
        prefix = f"{str(ln).rjust(width)}  " + ("    " if lvl else "")
        deco_s = f"{deco} " if deco else ""
        rows.append(f"{prefix}{deco_s}{text}   (L{ln}–{end})")

    body = "\n".join(rows)
    if len(body) > CODE_OUTLINE_MAX_WORDS * 6:  # 粗略词→字符
        return ""
    return (
        f"[TypeScript 结构摘要] {path} — {total} 行。未默认整读；按行号用 offset/limit 读取目标符号。"
        "类成员缩进一级。\n\n" + body
    )


def _md_headings(lines: list[str]) -> list[tuple[int, int, str]]:
    """扫描 ATX 标题行，跳过围栏代码块内的 ``#`` 行。

    Returns:
        [(行号 1-based, 级别, 标题文本)]，按出现顺序
    """
    out: list[tuple[int, int, str]] = []
    fence: str | None = None
    for i, line in enumerate(lines, 1):
        m = _FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None
            continue
        if fence is not None:
            continue
        h = _ATX_HEADING_RE.match(line)
        if h:
            out.append((i, len(h.group(1)), h.group(2)))
    return out


def _md_outline(path: str, lines: list[str], total: int, full_words: float) -> str:
    """渲染 Markdown 结构摘要：标题树 + 每个叶子节的行范围与当量词。"""
    headings = _md_headings(lines)
    if not headings:
        # 没有标题的巨型 md：无法定位，退回默认整读（预算截断 + 续读提示）
        return ""
    # 标题树自身超上限时逐级降档（6 级 → 5 级 → … → 1 级），取放得下的最深一档
    for min_level in range(6, 0, -1):
        kept = [h for h in headings if h[1] <= min_level]
        if kept and sum(_line_equivalence_words(h[2]) for h in kept) <= MD_OUTLINE_MAX_WORDS:
            headings = kept
            break
    else:
        return ""

    # 门 1（2027-01-01）：标题密度过高——每行一个标题 / 同级标题爆炸时，降档按级别
    # 过滤无效（全是同级），标题树 ≈ 全文翻版且每行多一个行范围尾缀，附了比直接
    # 读正文还费 token。标题数超过行数一半视为无压缩，不附。
    if len(headings) * 2 >= total:
        return ""

    # 叶子节 = 下一个标题级别不深于它的标题之前；父标题（有更深的子标题紧随）
    # 不单独附行范围
    bounds: list[tuple[int, int, int, str, bool]] = []
    for idx, (ln, lvl, text) in enumerate(headings):
        end = (headings[idx + 1][0] - 1) if idx + 1 < len(headings) else total
        has_child = idx + 1 < len(headings) and headings[idx + 1][1] > lvl
        bounds.append((ln, end, lvl, text, has_child))

    # 门 2（2027-01-01）：层次不足——叶子节才是可跳转目标（父标题不附行范围），
    # 叶子节 < 4 时对数百行的文件没有定位价值，4 行固定说明 + 几个标题纯属浪费，
    # 且「全文超预算，未默认整读」的措辞会让模型误以为没读到正文。
    if sum(1 for b in bounds if not b[4]) < MD_OUTLINE_MIN_LEAVES:
        return ""

    width = len(str(total))
    rows: list[str] = []
    for ln, end, lvl, text, has_child in bounds:
        title = "#" * lvl + " " + text
        if has_child:
            rows.append(f"{str(ln).rjust(width)}  {title}")
        else:
            words = sum(_line_equivalence_words(l) for l in lines[ln - 1 : end])
            nlines = end - ln + 1
            rows.append(
                f"{str(ln).rjust(width)}  {title}   (L{ln}–{end}, {nlines} 行, ~{int(words):,} 词)"
            )
    return (
        f"[Markdown 结构摘要] {path} — {total} 行，约 {int(full_words):,} 当量词。\n"
        "标题树如下（行号 1-based；括号内为该节的行范围与词量）。全文超预算，未默认整读。\n"
        "用 offset/limit 读取指定行范围；只需要某一节时按行号读取。\n\n"
        + "\n".join(rows)
    )


def _line_equivalence_words(line: str) -> float:
    """单行文本的当量词数（轻量实现，供行级预算累计）。"""
    acc = 0.0
    for w, _sep in split_words_with_seps(line):
        if not w:
            continue
        cjk = sum(1 for ch in w if '\u4e00' <= ch <= '\u9fff' or '\u3040' <= ch <= '\u30ff' or '\uac00' <= ch <= '\ud7af')
        if cjk == 0:
            acc += 1.0
        elif cjk == len(w):
            acc += cjk * _CJK_WORD_WEIGHT
        else:
            acc += cjk * _CJK_WORD_WEIGHT + (len(w) - cjk)
    return acc


def run_read(
    path: str,
    workdir: Path,
    offset: int = None,
    limit: int = None,
    resolve=None,
) -> str:
    """
    读取文件内容（纯文本），输出带行号前缀（``行号<TAB>内容``，1-based）。

    offset/limit 按行分块（offset 为起始行号，1-based；limit 为行数），
    均不传时从头读。输出超当量词预算时按行截断并给续读提示。

    Args:
        path: 相对文件路径
        workdir: 工作目录，用于路径解析
        offset: 起始行号（可选，1-based，默认 1）
        limit: 读取行数（可选，默认读到预算上限）
        resolve: 门禁路径解析函数（可选；None = safe_path 硬拒绝逃逸）

    Returns:
        带行号的文件内容（可能被截断，截断时附续读提示）
    """
    try:
        file_path, err = _resolve_tool_path(path, workdir, resolve, write=False)
        if err:
            return err
        guard = _binary_guard(file_path, path)
        if guard:
            return guard
        content = file_path.read_text(encoding="utf-8", errors="replace")
        if content == "":
            return "（文件为空。）"
        lines = content.splitlines()
        total = len(lines)

        ext = path.lower().rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] else ""
        is_md = ext in ("md", "markdown")
        is_code = ext in ("py", "ts", "tsx", "js", "mjs", "cjs", "mts", "cts")

        def _outline_for_file() -> str:
            """按类型生成结构摘要；不达阈值 / 无结构（无标题、语法错）返回空串。"""
            if is_md:
                full_words = sum(_line_equivalence_words(l) for l in lines)
                if full_words > MD_OUTLINE_THRESHOLD_WORDS:
                    return _md_outline(path, lines, total, full_words)
                return ""
            if total <= CODE_OUTLINE_THRESHOLD_LINES:
                return ""
            if ext == "py":
                return _py_outline(path, lines, total)
            return _ts_outline(path, lines, total)

        # 超长 Markdown / 代码首读（无 offset/limit）→ 只返回结构摘要
        outline = ""
        if offset is None and limit is None:
            if is_md or (is_code and total > CODE_OUTLINE_THRESHOLD_LINES):
                outline = _outline_for_file()
                if outline:
                    return outline
        elif is_md or (is_code and total > CODE_OUTLINE_THRESHOLD_LINES):
            # 带 offset/limit 的片段读：正常返回正文，但本会话首次读该文件时先附一次骨架。
            # 无 session_id（单测/离线脚本）不写入共享表，每次带窗读都附骨架。
            sid = get_current_session_id()
            if not sid or not _already_outlined_or_mark(sid, file_path, mark=False):
                outline = _outline_for_file()
                if outline and sid:
                    _already_outlined_or_mark(sid, file_path, mark=True)

        start = max(offset or 1, 1)
        if start > total:
            return f"（起始行号超出文件范围。文件共 {total} 行，offset 应 ≤ {total}。）"
        limit = max(limit, 1) if limit is not None else None
        end = total if limit is None else min(start + limit - 1, total)

        # 当量词预算：逐行累计（含行号+Tab 前缀开销），超预算按行截断。
        # 仅在「未显式给 limit 而被预算截断」时附续读提示——显式 limit 是
        # 调用方自己开的窗，不打扰（对齐 Claude Code）。
        # 字符数硬上限（2026-12-15）：当量词按空白切词，无空白的超长行（压缩/
        # base64/minified 产物）一行算 1 词，词预算对其失效——PNG 乱码曾以 5 万
        # 词预算放出 80 万字符。二进制已被 _binary_guard 拦在前面，这里是文本
        # 侧的兜底：累计字符（含前缀）达上限即截断，与词预算走同一续读提示。
        shown: list[str] = []
        acc = 0.0
        acc_chars = 0
        budget_truncated = False
        for i, line in enumerate(lines[start - 1 : end]):
            prefixed_len = len(line) + len(str(start + i)) + 1
            acc += _line_equivalence_words(f"{start + i}\t{line}")
            acc_chars += prefixed_len
            if acc > READ_FILE_MAX_WORDS or acc_chars > READ_FILE_MAX_CHARS:
                budget_truncated = True
                break
            shown.append(line)

        out = "\n".join(f"{start + i}\t{line}" for i, line in enumerate(shown))
        if budget_truncated:
            next_offset = start + len(shown)
            out += (
                f"\n\n（内容已截断：已显示第 {start}-{next_offset - 1} 行 / 共 {total} 行。"
                f"使用 offset={next_offset} 续读后续内容。）"
            )
        if outline:
            out = f"{outline}\n\n--- 以下为本次读取内容（L{start}–{start + len(shown) - 1}）---\n{out}"
        return out
    except Exception as e:
        error_msg = f"Error: {e}".encode("utf-8", errors="replace").decode("utf-8")
        return error_msg


def run_write(path: str, content: str, workdir: Path, resolve=None) -> str:
    """
    写入文件内容

    自动创建父目录（如果不存在）。

    Args:
        path: 相对文件路径
        content: 要写入的内容
        workdir: 工作目录，用于路径解析
        resolve: 门禁路径解析函数（可选；None = safe_path 硬拒绝逃逸）

    Returns:
        操作结果信息
    """
    try:
        fp, err = _resolve_tool_path(path, workdir, resolve, write=True)
        if err:
            return err
        fp.parent.mkdir(parents=True, exist_ok=True)
        # 确保内容是字符串，使用 UTF-8 编码
        if isinstance(content, bytes):
            content = content.decode("utf-8", errors="replace")
        fp.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:
        error_msg = f"Error: {e}".encode("utf-8", errors="replace").decode("utf-8")
        return error_msg


def run_edit(
    path: str,
    old_text: str,
    new_text: str,
    workdir: Path,
    resolve=None,
    replace_all: bool = False,
) -> str:
    """
    编辑文件（精确字符串替换）

    默认要求 old_text 在文件中**唯一**——出现多次时报错，提示补充上下文
    或改用 replace_all 全部替换。old_text/new_text 不得包含 read_file
    输出的行号前缀（``行号<TAB>``）。

    Args:
        path: 相对文件路径
        old_text: 要替换的文本
        new_text: 新文本
        workdir: 工作目录，用于路径解析
        resolve: 门禁路径解析函数（可选；None = safe_path 硬拒绝逃逸）
        replace_all: 替换全部出现位置（默认 False，仅允许唯一匹配）

    Returns:
        操作结果信息
    """
    try:
        fp, err = _resolve_tool_path(path, workdir, resolve, write=True)
        if err:
            return err
        # 显式指定 UTF-8 编码读取
        c = fp.read_text(encoding="utf-8", errors="replace")
        count = c.count(old_text)
        if count == 0:
            return f"Error: Text not found in {path}"
        if not replace_all and count > 1:
            return (
                f"Error: old_text 在 {path} 中出现 {count} 次，不唯一。"
                "请补充更多上下文使其唯一，或传 replace_all=True 全部替换。"
            )
        # 显式指定 UTF-8 编码写入
        fp.write_text(c.replace(old_text, new_text), encoding="utf-8")
        if replace_all and count > 1:
            return f"Edited {path}（替换 {count} 处）"
        return f"Edited {path}"
    except Exception as e:
        error_msg = f"Error: {e}".encode("utf-8", errors="replace").decode("utf-8")
        return error_msg


def make_basic_tools(workdir: Path, guard_enabled: bool = False) -> dict:
    """
    创建基础工具处理器字典

    Args:
        workdir: 工作目录，用于操作
        guard_enabled: 是否启用外部访问门禁（ADR-0021）——True 时结构化
            工具的路径逃逸从「safe_path 硬拒绝」改为「门禁三态处置」
            （宿主 GUI 链路传入；False 保持旧行为，TUI/CLI 不变）

    Returns:
        工具名称到处理器函数的字典
    """
    resolve = None
    if guard_enabled:
        from .guard import resolve_guarded_path

        resolve = resolve_guarded_path

    return {
        "bash": lambda **kw: run_bash(kw["command"], workdir),
        "powershell": lambda **kw: run_powershell(kw["command"], workdir),
        "read_file": lambda **kw: run_read(
            kw["path"], workdir, kw.get("offset"), kw.get("limit"), resolve
        ),
        "write_file": lambda **kw: run_write(kw["path"], kw["content"], workdir, resolve),
        "edit_file": lambda **kw: run_edit(
            kw["path"],
            kw["old_text"],
            kw["new_text"],
            workdir,
            resolve,
            kw.get("replace_all", False),
        ),
    }
