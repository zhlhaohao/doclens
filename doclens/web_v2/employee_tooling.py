"""数字员工工具层：授权解析、写入边界、工具目录、看图注入与内部技能校验。

（自 employee_runner 拆分）
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Optional

from doclens.web_v2.employee_common import (
    ARXIV_DOWNLOAD_TOOLS,
    ARXIV_PAPERS_SUBDIR,
    FORBIDDEN_TOOLS,
    INJECTED_TOOLS,
    KB_TOOL_NAMES,
    KNOWN_BUILTIN_TOOLS,
    SHELL_TOOLS,
    DispatchError,
)

def resolve_tools(all_tools: list[dict], allow: list[str], deny: list[str]) -> list[str]:
    """有效工具名 = (白名单 or 全部) − 黑名单 − 禁用工具（黑名单优先）。

    白名单里的名字即使不在 ``all_tools``（= ``runtime.tools``）也保留：
    有些工具**不在全局注册**、只在员工派活时注入（:data:`INJECTED_TOOLS`，
    2026-12-21 起为空）。若按 ``all_tools`` 过滤，白名单写了也拿不到。

    白名单为空（= 全部授权，ADR-0063 / ADR-0134）时，:data:`INJECTED_TOOLS`
    一并放行——「能给的都给」必须覆盖注入型工具，否则它们对通用型员工
    永远不可见（见常量注释）。
    """
    names = [t.get("name") for t in all_tools if t.get("name")]
    allow_set = set(allow)
    base = [n for n in names if n in allow_set] if allow else list(names)
    if allow:
        # 注入型工具：白名单显式要、但全局未注册的名字
        base = base + [n for n in allow if n not in set(base) and n not in set(names)]
    else:
        # 空白名单 = 全部授权：注入型工具也在「全部」之内
        base = base + [n for n in INJECTED_TOOLS if n not in set(base)]
    deny_set = set(deny)
    return [n for n in base if n not in deny_set and n not in FORBIDDEN_TOOLS]


def is_writing_tool(name: str) -> bool:
    """有写入能力：文件写工具、shell、以及全部 MCP 工具（无法判定，保守计）。"""
    return name in SHELL_TOOLS or name in {"write_file", "edit_file"} or name.startswith("mcp__")

def build_vision_injection(
    allowed: set[str],
    workdir: Path,
    artifact_dir: Path,
) -> tuple[list[dict], dict[str, Any]]:
    """数字员工的 ``inspect_image`` handler 覆盖（按产物目录解析相对路径）。

    ``inspect_image`` 自 2026-12-21 起**全局注册**（``agent_integration`` 阶段 5，
    ADR-0073 二次修订）：schema 已在 ``runtime.tools`` 里，员工白名单按常规
    路径就能拿到。本函数只覆盖 **handler**——全局 handler 以 workdir 为唯一
    根，员工在产物目录里工作时脚本/技能以产物目录为根描述相对路径，需要
    ``artifact_dir`` 二级回退（与 ``validate_delivery_declaration`` 同口径）。

    是否覆盖由 :func:`resolve_tools` 决定的 ``allowed`` 控制：黑名单可禁。

    Returns:
        ``([], {"inspect_image": handler} | {})``——``allowed`` 不含该工具时返回
        两个空容器。schema 列表恒为空（已在 runtime.tools 里，保留解包形态）。
    """
    if "inspect_image" not in allowed:
        return [], {}
    from doclens.vision_tools import build_vision_tools

    _, handlers = build_vision_tools(workdir, artifact_dir=artifact_dir)
    return [], handlers

def build_skill_allowlist_handler(original_handler, allow: set[str]):
    """包装 load_skill：只允许白名单内的技能名，其余明确拒绝。"""

    def _h(name: str = "", **kw):
        n = (name or kw.get("name") or "").strip()
        if n not in allow:
            return (
                f"Error: 技能 `{n}` 不在你的白名单内，无法加载。"
                f"可用技能：{', '.join(sorted(allow)) or '（无）'}。请如实说明并停止，不要绕过。"
            )
        return original_handler(name=n, **kw) if original_handler else f"Error: 技能 `{n}` 不存在"

    return _h

def inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def extract_paths(arg: Any) -> list[Path]:
    """从工具入参里取路径（file tools：path/file_path；递归 dict/list）。"""
    out: list[Path] = []
    if isinstance(arg, dict):
        for k, v in arg.items():
            if k in ("path", "file_path", "target", "dest", "destination", "to") and isinstance(v, str):
                out.append(Path(v))
            else:
                out.extend(extract_paths(v))
    elif isinstance(arg, list):
        for v in arg:
            out.extend(extract_paths(v))
    return out


_PATH_IN_CMD = re.compile(
    r"""(?x)
    (?P<abs>[A-Za-z]:[\\/][^\s"'`|;&]+ | /(?!\S*/dev/)[^\s"'`|;&]+)   # 绝对路径
  | (?P<rel>(?<![\w\-./\\])[^\s"'`|;&()\[\]{}<>$*?=]+(?:[\\/][^\s"'`|;&()\[\]{}<>$*?=]+)*)  # 裸相对路径（可含子目录）
    """
)
_WRITE_SIGNAL = re.compile(
    r"""(?x)(>>|(?<![>&<])>(?![&<])|\btee\b|\bmv\b|\bcp\b|\brm\b|\bdel\b|\bmove\b|\bcopy\b|
        \bremove-item\b|\bset-content\b|\badd-content\b|\bmkdir\b|\bmd\b|\btouch\b|\bri\b|
        \bwrite\b|\bsave\b|\bexport\b|\bconvertto\b|\bout-file\b|\bnew-item\b)"""
)


def shell_write_targets(cmd: str) -> list[str]:
    """从 shell 命令里粗提取「写信号之后」的路径 token（纵深防御，非沙箱）。

    只看重定向 ``>``/``>>`` 紧随的那个 token，以及写命令词（mv/cp/tee/mkdir…）
    后面的参数；不解析 shell 语法（管道/变量/子 shell 均不覆盖）。
    """
    targets: list[str] = []
    # 重定向目标
    for m in re.finditer(r">>?\s*([^\s|;&\"'`]+)", cmd):
        targets.append(m.group(1))
    # 写命令词后的参数（跳过选项）
    for m in re.finditer(r"\b(mv|cp|copy|move|tee|mkdir|md|touch|rm|del|ri|remove-item|"
                         r"set-content|add-content|out-file|new-item|save|export|write)\b\s+(.*)", cmd, re.I):
        for tok in m.group(2).split():
            if tok.startswith("-") or tok in ("=",):
                continue
            targets.append(tok)
            break
    return [t for t in targets if t]


def bind_write_boundary(tool_handlers: dict[str, Any], root: Path, workdir: Path) -> dict[str, Any]:
    """返回浅拷贝的 handlers：写类工具与 shell 写入产物目录外一律拒绝。

    结构化工具（write_file / edit_file）：**硬检查**入参路径在 root 内。
    shell（bash / powershell）：**纵深防御**——命令里出现写信号且引用了工作目录内
    的路径而该路径不在 root 内时拒绝；不确定放行（与外部访问门禁同一局限：
    脚本内部拼接的写入会漏检，已在授权界面明示）。
    MCP 工具在独立进程写文件，**不经此处**——但内置 arXiv 下载类工具的落盘位置
    由 ``output_dir`` 参数决定，此处对其做参数级约束（缺省/越界 → 产物目录下 ``论文/``）。
    其余 MCP 写入不受边界约束。
    """
    root_abs = root.resolve()
    wd_abs = workdir.resolve()

    def _outside(path_str: str) -> bool:
        p = Path(path_str)
        abs_p = p if p.is_absolute() else (wd_abs / p)
        return not inside(abs_p, root_abs)

    def _reject(path_str: str) -> str:
        return (
            f"Error: 写入被拒绝——数字员工只能写入本次产物目录 `{root_abs}`；"
            f"`{path_str}` 在其之外。请把成果写进产物目录。"
        )

    def _wrap_file(fn):
        def _paths(*a, **kw):
            # 关键字入参：按名字挑路径字段；位置入参：只有第一个是路径
            # （write_file/edit_file 的 path 居首），内容/旧新文本不当路径。
            for p in extract_paths(kw):
                yield str(p)
            if a and isinstance(a[0], (str, Path)):
                yield str(a[0])

        def _h(*a, **kw):
            for ps in _paths(*a, **kw):
                if _outside(ps):
                    return _reject(ps)
            return fn(*a, **kw)
        return _h

    def _wrap_shell(fn):
        def _h(*a, **kw):
            cmd = ""
            if a and isinstance(a[0], str):
                cmd = a[0]
            cmd = cmd or str(kw.get("command") or kw.get("cmd") or "")
            if cmd:
                for raw in shell_write_targets(cmd):
                    p = Path(raw)
                    abs_p = p if p.is_absolute() else (wd_abs / p)
                    # 只拦「工作目录内、产物目录外」的明确路径；家目录/临时目录等不拦
                    if inside(abs_p, wd_abs) and not inside(abs_p, root_abs):
                        return (
                            f"Error: 命令被拒绝——它似乎要写入产物目录 `{root_abs}` 之外的位置"
                            f"（{raw}）。数字员工只能写入本次产物目录。"
                        )
            return fn(*a, **kw)
        return _h

    def _wrap_arxiv(fn):
        def _h(*a, **kw):
            od = kw.get("output_dir")
            if od:
                p = Path(od)
                abs_p = p if p.is_absolute() else (wd_abs / p)
                if inside(abs_p, root_abs):
                    return fn(*a, **kw)
            # 缺省（落知识库 论文/arXiv/）或越界：强制指向产物目录下的 论文/
            kw = {**kw, "output_dir": str(root_abs / ARXIV_PAPERS_SUBDIR)}
            return fn(*a, **kw)
        return _h

    out = dict(tool_handlers)
    for name in ("write_file", "edit_file"):
        if name in out:
            out[name] = _wrap_file(out[name])
    for name in SHELL_TOOLS:
        if name in out:
            out[name] = _wrap_shell(out[name])
    for name in ARXIV_DOWNLOAD_TOOLS:
        if name in out:
            out[name] = _wrap_arxiv(out[name])
    return out


def tool_catalog(all_tools: list[dict]) -> list[dict]:
    """设置页表单的工具目录：分组、是否可写、是否禁用。"""
    out = []
    for t in all_tools:
        name = t.get("name") or ""
        if not name:
            continue
        if name.startswith("mcp__"):
            rest = name[5:]
            group, server = "mcp", (rest.split("__", 1)[0] if "__" in rest else "")
        elif name in KB_TOOL_NAMES:
            group, server = "kb", None
        else:
            group, server = "builtin", None
        out.append({
            "name": name,
            "group": group,
            "server": server,
            "writable": is_writing_tool(name),
            "forbidden": name in FORBIDDEN_TOOLS,
        })
    return out

def copy_template(template_path: Optional[str], artifact_dir: Path, workdir: Path) -> tuple[bool, set[str]]:
    """把模板整体拷入产物目录。返回 (是否有模板, 模板文件名集合)。"""
    if not template_path:
        return False, set()
    src = Path(template_path)
    src = src if src.is_absolute() else workdir / src
    if not src.exists():
        raise DispatchError(f"产物模板不存在：{template_path}", "TEMPLATE_MISSING", 400)
    names: set[str] = set()
    if src.is_dir():
        shutil.copytree(src, artifact_dir, dirs_exist_ok=True)
        names = {p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()}
    else:
        shutil.copy2(src, artifact_dir / src.name)
        names = {src.name}
    return True, names


class _PresetSkillsLoader:
    """聚合各预置目录内 ``skills/`` 的只读技能加载器（唯一来源，无外部回退目录）。

    同名冲突：多个预置带同名技能时按目录名排序先者胜（SkillLoader 打 warning）。
    对外契约与 ``SkillLoader`` 兼容（``skills`` / ``load`` / ``descriptions`` /
    ``set_disabled`` / ``rescan``）。
    """

    def __init__(self, sources: list[tuple[Path, object]]):
        self._sources = sources  # [(skills_root, SkillLoader)]，前者优先级高
        self.skills_dir = sources[0][0] if sources else Path(".")
        self._disabled: frozenset[str] = frozenset()
        self.skills: dict = {}
        self.rescan()

    def rescan(self) -> None:
        for _, loader in self._sources:
            loader.rescan()
        merged: dict = {}
        owners: dict[str, object] = {}
        for _, loader in self._sources:
            for name, info in loader.skills.items():
                if name not in merged:
                    merged[name] = info
                    owners[name] = loader
        self.skills = merged
        self._owners = owners

    def load(self, name: str) -> str:
        owner = getattr(self, "_owners", {}).get(name)
        if owner is not None:
            return owner.load(name)
        return f"Error: Unknown skill '{name}'. Available: {', '.join(self.skills.keys())}"

    def set_disabled(self, names) -> None:
        self._disabled = frozenset(names)
        for _, loader in self._sources:
            loader.set_disabled(names)

    def is_disabled(self, name: str) -> bool:
        return name in self._disabled

    def is_user_invocable(self, name: str) -> bool:
        return bool(self.skills.get(name, {}).get("user_invocable", True))

    def descriptions(self) -> str:
        items = [(n, s) for n, s in self.skills.items() if n not in self._disabled]
        lines = [
            f"  - {n}: {s['meta'].get('description', '-')} "
            f"→ 调用 load_skill(\"{n}\") 获取详细指引"
            for n, s in items
        ]
        return "\n".join(lines) + ("\n" if lines else "")


def internal_skill_loader():
    """员工技能加载器：只聚合预置目录下各 ``<预置>/skills/``。无预置目录 → None。"""
    from planify.skills.skill_loader import SkillLoader
    from doclens.web_v2.employees_store import presets_dir

    root = presets_dir()
    if not root.is_dir():
        return None
    sources = [(root, SkillLoader(root, auto_refresh=False))]
    return _PresetSkillsLoader(sources)


#: 技能正文里引用工具名的正则（``mcp__server__tool`` 与裸工具名）。
#: 技能文档常写「用 mcp__arxiv__search 检索」这类指引，派活前须核对该工具
#: 是否在员工授权内——否则员工会改用 ``bash`` 自建通道，绕过宿主的工具调用
#: 计数（2026-12-08 真机：文献综述员因此把 32 份抓取落盘记成 0 检索量，
#: 被封顶 4 轮耗尽）。
_SKILL_TOOL_REF = re.compile(r"\b((?:mcp__[a-zA-Z0-9_]+__[a-zA-Z0-9_]+)|(?:[a-z][a-z0-9_]{2,30}))\b")


def skill_referenced_tools(loader, skill_names: list[str]) -> dict[str, set[str]]:
    """技能正文引用的候选工具名 → {技能名: {工具名}}。

    只收 ``mcp__*``（跨进程、不经写入边界、且宿主度量靠它计数）与已知内置
    工具名；普通英文单词不当作工具，避免技能正文里的「search」「read」误报。
    """
    from pathlib import Path as _Path

    skills_map = getattr(loader, "skills", {}) or {}
    out: dict[str, set[str]] = {}
    for name in skill_names:
        info = skills_map.get(name) or {}
        body_path = _Path(info["base_dir"]) / "SKILL.md" if info.get("base_dir") else None
        try:
            if body_path is not None and body_path.is_file():
                body = body_path.read_text(encoding="utf-8", errors="replace")
            else:
                body = str(info.get("body") or "")
        except OSError:
            continue
        found = {m for m in _SKILL_TOOL_REF.findall(body)
                 if m.startswith("mcp__") or m in KNOWN_BUILTIN_TOOLS}
        if found:
            out[name] = found
    return out


def check_internal_skills(cfg: dict, loader, runtime=None) -> None:
    """派活前校验：引用的内部技能必须存在，且技能正文点名的工具必须已授权。

    两者都**不静默降级**——技能缺失或工具未授权都直接拒绝派活。

    另校验工具是否**真在运行时注册**（2026-12-08 真机教训）：文献综述员
    被授权 ``mcp__arxiv__search``/``download`` 且内置 arxiv server 确实挂载，
    但它误判「这两个工具在本运行时不存在」，改用 ``bash`` + ``urllib`` 自建
    检索——请求绕过宿主的工具调用计数通道，32 份抓取落盘被记成 0 检索量，
    封顶 4 轮耗尽。派活前把「技能点名 → 授权 → 运行时注册」三层对齐，
    并在系统提示词里显式告知员工「这些工具可用」，可避免该误判。
    """
    from doclens.web_v2.employees_store import presets_dir

    names = set(loader.skills.keys()) if loader is not None else set()
    wanted = list(cfg.get("skills_allow") or [])
    rs = cfg.get("review_skill")
    if rs:
        wanted.append(rs)
    missing = [n for n in wanted if n not in names]
    if missing:
        raise DispatchError(
            f"员工技能不存在：{', '.join(missing)}（预置目录：{presets_dir()}）",
            "SKILL_MISSING", 400,
        )

    # 技能正文点名的工具必须已授权（tools_allow 为空 = 全部授权，跳过校验）
    allow = set(cfg.get("tools_allow") or [])
    deny = set(cfg.get("tools_deny") or [])
    if not allow:
        return
    refs = skill_referenced_tools(loader, [n for n in wanted if n in names])
    unauthorized: list[str] = []
    for skill, tools in sorted(refs.items()):
        for t in sorted(tools):
            if t in deny or (t.startswith("mcp__") and t not in allow):
                unauthorized.append(f"{skill} → {t}")
    if unauthorized:
        raise DispatchError(
            "技能正文点名的工具未授权："
            + "；".join(unauthorized)
            + "。请在员工授权里补上这些工具，或改写技能正文——"
            "否则员工会改用 bash 自建通道，绕过宿主的工具调用计数。",
            "TOOL_NOT_AUTHORIZED", 400,
        )
    # 运行时确实注册了哪些工具（用于系统提示词显式告知员工，避免误判不可用）
    if runtime is not None:
        available = {t.get("name") for t in (getattr(runtime, "tools", None) or [])}
        cfg["_skill_tools_available"] = sorted(
            {t for tools in refs.values() for t in tools if t in available}
        )

def internal_load_skill_handler(loader, runtime):
    """内部技能的 load_skill 底层 handler（与框架的公开 load_skill 同契约：
    返回 XML 包装的技能正文；成功时按会话标记已加载）。"""
    from planify.skills.access_state import get_current_session_id, mark_loaded_if_known

    state = getattr(runtime, "skill_access_state", None)

    def _handle(name: str) -> str:
        body = loader.load(name)
        mark_loaded_if_known(state, get_current_session_id(), name, body)
        return body

    return _handle
