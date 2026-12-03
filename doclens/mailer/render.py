"""Markdown → HTML 渲染（markdown-it-py，``gfm-like`` 预设）。

邮件正文默认 Markdown（模型写 Markdown 比写 HTML 稳，ADR-0066）。
两点邮件特化：

1. **放行 ``cid:`` 链接**——markdown-it 默认 ``validateLink`` 拒绝非 http/https/
   mailto 等协议；内嵌图片靠 ``![x](cid:logo)`` 引用，须透传。
2. **图片相对路径不解析**——邮件里的图片要么是 ``cid:`` 要么是完整 http(s)
   外链，相对路径在收件人侧无意义，原样输出（由调用方决定是否告警）。

渲染结果**不带** ``<html>/<body>`` 包裹——由 client 拼进邮件 HTML 骨架。
"""
from __future__ import annotations

import re
from typing import Optional

from markdown_it import MarkdownIt

# cid 名合法字符（与 RFC 2392 msg-id 的宽松子集；防 `cid:"><script>` 之类注入）
CID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# markdown-it 默认允许的协议 + cid
_ALLOWED_PROTOCOLS = ("http:", "https:", "mailto:", "data:", "cid:")


def validate_cid(cid: str) -> str:
    """校验 cid 名（抛 ``ValueError``），返回原值。"""
    if not cid or not CID_RE.match(cid):
        raise ValueError(
            f"内嵌图片 cid 名非法：{cid!r}（仅允许字母、数字、下划线、连字符）"
        )
    return cid


def _validate_link(url: str) -> bool:
    """markdown-it ``validateLink`` 替身：默认协议 + ``cid:``（cid 名须合法）。"""
    low = url.strip().lower()
    for proto in _ALLOWED_PROTOCOLS:
        if low.startswith(proto):
            if proto == "cid:":
                return bool(CID_RE.match(url[4:].strip()))
            return True
    # 相对路径（无协议）放行——图片相对路径由调用方处理，链接文本不丢
    return ":" not in url.split("/", 1)[0] and not url.startswith("//")


_renderer: Optional[MarkdownIt] = None


def get_renderer() -> MarkdownIt:
    """进程级单例渲染器（线程安全：render 无共享可变状态）。"""
    global _renderer
    if _renderer is None:
        md = MarkdownIt("gfm-like", {"html": False, "linkify": False, "typographer": False})
        md.validateLink = _validate_link  # type: ignore[method-assign]
        _renderer = md
    return _renderer


def render_markdown(text: str) -> str:
    """Markdown → HTML 片段（不带 html/body 包裹；内嵌原始 HTML 不解析）。"""
    return get_renderer().render(text)


def strip_cid_refs(html: str) -> str:
    """把 HTML 里 ``src="cid:xxx"`` 替换为 ``src=""``（纯文本替代视图不用）。"""
    return re.sub(r'src="cid:[^"]*"', 'src=""', html)
