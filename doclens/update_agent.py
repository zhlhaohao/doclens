"""独立更新器（ADR-0139）—— ``python -m doclens.update_agent``，**不在 GUI 进程里跑**。

由 ``doclens.updater.spawn_agent`` 以脱离父进程的方式拉起，职责：

1. **安装级互斥锁** ``~/.doclens/locks/<hash(sys.prefix)>.lock``：升级对象是
   「这份安装」（site-packages）而非进程——两个实例同时点升级只有一个能进。
2. **发现同安装的全部实例**：psutil 按 ``exe == sys.executable`` 过滤 +
   cmdline 匹配 ``-m doclens`` / ``doclens.exe`` / ``-m doclens.<mcp>``。
   **不用 runtime_instances.json**（它有陈旧条目，2026-12-24 实测）。
   开发版 venv 解释器不同 → 天然排除。
3. **优雅退出**：对每个 GUI 实例 ``POST /api/update/prepare``（带 token），
   实例自报 ``{port, workdir}`` 并自行 ``should_exit``；超时未退再按 PID 杀树。
4. **pip**：``pip install -U [--pre] doclens``——只升一个包，planify /
   treesearchlib 由 doclens 的 requires_dist 下限自动对齐。
5. **relaunch 全部实例**，各带自己的 ``--port / -C``。

**绝不 import doclens.web_v2**：这里在 GUI 进程死后运行，不能带着 FastAPI。
只允许 import 标准库 + psutil（已是 doclens 依赖）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

UPDATE_AGENT_VERSION = 1

#: 实例收到 prepare 后自行退出的宽限（秒）；超时强杀
GRACEFUL_TIMEOUT_SEC = 20.0
#: pip 安装超时（秒）；大包 + 慢网
PIP_TIMEOUT_SEC = 900.0
#: 等旧实例端口释放（pip 前必须全部退出，否则 .pyd 锁 → 半升级）
WAIT_EXIT_POLL_SEC = 0.5


# ---------------------------------------------------------------------------
# 日志：同时写 update.log 与 stderr（DETACHED 下 stderr 为日志文件句柄）
# ---------------------------------------------------------------------------

_LOG_PATH: Path | None = None


def _log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    if _LOG_PATH is not None:
        try:
            with open(_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 安装级互斥锁（句柄级：进程死锁自动消失，无需清理）
# ---------------------------------------------------------------------------

def lock_path(global_dir: Path) -> Path:
    key = hashlib.sha256(os.path.normcase(sys.prefix).encode("utf-8")).hexdigest()[:16]
    return global_dir / "locks" / f"install-{key}.lock"


def acquire_lock(path: Path):
    """非阻塞独占创建；已被占返回 None。返回打开的句柄（调用方持有到结束）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return open(path, "x", encoding="utf-8")
    except FileExistsError:
        # 残留锁（上次 agent 被杀且未走 finally）：mtime 超 30 分钟视为陈旧
        try:
            if time.time() - path.stat().st_mtime > 1800:
                path.unlink()
                return open(path, "x", encoding="utf-8")
        except OSError:
            pass
        return None


# ---------------------------------------------------------------------------
# 实例发现
# ---------------------------------------------------------------------------

_GUI_MARKERS = ("-m doclens", "doclens.exe", "scripts\\doclens", "scripts/doclens", "/bin/doclens")
_MCP_MARKERS = ("-m doclens.",)
_LAUNCHER_NAMES = ("doclens.exe",)


def _installed_site() -> str | None:
    """本安装的 doclens 包所在目录（site-packages 里的那份）。

    这是「同一份安装」的权威判据：开发版 venv 从仓库源码（editable）import
    doclens，其路径**不在**任何 site-packages 下，天然与发行版不同——比比较
    解释器 exe 路径稳（2026-12-24 dev33 真机事故：exe 比较把 venv 开发实例
    当成同安装，升级时被误杀）。
    """
    try:
        from importlib.metadata import distribution

        return os.path.normcase(str(distribution("doclens").locate_file("")))
    except Exception:  # noqa: BLE001
        return None


def _has_doclens_entrypoint(argv: list[str]) -> bool:
    """argv 里是否有 doclens 的 CLI 脚本入口（按 basename 判，不限目录/后缀大小写）。

    覆盖 ``Scripts/doclens``（无扩展名）、``Scripts\\doclens.exe``、``<venv>/bin/doclens``
    ——不用目录 marker（``scripts`` 在 Windows 是目录、Linux 是 ``bin``）。不会误伤
    ``python tmp/fig.py`` 或 ``-m doclens.arxiv``（已在 MCP 分支拦截）。
    """
    for a in argv[1:]:
        name = os.path.basename(a).lower()
        if name in ("doclens", "doclens.exe"):
            return True
    return False


def _same_install(exe: str | None, cmdline: str = "", argv0: str = "") -> bool:
    """是否与本更新器属于同一份安装。

    **主判据 = 解释器路径**（``cmdline[0]``，不是 psutil 的 exe）：uv venv 下 psutil 的
    exe 是 base 解释器（uv 链接 venv → base），而 ``sys.executable`` 是 venv 路径——
    按 exe 比较全部 False（2026-12-26 腾讯云 Linux 真机：discover 返回 0 个进程，
    老实例一个没杀，新实例端口递增，用户看到「没升级」）。cmdline[0] 与 sys.executable
    的 realpath 在 uv venv 下都解析到同一个 base 解释器，因此相等。

    venv 排除只针对「明确不同的安装」：cmdline[0] 含 venv 路径段且其 realpath
    与 sys.executable 不等。自己的 venv（venv 里装发行版，uv/pipx 常见）不会被排掉。
    """
    interpreter = argv0 or (cmdline.split()[0] if cmdline.split() else exe)
    if not interpreter:
        return False
    try:
        a = os.path.normcase(os.path.realpath(interpreter))
        b = os.path.normcase(os.path.realpath(sys.executable))
    except OSError:
        return False
    if a == b:
        return True
    # 路径不同：是别的 venv/解释器（开发版 .venv 等）——排除；但路径里含 venv 段
    # 不再是判据（uv venv 发行版本身就在 venv 里）
    return False


def discover_instances() -> list[dict]:
    """扫描同一安装下的 doclens 进程，分类为 gui / mcp / launcher。

    返回 [{pid, ppid, kind, port?, workdir?}]；port/workdir 由 prepare 阶段回填。
    **本进程与父进程永不入列**（更新器自己是 GUI 的子进程——DETACHED 不改变
    父子关系，杀树时若不排除会把自己杀掉，2026-12-24 dev33 真机事故根因）。
    """
    import psutil

    me, parent = os.getpid(), os.getppid()
    out: list[dict] = []
    for p in psutil.process_iter(["pid", "ppid", "name", "exe", "cmdline"]):
        try:
            if p.pid in (me, parent):
                continue
            exe = p.info.get("exe")
            name = (p.info.get("name") or "").lower()
            cmd = " ".join(p.info.get("cmdline") or [])
            low = cmd.lower()
            argv = list(p.info.get("cmdline") or [])
            # 启动器 doclens.exe 的 exe 不是 python.exe，按名 + Scripts 路径识别
            is_launcher = name in _LAUNCHER_NAMES and "scripts" in (exe or "").lower()
            if not is_launcher and not _same_install(exe, cmd, argv[0] if argv else ""):
                continue
            if is_launcher:
                kind = "launcher"
            elif any(m in low for m in _MCP_MARKERS):
                kind = "mcp"
            elif any(m in low for m in _GUI_MARKERS) or _has_doclens_entrypoint(argv):
                # _has_doclens_entrypoint：按参数 basename 判 doclens CLI 入口，不认
                # 目录前缀——Scripts/doclens（无扩展名）、Scripts\doclens.exe、
                # <venv>/bin/doclens 三类都覆盖（§19 教训：别再靠目录 marker）
                kind = "gui"
            else:
                # 同解释器但不是 doclens 进程（如员工跑的 python tmp/fig.py）——不动
                continue
            # GUI 进程的端口：从 cmdline 的 --port 取（启动器形态下 discover 之前
            # 拿不到，prepare 握手需要它）
            out.append({"pid": p.pid, "ppid": p.info.get("ppid"), "kind": kind,
                        "cmdline": cmd[:200], "argv": argv})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return out


# ---------------------------------------------------------------------------
# 阶段 1：通知 GUI 实例优雅退出
# ---------------------------------------------------------------------------

def _probe_prepare(port: int, token: str, timeout: float = 3.0) -> dict | None:
    """向实例发 prepare；返回其自报的 {port, workdir, busy}，无响应返回 None。

    失败原因记日志（HTTP 状态码 / 连接拒绝）——「did not answer」太笼统，
    2026-12-25 排查 8001 实例没应答时无从判断是 token 不对还是进程卡死。
    """
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/update/prepare",
        data=json.dumps({"token": token}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        _log(f"prepare → port {port}: HTTP {e.code} ({e.reason})")
        return None
    except (urllib.error.URLError, OSError, ValueError) as e:
        _log(f"prepare → port {port}: {type(e).__name__}: {e}")
        return None


def _workdir_of_pid(pid: int) -> str:
    """进程 cwd（psutil）——实例没应答 prepare 时的 workdir 兜底。

    注意 doclens 启动时 ``os.chdir(workdir)``（cortex_cli），所以 GUI 进程的 cwd
    **就是**它的工作目录；但用 distlib 启动器起的形态下 cwd 是启动器 cwd，与 -C
    目标一致（启动器也 chdir 过）。拿不到返回空串。
    """
    import psutil

    try:
        return psutil.Process(pid).cwd() or ""
    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.Error):
        return ""


def _workdir_from_argv(argv) -> str:
    """从进程 cmdline 取 ``-C <dir>`` / ``--workdir <dir>``（第二兜底）。"""
    if not isinstance(argv, list):
        return ""
    for i, a in enumerate(argv):
        if a in ("-C", "--workdir") and i + 1 < len(argv) and isinstance(argv[i + 1], str):
            return argv[i + 1]
        if isinstance(a, str) and a.startswith("--workdir="):
            return a[len("--workdir="):]
    return ""


def _list_ports_of_pid(pid: int) -> list[int]:
    """该 pid 监听的 TCP 端口（发现未传 --port 的其他实例的入口）。"""
    import psutil

    try:
        return sorted({c.laddr.port for c in psutil.Process(pid).net_connections(kind="inet")
                       if c.status == psutil.CONN_LISTEN and c.laddr})
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return []


def _port_from_argv(argv) -> int | None:
    """从进程 cmdline 里取 ``--port N``（discover 阶段就能拿到端口，不必等 psutil 连接表）。"""
    if not isinstance(argv, list):
        return None
    for i, a in enumerate(argv):
        if a == "--port" and i + 1 < len(argv) and str(argv[i + 1]).isdigit():
            return int(argv[i + 1])
        if isinstance(a, str) and a.startswith("--port=") and a[7:].isdigit():
            return int(a[7:])
    return None


def graceful_stop(instances: list[dict], *, token: str, known: dict[int, int]) -> list[dict]:
    """对每个 GUI 实例：找到端口 → prepare → 等退出；超时强杀整树。

    ``known``：{pid: port} 由发起方传入（至少发起实例自己）。
    返回收集到的 ``[{pid, port, workdir}]``（relaunch 依据）。
    """
    import psutil

    collected: list[dict] = []
    for inst in list(instances):
        if inst["kind"] != "gui":
            continue
        pid = inst["pid"]
        port = known.get(pid) or _port_from_argv(inst.get("argv")) \
            or next(iter(_list_ports_of_pid(pid)), None)
        info = None
        if port:
            info = _probe_prepare(int(port), token)
        if info and info.get("dev"):
            # 源码树实例（同解释器但跑源码树 doclens）：不杀、不重启
            _log(f"instance pid={pid} port={port} is dev-mode (source tree) — skip")
            instances.remove(inst)
            continue
        if info:
            _log(f"instance pid={pid} port={port} acknowledged prepare: "
                 f"workdir={info.get('workdir')} busy={info.get('busy')}")
            collected.append({"pid": pid, "port": int(info.get("port") or port),
                              "workdir": info.get("workdir", ""),
                              "argv": info.get("argv") or inst.get("argv") or []})
        else:
            # 没应答也要能重启：workdir 三级兜底——进程 cwd → cmdline 的 -C → 空。
            # 空 workdir 时 launch_cmd_for 不传 -C（让它读 CORTEX_WORKDIR 配置），
            # **绝不能**传空串：更新器的 cwd 是 ~/.doclens，空 -C 会让实例错落到那里
            # （2026-12-25 真机：8001 实例没应答 → 重启到 ~/.doclens）。
            wd = _workdir_of_pid(pid) or _workdir_from_argv(inst.get("argv"))
            _log(f"instance pid={pid} did not answer prepare (port={port}) — will force kill; "
                 f"fallback workdir={wd!r}")
            collected.append({"pid": pid, "port": int(port or 0), "workdir": wd,
                              "argv": inst.get("argv") or []})

    # 等全部 GUI 退出（prepare 后实例自行 should_exit → uvicorn 收尾）
    guis = [i for i in instances if i["kind"] == "gui"]
    deadline = time.time() + GRACEFUL_TIMEOUT_SEC
    while time.time() < deadline:
        alive = [i["pid"] for i in guis if psutil.pid_exists(i["pid"])]
        if not alive:
            break
        time.sleep(WAIT_EXIT_POLL_SEC)

    # 超时强杀：GUI + 启动器 + MCP 子进程，整树
    me, parent = os.getpid(), os.getppid()
    for inst in instances:
        # 双保险：更新器自己是 GUI 的子进程（DETACHED 不改父子关系），
        # children(recursive) 会把它列进去——绝不能杀自己或父进程
        if inst["pid"] in (me, parent):
            continue
        try:
            p = psutil.Process(inst["pid"])
            if p.is_running():
                children = [c for c in p.children(recursive=True) if c.pid not in (me, parent)]
                for c in children:
                    try:
                        c.kill()
                    except psutil.Error:
                        pass
                p.kill()
                _log(f"force killed pid={inst['pid']} ({inst['kind']}) + {len(children)} children")
        except psutil.NoSuchProcess:
            pass
        except psutil.Error as e:
            _log(f"kill pid={inst['pid']} failed: {e}")
    psutil.wait_procs([psutil.Process(i["pid"]) for i in instances
                       if i["pid"] not in (me, parent) and psutil.pid_exists(i["pid"])],
                      timeout=5)
    return collected


# ---------------------------------------------------------------------------
# 阶段 2：pip
# ---------------------------------------------------------------------------

def pip_target_flags() -> list[str]:
    """按 **doclens 当前实际安装位置** 决定 pip 目标，不按平台猜（ADR-0139 §7）。

    - 用户目录（``~/.local/lib/pythonX/site-packages``，Linux ``pip install --user``
      的常见落点）→ ``--user``：pip 默认在 venv 里禁 user、在系统 site 里默认走
      系统目录；不显式加就可能装到另一处造成**双副本**。
    - venv / 系统 site-packages → 不加：pip 默认写回原处。
    - 之前 Windows 分支加的 ``--no-user`` 已删：它在 Linux 上让 ``--user`` 安装
      **必然失败**（系统目录不可写又不许落用户目录）。
    """
    try:
        from importlib.metadata import distribution

        import sysconfig

        loc = str(distribution("doclens").locate_file("")).strip()
        user_site = sysconfig.get_path("purelib", scheme="user")
        if user_site and os.path.normcase(os.path.abspath(loc)) == os.path.normcase(os.path.abspath(user_site)):
            return ["--user"]
    except Exception:  # noqa: BLE001 —— 探测失败按默认（原处）处理，让 pip 自己报错
        pass
    return []


def pip_writable() -> bool:
    """当前安装位置是否可写；不可写直接失败并给出平台化提示（不试 sudo）。"""
    try:
        from importlib.metadata import distribution

        target = distribution("doclens").locate_file("")
        probe = target / ".doclens-write-probe"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except Exception:  # noqa: BLE001
        return False


def pip_unwritable_hint() -> str:
    if sys.platform == "win32":
        return "site-packages 不可写：请用管理员权限的终端执行 pip install -U doclens"
    return ("site-packages 不可写：请改用 venv / pipx 安装，"
            "或以 sudo 执行 pip install -U doclens（不推荐）")


def _index_not_synced(stderr: str, target: str) -> bool:
    """pip 非 0 里唯一值得重试的形态：**目标版本在索引里不存在**。

    两种文案（pip 版本不同）：``No matching distribution found for doclens==X``
    与 ``Could not find a version that satisfies the requirement doclens==X``。
    这是 simple 索引还没同步到 target 的确定性信号（dev39 真机：exit=1 + 这个错误，
    重试即可装到）；其余非 0（依赖冲突 / 权限 / 网络中断）重试也无意义。
    """
    low = (stderr or "").lower()
    if not target:
        return False
    if "no matching distribution found" not in low and "could not find a version" not in low:
        return False
    return target.lower() in low


def run_pip(channel: str, target: str = "", *, retries: int = 5, retry_wait: float = 45.0
            ) -> tuple[bool, str]:
    """``pip install -U [--user] [--pre] doclens==<target>``，装完**校验版本**。

    硬教训（dev35 / dev39 两次真机）：PyPI simple 索引比 JSON 端点晚几分钟同步，
    「检测到新版本」≠「pip 装得到」。两种失败形态**都要重试**：
    - exit=0 但版本没变（不钉版本时 pip 看到旧「最新」，already satisfied）——dev35；
    - exit=1 + ``No matching distribution found for doclens==target``（钉版本时目标
      还没出现在索引里）——dev39。
    其余非 0（依赖冲突 / 权限 / 网络中断）是真失败，不重试。
    只升 doclens 一个包：planify / treesearchlib 由 requires_dist 下限自动对齐。
    """
    if not pip_writable():
        msg = pip_unwritable_hint()
        _log("pip: " + msg)
        return False, msg
    spec = f"doclens=={target}" if target else "doclens"
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check",
           # --no-cache-dir：自更新必须绕开 pip 的 HTTP 缓存。simple 索引页会被缓存，
           # 即使服务端已同步，本地 pip 仍可能拿到旧索引响应（2026-12-24 用户提醒的盲点）。
           # 代价只是每次重新下载索引页，自更新场景完全值得。
           "--no-cache-dir", *pip_target_flags()]
    if channel == "dev":
        cmd.append("--pre")
    cmd.append(spec)
    last_tail = ""
    for attempt in range(1, retries + 1):
        _log(f"pip (attempt {attempt}/{retries}): " + " ".join(cmd))
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=PIP_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            return False, "pip timed out"
        out = (r.stdout or "") + (r.stderr or "")
        last_tail = out[-3000:].strip()
        if r.returncode != 0:
            _log(f"pip exit={r.returncode}\n{last_tail[-800:]}")
            if attempt < retries and _index_not_synced(out, target):
                _log(f"index not synced yet ({target} not listed), retry in {retry_wait}s")
                time.sleep(retry_wait)
                continue
            return False, last_tail
        now = _installed_version_now()
        if not target or now == target:
            _log(f"pip ok: installed {now}")
            return True, now
        # exit=0 但版本没变 = simple 索引还没同步到 target（或 pip 跳过了安装）
        _log(f"pip exit=0 but version still {now} (target {target}) — "
             f"{'index not synced yet, retry in %.0fs' % retry_wait if attempt < retries else 'giving up'}")
        if attempt < retries:
            time.sleep(retry_wait)
    return False, (f"pip 未能装上 {target}（当前仍为 {_installed_version_now()}）："
                   "PyPI 索引可能尚未同步，稍后重试\n" + last_tail)


def _installed_version_now() -> str:
    """已装版本：直读 dist-info/METADATA，不走 importlib.metadata 的路径缓存
    （pip 刚替换过文件，同进程内的 finder 可能拿到旧值）。"""
    try:
        from importlib.metadata import distribution

        dist = distribution("doclens")
        meta = dist.read_text("METADATA") or ""
        for line in meta.splitlines():
            if line.startswith("Version:"):
                return line.split(":", 1)[1].strip()
    except Exception:  # noqa: BLE001
        pass
    return "?"


# ---------------------------------------------------------------------------
# 阶段 3：relaunch
# ---------------------------------------------------------------------------

def relaunch_plan() -> str:
    """谁来负责把实例拉回来（ADR-0139 §7，Linux 分流）：

    - ``container``：容器内 pip 升级无意义（重建镜像才是正解）——不拉起，
      只在日志/状态里提示。检测 ``/.dockerenv`` 或 ``KUBERNETES_SERVICE_HOST``。
    - ``supervisor``：systemd 单元（``INVOCATION_ID`` 由 systemd 注入）会按
      原单元 ``Restart=`` 自动重启——**不自拉起**，否则出现双实例（一个归 systemd、
      一个是孤儿）。进程被杀即触发重启，argv 与单元一致，端口/工作目录都对。
    - ``self``：前台终端 / nohup / tmux——自己拉起，脱离本进程。
      **Windows 开新控制台窗口**（``CREATE_NEW_CONSOLE``）：更新器杀掉了旧启动器，原终端
      窗口随之关闭；若仍用 DETACHED 裸拉，新实例就是**没有窗口的孤儿**——用户找不到
      它、看不到进度、无法 Ctrl+C（2026-12-24 dev36→dev37 真机：升级后「原来的窗口
      退出了」，服务变成 pid 24016 的后台孤儿）。dev35 的 WinError 87 根因是
      ``DETACHED_PROCESS | CREATE_NEW_CONSOLE`` **两个 flag 互斥**（一个要无控制台、一个
      要新控制台）；只给 CREATE_NEW_CONSOLE 实测在新窗口里正常执行（2026-12-24 探针 G）。
      ``cmd /c start`` 在本机 Win11 上无论父进程有无控制台都静默不执行（探针 D/E）——不用。
    """
    if os.path.exists("/.dockerenv") or os.environ.get("KUBERNETES_SERVICE_HOST"):
        return "container"
    if os.environ.get("INVOCATION_ID") and os.path.exists("/run/systemd/system"):
        return "supervisor"
    return "self"


def relaunch(collected: list[dict]) -> str:
    """按收集到的实例逐个拉起，输出进 update.log。

    每个实例用**它自己的**启动 argv（prepare 握手时由实例自报 ``sys.argv``）
    原样重启——保留 ``--host``、入口方式、参数顺序；没拿到 argv 的（没应答
    prepare 的）回退 ``python -m doclens gui --port N -C W``。
    Windows 在新控制台窗口里拉起（见 relaunch_plan）；POSIX 脱离本进程。
    返回 relaunch_plan()——调用方据此写状态里的提示。
    """
    import shlex
    import subprocess

    plan = relaunch_plan()
    if plan != "self":
        _log(f"relaunch skipped ({plan}): supervisor/container will bring instances back")
        return plan
    for inst in collected:
        cmd = launch_cmd_for(inst)
        # 子进程 cwd = 实例工作目录：doclens 启动会 chdir(-C 目标)，但启动前那几步
        # （读 local .env、日志落点）已用到 cwd——不能让它继承更新器的 ~/.doclens
        cwd = inst.get("workdir") or None
        if cwd and not os.path.isdir(cwd):
            _log(f"relaunch: workdir {cwd!r} 不存在，回退更新器 cwd")
            cwd = None
        if sys.platform == "win32":
            # 新控制台窗口：只给 CREATE_NEW_CONSOLE（与 DETACHED_PROCESS 互斥，叠加报
            # WinError 87——dev35 真机）。新进程自带控制台 → 有窗口、可 Ctrl+C。
            # **不传 stdin/stdout/stderr 任何一个**：传了 stdin=DEVNULL 会让 subprocess 置
            # STARTF_USESTDHANDLES，把 stdout/stderr 一并绑成父进程（更新器）的句柄——
            # 而更新器的输出被重定向到 update.log，结果新窗口是黑窗、doclens 输出全落进
            # 日志文件（2026-12-24 dev41 探针实测：不传 std 参数 → isatty()=True）。
            kwargs: dict = {"creationflags": subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            # Linux/macOS：新会话脱离本进程；SIGHUP 不再波及（等价 nohup）
            kwargs = {"stdin": subprocess.DEVNULL, "start_new_session": True}
        if cwd:
            kwargs["cwd"] = cwd
        _log("relaunch: " + " ".join(shlex.quote(c) for c in cmd) + (f"  (cwd={cwd})" if cwd else ""))
        try:
            subprocess.Popen(cmd, **kwargs)
        except OSError as e:
            _log(f"relaunch failed: {e}")
    return plan


def _strip_workdir_args(cmd: list[str]) -> list[str]:
    """去掉命令行里的 ``-C X`` / ``--workdir X`` / ``--workdir=X``，其余参数原样保留。"""
    out: list[str] = []
    skip_next = False
    for a in cmd:
        if skip_next:
            skip_next = False
            continue
        if a in ("-C", "--workdir"):
            skip_next = True
            continue
        if a.startswith("--workdir="):
            continue
        out.append(a)
    return out


def launch_cmd_for(inst: dict) -> list[str]:
    """实例的重启命令：自报 argv 优先，否则按 port/workdir 重组。

    自报 argv 首项归一化到 ``sys.executable``（启动器 ``doclens.exe`` /
    ``__main__.py`` 路径在 agent 的 cwd 下可能解析不到）。首项是解释器时
    其余参数原样保留（含 ``-m doclens``）；是入口脚本名时补 ``-m doclens``。
    **永远保证含 ``gui`` 子命令**：dev35 真机 argv 只有启动器一项，裸
    ``python -m doclens`` 没有子命令 → WinError 87。
    **`-m doclens` 一律配 `-P`**（safe_path）：否则 cwd 进 sys.path[0]，在仓库根
    启动时 `import doclens` 命中**源码树**而非 site-packages → `is_installed_mode()`
    判 False → 数据目录变 `.cortex`（2026-12-26 真机：升级后发行版变开发版）。
    """
    argv = inst.get("argv")
    wd = inst.get("workdir") or ""
    if isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv):
        head = os.path.basename(argv[0]).lower()
        if head in ("python", "python.exe", "python3") or head.startswith("python3."):
            cmd = [sys.executable, *argv[1:]]
        elif argv[1:2] == ["-m"]:
            cmd = [sys.executable, *argv[1:]]
        else:
            cmd = [sys.executable, "-m", "doclens", *argv[1:]]
        if "gui" in cmd:
            # argv 里的 -C 与实例自报的 workdir 不一致时以自报为准（自报 = 运行时真实
            # search_path；argv 可能是启动器占位或上次错落的值）
            argv_wd = _workdir_from_argv(cmd)
            if wd and argv_wd and os.path.normcase(os.path.abspath(argv_wd)) != os.path.normcase(os.path.abspath(wd)):
                cmd = _strip_workdir_args(cmd) + ["-C", wd]
            return _ensure_safe_path(cmd)
        # argv 里没有 gui 子命令（distlib 启动器形态 sys.argv 只有启动器一项）：
        # 不可信，整个丢掉按 port/workdir 重组
    cmd = [sys.executable, "-m", "doclens", "gui", "--port", str(inst.get("port") or 0)]
    if wd:
        cmd += ["-C", wd]
    return _ensure_safe_path(cmd)


def _probe_actual_ports(collected: list[dict]) -> list[dict]:
    """relaunch 后探测各实例**实际**监听端口（发行版端口冲突会递增，ADR-0044）。

    relaunch 出来的新进程 pid 与 collected 里的旧 pid 不同，不能按 pid 找——改为
    扫「原端口 + 递增 20」范围内有 /api/health 应答的端口。探测不到保留原端口
    （前端按旧端口等，等不到走超时）。
    """
    import json as _json
    import time as _t
    import urllib.request as _req

    def _health(port: int) -> str | None:
        try:
            with _req.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as r:
                return _json.load(r).get("version")
        except Exception:
            return None

    out = []
    for inst in collected:
        base = inst.get("port") or 0
        if not base:
            out.append(inst)
            continue
        found = None
        for _ in range(10):
            for port in range(base, base + 20):
                if _health(port):
                    found = port
                    break
            if found:
                break
            _t.sleep(1.0)
        out.append({**inst, "port": found or base})
    return out


def _ensure_safe_path(cmd: list[str]) -> list[str]:
    """``python -m doclens ...`` 形态 → 插 ``-P``（safe_path，Python 3.11+）。

    没有 ``-P`` 时解释器把 cwd 塞进 sys.path[0]，若 cwd 恰是 doclens 源码仓库根，
    ``import doclens`` 会命中源码树而不是 site-packages——发行版被误判成开发版。
    已有 ``-P`` / ``-S``（safe_path 模式）或非 ``-m`` 形态不重复加。
    """
    if "-m" not in cmd:
        return cmd
    i = cmd.index("-m")
    head = cmd[:i]
    if "-P" in head or "-S" in head or "--safe-path" in head:
        return cmd
    return [*head, "-P", *cmd[i:]]


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    global _LOG_PATH
    ap = argparse.ArgumentParser(prog="doclens.update_agent")
    ap.add_argument("--target", required=True)
    ap.add_argument("--channel", default="stable", choices=("stable", "dev"))
    ap.add_argument("--pid", type=int, required=True, help="发起升级的 GUI 进程 pid")
    ap.add_argument("--port", type=int, required=True, help="发起实例的端口")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--workdir", default="")
    ap.add_argument("--token", default="", help="prepare 握手 token（发起进程生成）")
    ap.add_argument("--launch-argv", default="", help="发起实例的原始 sys.argv（JSON；relaunch 原样重启用）")
    ap.add_argument("--global-dir", default="", help="覆盖状态/锁目录（测试用）")
    args = ap.parse_args(argv)

    try:
        launch_argv: list = json.loads(args.launch_argv) if args.launch_argv else []
    except ValueError:
        launch_argv = []
    fallback_inst = {"pid": args.pid, "port": args.port, "workdir": args.workdir, "argv": launch_argv}

    # 状态目录：默认 <数据目录>；不 import doclens.web_v2（宿主已死）
    if args.global_dir:
        gdir = Path(args.global_dir)
    else:
        from doclens.updater import state_dir as _sd  # 轻量：只 import config

        gdir = _sd()
    state_file = gdir / "update_state.json"
    _LOG_PATH = gdir / "logs" / "update.log"
    _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

    def _write(status: str, **extra) -> None:
        st = {}
        try:
            st = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        st.update(status=status, **extra)
        if status in ("ok", "failed"):
            st["finished_at"] = time.time()
        tmp = state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, state_file)

    lock = acquire_lock(lock_path(gdir))
    if lock is None:
        _log("another update agent holds the install lock — abort")
        _write("failed", message="another update is in progress")
        return 2
    try:
        instances = discover_instances()
        _log(f"discovered {len(instances)} process(es): "
             + ", ".join(f"{i['pid']}:{i['kind']}" for i in instances))
        token = args.token or str(time.time_ns())
        collected = graceful_stop(instances, token=token, known={args.pid: args.port})
        # 发起实例若没来得及应答 prepare 也保证被重启（带它的原始 argv）
        if not any(c["pid"] == args.pid for c in collected):
            collected.append(fallback_inst)
        _write("pending", instances=collected, message="processes stopped; installing")
        # 确认全部退出再 pip（.pyd 锁）
        time.sleep(1.0)
        ok, tail = run_pip(args.channel, args.target)
        now = _installed_version_now()
        plan = relaunch(collected)
        # relaunch 后探测实际端口：发行版端口冲突会递增（ADR-0044），前端 overlay
        # 轮询的是旧端口——Linux 无窗口场景下新实例跳端口后前端永远等不到 target
        # （2026-12-26 腾讯云：7060 → 7061/7062）。探测各实例实际监听端口并写回。
        actual = _probe_actual_ports(collected)
        hint = ("" if plan == "self"
                else "；由 supervisor/容器负责重启（未自动拉起）" if plan == "supervisor"
                else "；容器部署请重建镜像")
        if ok:
            _write("ok", message=now + hint, instances=actual, relaunch=plan)
            _log(f"update ok: now {now} (relaunch={plan})")
        else:
            _write("failed", message=tail[-800:], instances=actual, relaunch=plan)
            _log(f"update failed (still {now})")
        return 0 if ok else 1
    except Exception as e:  # noqa: BLE001 —— 任何异常都要落终态 + 尽量拉回实例
        _log(f"agent error: {e!r}")
        _write("failed", message=repr(e)[:800])
        try:
            relaunch([fallback_inst])
        except Exception:  # noqa: BLE001
            pass
        return 1
    finally:
        try:
            lock.close()
            lock_path(gdir).unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
