"""数字员工存储层（ADR-0070/0063）。

机器级单层 JSON ``~/.doclens/digital_employees.json``（开发 ``~/.cortex/``），
与模型预设、MCP 配置同位；**不含密钥**（模型只存预设引用），不参与知识库
Git 同步，不随知识库切换而变。出厂为空、不预置。

线程安全：文件读写经进程内锁串行化；写采用临时文件 + ``os.replace`` 原子替换。
"""
import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from doclens.config import get_global_cortex_dir
from doclens.web_v2.models.employee import (
    DEFAULT_TOOL_ALLOWLIST,
    EmployeeBase,
    EmployeeCreate,
)

_LOCK = threading.Lock()
_SCHEMA_VERSION = 1

# 持久化字段白名单（= EmployeeBase 的字段）
_FIELDS = tuple(EmployeeBase.model_fields.keys())


class EmployeeError(Exception):
    """员工操作错误（名称冲突、未找到、进行中不可删等），由 API 层映射为 4xx。"""

    def __init__(self, msg: str, *, code: str = "EMPLOYEE_ERROR", extra: Optional[dict] = None):
        super().__init__(msg)
        self.code = code
        self.extra = extra or {}


def _path():
    return get_global_cortex_dir() / _FILENAME


def _empty() -> dict:
    return {"version": _SCHEMA_VERSION, "employees": []}


def _load() -> dict:
    p = _path()
    if not p.exists():
        return _empty()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("employees"), list):
        return _empty()
    return data


def _save(data: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _normalize_name(name: str) -> str:
    """员工名归一（唯一性比较口径）：去首尾空白 + casefold（大小写不敏感）。"""
    return name.strip().casefold()


def _llm_preset_ids() -> set[str]:
    try:
        from doclens.web_v2 import presets_store

        return {p["id"] for p in presets_store.list_presets(kind="llm")}
    except Exception:  # noqa: BLE001
        return set()


_FILENAME = "digital_employees.json"
#: 预置目录名（全局数据目录 ``~/.doclens`` / ``~/.cortex`` 下，唯一来源）
PRESETS_DIRNAME = "employee_presets"


def _iter_preset_skill_dirs() -> list[Path]:
    """全部预置 ``skills/`` 下含 ``SKILL.md`` 的技能目录（按路径排序，确定序）。"""
    root = presets_dir()
    if not root.is_dir():
        return []
    out: list[Path] = []
    for pdir in sorted(root.iterdir()):
        sdir = pdir / "skills"
        if pdir.is_dir() and sdir.is_dir():
            out.extend(sorted(d for d in sdir.iterdir() if d.is_dir() and (d / "SKILL.md").is_file()))
    return out


def internal_skill_names() -> set[str]:
    """可见技能名集合 = 全部预置自带技能（技能只来自预置目录）。"""
    return {d.name for d in _iter_preset_skill_dirs()}


def _decorate(emp: dict) -> dict:
    """补派生字段（预设缺失 / 员工技能缺失标记），去除非模型字段。"""
    out = {k: emp.get(k) for k in ("id", "name", "created_at", "updated_at", *_FIELDS)}
    # 工作模式缺省兜底（ADR-0071）：旧员工无此字段 = 先做后评，零迁移
    if not out.get("work_mode"):
        out["work_mode"] = "work_first"
    # 全库可写缺省兜底（ADR-0134）：旧员工无此字段 = 仅产物目录，零迁移
    if out.get("workdir_write") is None:
        out["workdir_write"] = False
    # 免检通过缺省兜底（ADR-0134）：旧员工无此字段 = 正常门槛判定，零迁移
    if out.get("unconditional_pass") is None:
        out["unconditional_pass"] = False
    if out.get("review_scope") is None:
        out["review_scope"] = None
    llm_ids = _llm_preset_ids()
    # 空 model_preset_id = 跟随主会话当前激活模型（2026-12-11 用户决策），不算缺失；
    # 非空但查不到 id 才是配置错误（预设被删 / 从别处拷来的配置）。
    pid = str(out.get("model_preset_id") or "").strip()
    out["model_missing"] = bool(pid) and pid not in llm_ids
    review_list = out.get("review_model_presets") or []
    out["review_model_missing"] = any(pid not in llm_ids for pid in review_list)
    if out.get("tools_allow") is None:
        out["tools_allow"] = list(DEFAULT_TOOL_ALLOWLIST)
    if out.get("tools_deny") is None:
        out["tools_deny"] = []
    if out.get("skills_allow") is None:
        out["skills_allow"] = []
    if out.get("review_model_presets") is None:
        out["review_model_presets"] = []
    names = internal_skill_names()
    missing = [n for n in (out.get("skills_allow") or []) if n not in names]
    if out.get("review_skill") and out["review_skill"] not in names:
        missing.append(out["review_skill"])
    out["skills_missing"] = missing
    return out


# ---------------------------------------------------------------------------
# 公共 API
# ---------------------------------------------------------------------------


def list_employees() -> list[dict]:
    with _LOCK:
        data = _load()
    return [_decorate(e) for e in data["employees"]]


def get_employee(emp_id: str) -> Optional[dict]:
    with _LOCK:
        data = _load()
    for e in data["employees"]:
        if e.get("id") == emp_id:
            return _decorate(e)
    return None


def get_employee_by_name(name: str) -> Optional[dict]:
    key = _normalize_name(name)
    with _LOCK:
        data = _load()
    for e in data["employees"]:
        if _normalize_name(e.get("name", "")) == key:
            return _decorate(e)
    return None


def create_employee(payload: EmployeeCreate) -> dict:
    name = _normalize_name(payload.name)
    with _LOCK:
        data = _load()
        if any(_normalize_name(e.get("name", "")) == name for e in data["employees"]):
            raise EmployeeError(f"员工名已存在：{name}", code="NAME_CONFLICT")
        now = _now()
        emp = {"id": _new_id(), "name": name, "created_at": now, "updated_at": now}
        for f in _FIELDS:
            v = getattr(payload, f)
            emp[f] = list(v) if isinstance(v, list) else v
        data["employees"].append(emp)
        _save(data)
    return _decorate(emp)


def update_employee(emp_id: str, updates: dict) -> dict:
    """updates = 已通过 Pydantic 校验的「仅要改的字段」字典（exclude_unset）。"""
    with _LOCK:
        data = _load()
        target = next((e for e in data["employees"] if e.get("id") == emp_id), None)
        if target is None:
            raise EmployeeError("员工不存在", code="NOT_FOUND")
        if "name" in updates:
            new_name = _normalize_name(updates["name"])
            if any(
                _normalize_name(e.get("name", "")) == new_name and e is not target
                for e in data["employees"]
            ):
                raise EmployeeError(f"员工名已存在：{new_name}", code="NAME_CONFLICT")
            updates = {**updates, "name": new_name}
        for k, v in updates.items():
            if k in _FIELDS or k == "name":
                target[k] = list(v) if isinstance(v, list) else v
        target["updated_at"] = _now()
        _save(data)
    return _decorate(target)


def delete_employee(emp_id: str) -> bool:
    """真删除（2026-12-14 决议：没有停用态，不想用就删）。**不连带删内部技能**——
    技能可能被其他员工共用（六只工蜂共用一份）或被用户自建的员工引用。"""
    with _LOCK:
        data = _load()
        before = len(data["employees"])
        data["employees"] = [e for e in data["employees"] if e.get("id") != emp_id]
        if len(data["employees"]) == before:
            raise EmployeeError("员工不存在", code="NOT_FOUND")
        _save(data)
    return True


# ---------------------------------------------------------------------------
# 员工预置（随包分发的模板，新增员工的拷贝源；ADR-0116 补记）
# ---------------------------------------------------------------------------

#: 多实例预置：可反复新增，名字自动 `<基名>-N`（现有最大编号 +1，不复用）
MULTI_INSTANCE_PRESETS: frozenset[str] = frozenset({"worker-bee"})


def presets_dir() -> Path:
    """预置唯一来源目录 = 全局数据目录 ``~/.doclens/employee_presets``（开发 ``~/.cortex/``）。

    不依赖包内文件或 cwd；预置自带技能留在各自 ``<预置>/skills/`` 内直接加载。
    """
    return get_global_cortex_dir() / PRESETS_DIRNAME


def _preset_names(installed: list[dict]) -> list[str]:
    return [str(e.get("name") or "") for e in installed]


def _norm_name(name: str) -> str:
    """与 employees_store._normalize_name 同口径（去首尾空白 + casefold）：
    员工名唯一键是大小写不敏感的，预置判重不能用精确匹配——本机在册 `paperbanana`
    与预置 `PaperBanana` 精确比较不等，会把已入库的预置误判成「可新增」。"""
    return str(name or "").strip().casefold()


def _instance_prefix_match(name: str, base: str) -> bool:
    """`name` 是否属于基名 `base` 的实例族：等于基名，或 `<基名>-<数字>`。大小写不敏感。"""
    n, b = _norm_name(name), _norm_name(base)
    return n == b or (n.startswith(b + "-") and n[len(b) + 1:].isdigit())


def _next_instance_name(base: str, installed_names: list[str]) -> str:
    """`<基名>-N`：取现有最大编号 + 1。编号只增不复用（历史派活记录记着旧名字）。

    没有任何实例时返回 ``<基名>-1``；裸基名（无 -N）的在册员工视为第 0 号、不参与编号，
    避免把手工建的「工蜂」与实例混为一谈。
    """
    import re

    pat = re.compile(r"^" + re.escape(base) + r"-(\d+)$", re.IGNORECASE)
    nums = [int(m.group(1)) for n in installed_names if (m := pat.match(n))]
    return f"{base}-{(max(nums) + 1) if nums else 1}"


def list_presets(installed: Optional[list[dict]] = None) -> list[dict]:
    """列出全部预置及其入库状态。目录不存在（开发态裁剪）→ 空列表，不抛。"""
    if installed is None:
        installed = list_employees()
    installed_names = _preset_names(installed)
    root = presets_dir()
    out: list[dict] = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        f = d / "employee.json"
        if not d.is_dir() or not f.is_file():
            continue
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        base = str(raw.get("name") or d.name)
        multi = d.name in MULTI_INSTANCE_PRESETS
        if multi:
            installed_as = sorted(n for n in installed_names if _instance_prefix_match(n, base))
        else:
            installed_as = [n for n in installed_names if _norm_name(n) == _norm_name(base)]
        skills_dir = d / "skills"
        out.append({
            "preset": d.name,
            "name": base,
            "description": str(raw.get("description") or ""),
            "work_mode": str(raw.get("work_mode") or "work_first"),
            "multi_instance": multi,
            "installed": (not multi) and bool(installed_as),
            "installed_as": installed_as,
            "next_name": _next_instance_name(base, installed_names) if multi else base,
            "skills": sorted(p.name for p in skills_dir.iterdir() if p.is_dir()) if skills_dir.is_dir() else [],
        })
    return out


def preset_skill_dirs(preset: Optional[str] = None) -> list[Path]:
    """预置技能目录列表（供运行时聚合加载器使用）。``preset`` 非空时限定单个预置。"""
    root = presets_dir()
    out: list[Path] = []
    if preset:
        candidates = [root / preset]
    elif root.is_dir():
        candidates = sorted(p for p in root.iterdir() if p.is_dir())
    else:
        candidates = []
    for pdir in candidates:
        sdir = pdir / "skills"
        if sdir.is_dir():
            out.append(sdir)
    return out


#: 允许用 ``@<文件名>`` 引用预置目录内 Markdown 文件的长文本字段（入库时内联展开）。
#: 只对预置生效：用户经 API 直接创建员工时字段按字面值，``@`` 开头不展开。
_PRESET_TEXT_REF_FIELDS = ("prompt", "review_criteria")


def _expand_preset_text(value: object, preset_dir: Path, field: str) -> object:
    """``@<文件名>`` → 读预置目录下该文件正文（Markdown 原样内联）；其他值原样返回。

    只认预置目录内的相对文件名——含路径分隔符或 ``..`` 一律拒绝，不让预置引用
    目录外的文件。缺文件 / 空文件抛 ``PRESET_INVALID``，在入库**之前**失败，
    不留半成品。非字符串（含 None）原样返回，交由 ``EmployeeCreate`` 校验。
    """
    if not (isinstance(value, str) and value.startswith("@")):
        return value
    name = value[1:].strip()
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise EmployeeError(f"{field} 的文件引用不合法：{value!r}", code="PRESET_INVALID")
    f = preset_dir / name
    if not f.is_file():
        raise EmployeeError(f"{field} 引用的文件不存在：{name}", code="PRESET_INVALID")
    text = f.read_text(encoding="utf-8").strip()
    if not text:
        raise EmployeeError(f"{field} 引用的文件为空：{name}", code="PRESET_INVALID")
    return text


def create_from_preset(preset: str, installed: Optional[list[dict]] = None) -> dict:
    """从预置新增一个员工：读 employee.json → 算名字 → 展开文本引用 → 过模型校验入库。

    技能不复制：员工只引用技能名，运行时直接从预置目录 ``skills/`` 加载（同名多预置共存时
    按预置目录名序先者胜），不存在其他技能目录。

    单实例预置已入库 → ``PRESET_ALREADY_INSTALLED``（409）；预置不存在 → ``PRESET_NOT_FOUND``（404）；
    ``prompt`` / ``review_criteria`` 的 ``@文件`` 引用不合法 → ``PRESET_INVALID``。
    """
    if installed is None:
        installed = list_employees()
    item = next((p for p in list_presets(installed) if p["preset"] == preset), None)
    if item is None:
        raise EmployeeError(f"预置不存在：{preset}", code="PRESET_NOT_FOUND")
    if item["installed"]:
        raise EmployeeError(
            f"「{item['name']}」已在册（{', '.join(item['installed_as'])}）——要更新请先删除再新增",
            code="PRESET_ALREADY_INSTALLED",
        )
    preset_dir = presets_dir() / preset
    raw = json.loads((preset_dir / "employee.json").read_text(encoding="utf-8"))
    for field in _PRESET_TEXT_REF_FIELDS:
        if field in raw:
            raw[field] = _expand_preset_text(raw[field], preset_dir, field)
    raw["name"] = item["next_name"]
    try:
        return create_employee(EmployeeCreate(**raw))
    except TypeError as e:
        raise EmployeeError(f"预置 {preset} 的 employee.json 不合法：{e}", code="PRESET_INVALID") from None
    except ValidationError as e:
        raise EmployeeError(f"预置 {preset} 的 employee.json 不合法：{e}", code="PRESET_INVALID") from e
