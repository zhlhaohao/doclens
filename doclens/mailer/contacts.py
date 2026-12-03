"""通讯录：人名 → 邮箱（机器级本地资产 ``contacts.json``）。

文件位置 = 全局配置目录（开发 ``~/.cortex``，发行版 ``~/.doclens``）下
``contacts.json``，结构::

    {
      "me": "lianghao@example.com",
      "contacts": {
        "张伟": {"email": "zhangwei@example.com", "aliases": ["张总", "ZW"]},
        "李娜": {"email": "lina@example.com"}
      }
    }

解析规则（ADR-0066）：
- ``me``（大小写不敏感）→ 顶层 ``me`` 地址；未配置拒发
- 精确匹配人名或别名（大小写不敏感）→ 替换为地址
- 同一输入匹配到**多个不同地址** → 拒发并返回候选（直接投递下唯一的安全网；
  多个键指向同一地址不算歧义）
- 无命中 → 当邮箱地址原样使用（通讯录是便利不是白名单）

文件不存在 / 损坏 → 空通讯录（裸邮箱照常可用，``me`` 与人名拒发）。
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

CONTACTS_FILENAME = "contacts.json"
ME_KEYWORD = "me"

# 收件人字段分隔：逗号 / 分号 + 两端空白（工具参数给字符串时按此切分；
# 列表形态由调用方直接传列表）
_SPLIT_RE = re.compile(r"[,;]\s*")


class ContactResolutionError(ValueError):
    """收件人无法唯一解析——消息里带候选清单，供模型转问用户。"""


def contacts_path() -> Path:
    """通讯录文件路径（全局配置目录下 ``contacts.json``）。"""
    from doclens.config import get_global_cortex_dir

    return get_global_cortex_dir() / CONTACTS_FILENAME


def load_contacts(path: Optional[Path] = None) -> Dict[str, Any]:
    """读通讯录；不存在/损坏返回空结构 ``{"me": None, "contacts": {}}``。

    损坏时记 warning 不抛——裸邮箱照常可用，不让一个坏文件把发信整体拖死。
    """
    p = path or contacts_path()
    if not p.exists():
        return {"me": None, "contacts": {}}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("[mailer] 通讯录读取失败（%s）：%s", p, e)
        return {"me": None, "contacts": {}}
    if not isinstance(raw, dict):
        logger.warning("[mailer] 通讯录格式错误（顶层须为对象）：%s", p)
        return {"me": None, "contacts": {}}
    contacts = raw.get("contacts")
    if not isinstance(contacts, dict):
        contacts = {}
    me = raw.get("me")
    return {"me": me if isinstance(me, str) and me.strip() else None, "contacts": contacts}


# 轻量邮箱形态校验：含 @、两侧非空、无空白。不做 RFC 全量校验——
# 目的是把「明显是人名却没命中通讯录」的输入拦下来（如「张总」被当地址发出去）。
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+$")


def looks_like_email(value: str) -> bool:
    return bool(_EMAIL_RE.match(value))


def _build_index(contacts: Dict[str, Any]) -> Dict[str, List[Tuple[str, str]]]:
    """构建 ``小写标识 → [(人名, 邮箱), ...]`` 索引（人名 + 别名都进）。"""
    index: Dict[str, List[Tuple[str, str]]] = {}
    for name, entry in contacts.items():
        if not isinstance(entry, dict):
            continue
        email = entry.get("email")
        if not isinstance(email, str) or not email.strip():
            continue
        email = email.strip()
        keys = [str(name)]
        aliases = entry.get("aliases") or []
        if isinstance(aliases, list):
            keys.extend(str(a) for a in aliases)
        for key in keys:
            key_norm = key.strip().lower()
            if key_norm:
                index.setdefault(key_norm, []).append((str(name), email))
    return index


def resolve_recipient(
    value: str,
    me: Optional[str],
    index: Dict[str, List[Tuple[str, str]]],
) -> str:
    """解析单个收件人为邮箱地址。

    抛 :class:`ContactResolutionError`：``me`` 未配置 / 多命中。
    """
    raw = (value or "").strip()
    if not raw:
        raise ContactResolutionError("收件人为空")
    if raw.lower() == ME_KEYWORD:
        if me:
            return me
        raise ContactResolutionError(
            "收件人写的是「me」但通讯录未配置 me 地址。"
            "请在 contacts.json 顶层加 {\"me\": \"<你的邮箱>\"}，或改用具体人名/邮箱。"
        )
    if looks_like_email(raw):
        return raw
    hits = index.get(raw.lower())
    if not hits:
        # 不像邮箱又不在通讯录：拒发（防「张总」被当地址投出去）
        raise ContactResolutionError(
            f"收件人「{raw}」不在通讯录中，也不是邮箱地址。"
            "请用具体人名（通讯录已有）或完整邮箱地址；不确定时先问用户。"
        )
    emails = {email for _, email in hits}
    if len(emails) > 1:
        candidates = "、".join(sorted(f"{name} <{email}>" for name, email in hits))
        raise ContactResolutionError(
            f"收件人「{raw}」匹配到多个联系人：{candidates}。请先向用户确认要发给谁。"
        )
    return hits[0][1]


def resolve_recipients(
    values: Any,
    me: Optional[str] = None,
    contacts: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """解析收件人集合（字符串按逗号/分号切分，或列表）→ 去重保序的邮箱列表。

    ``contacts`` = 通讯录**联系人表**（``load_contacts()["contacts"]``，人名 → 条目）。
    ``me`` / ``contacts`` 未传时自动从文件加载（便于 CLI/MCP 单次调用）。
    """
    if values is None:
        return []
    if isinstance(values, str):
        items = [v for v in _SPLIT_RE.split(values) if v.strip()]
    else:
        items = [str(v) for v in values if str(v).strip()]
    if contacts is None:
        loaded = load_contacts()
        me = me if me is not None else loaded["me"]
        contacts = loaded["contacts"]
    index = _build_index(contacts)
    out: List[str] = []
    seen = set()
    for item in items:
        email = resolve_recipient(item, me, index)
        if email.lower() not in seen:
            seen.add(email.lower())
            out.append(email)
    return out


def list_contacts(path: Optional[Path] = None) -> Dict[str, Any]:
    """列通讯录（供 CLI ``doclens mail contacts``）：规范化后的 ``me`` + 联系人表。"""
    data = load_contacts(path)
    rows = []
    for name, entry in data["contacts"].items():
        if isinstance(entry, dict) and entry.get("email"):
            aliases = entry.get("aliases") or []
            rows.append({
                "name": str(name),
                "email": str(entry["email"]).strip(),
                "aliases": [str(a) for a in aliases] if isinstance(aliases, list) else [],
            })
    rows.sort(key=lambda r: r["name"].lower())
    return {"me": data["me"], "contacts": rows}
