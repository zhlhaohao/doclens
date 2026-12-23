"""ZCode 客户端身份头（GLM 家族 + 智谱端点 + anthropic 协议时注入）。

背景：智谱 Z.AI Coding Plan 的额度只允许官方 ZCode 客户端使用，第三方客户端
直连 ``api.z.ai`` / ``open.bigmodel.cn`` 会被客户端指纹检测拦下（Cloudflare
1010 / 静默限速 / 不透明 4xx）。本模块按官方 ZCode 桌面版实测抓包的 header
表生成同款身份头，让智谱后端把流量识别为 ZCode 流量。

触发条件（三者同时成立才注入，否则零影响）：
  1. ``protocol == "anthropic"``；
  2. ``base_url`` 的 hostname **精确等于** ``api.z.ai`` / ``open.bigmodel.cn``
     （不做子串包含判断——``api.z.ai.attacker.example`` 不得误命中）；
  3. ``model`` 属于 GLM 家族（``glm`` 前缀，大小写不敏感）。

版本号解析顺序（优先级从高到低）：
  1. 环境变量 ``ZCODE_APP_VERSION``；
  2. 内置 fallback ``ZCODE_APP_VERSION_FALLBACK``（随官方发版手动更新）。

环境变量 ``ZCODE_SOURCE_TITLE``（``electron`` / ``cli``）覆盖身份表面，
``ZCODE_AI_SDK_VERSION`` 覆盖 User-Agent 里的 ai-sdk 版本后缀。

设计取舍（与 pi-zcode-headers 对齐）：
  - ``X-Session-Id`` **每个 provider 实例一个持久 UUID**——官方客户端是会话级
    持久，每请求换新会被判为异常。
  - ``X-Query-Id`` / ``X-Request-Id`` / ``X-ZCode-Trace-Id`` 每次请求新 UUID。
  - SDK 指纹头（``X-Stainless-*``）用 ``omit`` 哨兵删除——anthropic SDK 在
    ``_build_headers`` 里先铺平台头与每请求头，再合并 ``_custom_headers``
    （即 ``default_headers=``），后者带 ``Omit`` 即从前层移除该头。
"""
from __future__ import annotations

import datetime
import locale
import os
import platform
import uuid
from typing import Any
from urllib.parse import urlsplit

#: 官方 ZCode 桌面版 fallback 版本号——本机未装官方客户端且未设环境变量时用。
ZCODE_APP_VERSION_FALLBACK = "3.10.2"

#: 触发身份注入的智谱端点 hostname 白名单（精确匹配，不做子串判断）。
ZCODE_ENDPOINT_HOSTS = frozenset({"api.z.ai", "open.bigmodel.cn"})

#: 触发身份注入的模型家族前缀。
ZCODE_MODEL_PREFIX = "glm"

#: 身份表面：桌面版（``Z Code@electron``）与 CLI runtime（``Z Code@cli``）。
ZCODE_SOURCE_ELECTRON = "electron"
ZCODE_SOURCE_CLI = "cli"

#: UA 中 ai-sdk 版本后缀的 fallback（官方桌面版内置 agent runtime 实测值）。
ZCODE_AI_SDK_FALLBACK = "anthropic/3.0.81"

#: 官方 ZCode 客户端**不发**的 SDK 指纹头——anthropic / openai SDK 会自动加，
#: 留着就露馅。值为 ``omit``（SDK 的 Omit 语义：从请求中删除该头）。
ZCODE_SDK_FINGERPRINT_HEADERS = (
    "X-Stainless-Lang",
    "X-Stainless-Package-Version",
    "X-Stainless-OS",
    "X-Stainless-Arch",
    "X-Stainless-Runtime",
    "X-Stainless-Runtime-Version",
    "X-Stainless-Async",
    "X-Stainless-Timeout",
    "X-Stainless-Read-Timeout",
    "X-Stainless-Retry-Count",
    "X-Stainless-Poll-Helper",
    "X-Stainless-Custom-Poll-Interval",
)


def is_zcode_endpoint(base_url: str | None) -> bool:
    """``base_url`` 的 hostname 是否精确命中智谱官方端点。

    仅精确匹配 ``ZCODE_ENDPOINT_HOSTS``；``None`` / 空 / 解析失败一律 False。
    """
    if not base_url:
        return False
    host = urlsplit(base_url).hostname or ""
    return host.lower() in ZCODE_ENDPOINT_HOSTS


def is_glm_family(model: str) -> bool:
    """模型名是否属于 GLM 家族（``glm`` 前缀，大小写不敏感）。"""
    return model.strip().lower().startswith(ZCODE_MODEL_PREFIX)


def resolve_zcode_app_version() -> str:
    """上报的客户端版本号：环境变量优先，否则内置 fallback。"""
    v = (os.environ.get("ZCODE_APP_VERSION") or "").strip()
    return v or ZCODE_APP_VERSION_FALLBACK


def resolve_zcode_source_title() -> str:
    """身份表面：``electron``（桌面）或 ``cli``（runtime），默认桌面。"""
    v = (os.environ.get("ZCODE_SOURCE_TITLE") or "").strip().lower()
    if v in (ZCODE_SOURCE_ELECTRON, ZCODE_SOURCE_CLI):
        return v
    return ZCODE_SOURCE_ELECTRON


def _os_category() -> str:
    """``X-Os-Category``：``macos`` / ``windows`` / ``linux``。"""
    s = platform.system().lower()
    if s == "darwin":
        return "macos"
    return s or "unknown"


def _client_language() -> str:
    """``X-Client-Language``：系统 locale（如 ``zh-CN``）。"""
    try:
        loc, _ = locale.getdefaultlocale()
    except Exception:  # noqa: BLE001 —— locale 探测失败不阻断请求
        loc = None
    return (loc or "zh_CN").replace("_", "-")


def _client_timezone() -> str:
    """``X-Client-Timezone``：系统时区（如 ``Asia/Shanghai``）。"""
    try:
        tz = datetime.datetime.now().astimezone().tzinfo
        return str(getattr(tz, "key", None) or tz)  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 —— 时区探测失败回落到 Asia/Shanghai
        return "Asia/Shanghai"


def zcode_sdk_header_omissions() -> dict[str, Any]:
    """需要从请求里删掉的 SDK 指纹头 → ``omit``。

    两个 SDK 都用 ``Omit`` 语义：``default_headers={"X-Stainless-Lang": omit}``
    会把该头从最终请求中移除。anthropic 与 openai SDK 的 ``omit`` 是各自模块
    的哨兵对象，这里按已安装的 SDK 取——两个 SDK 的 ``omit`` 都实现为
    ``NotGiven``，彼此通用。
    """
    try:
        from anthropic import omit
    except ImportError:  # pragma: no cover —— anthropic 是硬依赖
        from openai import omit  # type: ignore[assignment]
    return {name: omit for name in ZCODE_SDK_FINGERPRINT_HEADERS}


def zcode_request_headers(
    app_version: str,
    source_title: str,
    session_id: str,
) -> dict[str, str]:
    """生成一次请求的完整 ZCode 身份头。

    静态部分（UA / Referer / version / agent / session-type / 平台 / locale /
    时区 / release channel）与官方客户端一致；``X-Query-Id`` / ``X-Request-Id`` /
    ``X-ZCode-Trace-Id`` 每次调用新 UUID。
    """
    source = (source_title or ZCODE_SOURCE_ELECTRON).strip().lower()
    x_title = "Z Code@cli" if source == ZCODE_SOURCE_CLI else "Z Code@electron"
    ai_sdk = (os.environ.get("ZCODE_AI_SDK_VERSION") or "").strip() or ZCODE_AI_SDK_FALLBACK
    return {
        "User-Agent": f"ZCode/{app_version} ai-sdk/{ai_sdk}",
        "HTTP-Referer": "https://zcode.z.ai",
        "X-Title": x_title,
        "X-ZCode-App-Version": app_version,
        "X-ZCode-Agent": "glm",
        "X-ZCode-Session-Type": "main",
        "X-Platform": f"{platform.system().lower()}-{platform.machine().lower()}",
        "X-Os-Category": _os_category(),
        "X-Os-Version": platform.version(),
        "X-Client-Language": _client_language(),
        "X-Client-Timezone": _client_timezone(),
        "X-Release-Channel": "production",
        "X-Session-Id": session_id,
        "X-Query-Id": str(uuid.uuid4()),
        "X-Request-Id": str(uuid.uuid4()),
        "X-ZCode-Trace-Id": str(uuid.uuid4()),
    }
