"""签名：数据目录约定文件 ``signature.html`` / ``signature.txt``（零配置键）。

HTML 正文追加 ``signature.html`` 的内容，纯文本部分追加 ``signature.txt``；
文件不存在即无签名。两种文件互相独立——只有 html 没有 txt 时纯文本部分
不带签名（反之亦然），不自动转换。

签名文件内**不支持** ``cid:`` 引用（静态文件无路径映射）——要图走外链或
data URI。追加方式 = 在正文末尾拼接分隔（HTML 用 ``<hr>``+``<br>`` 的
``signature-sep`` 块；纯文本用 ``-- `` 行），调用方可用 ``signature=False`` 关闭。
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

SIGNATURE_HTML = "signature.html"
SIGNATURE_TEXT = "signature.txt"

HTML_SEPARATOR = '<div class="doclens-signature-sep" style="margin-top:24px">'
'<hr style="border:none;border-top:1px solid #ddd;margin:0 0 12px 0">'
"</div>"
TEXT_SEPARATOR = "-- "


def signature_paths() -> Tuple[Path, Path]:
    """(html 签名路径, 纯文本签名路径)——全局配置目录下。"""
    from doclens.config import get_global_cortex_dir

    base = get_global_cortex_dir()
    return base / SIGNATURE_HTML, base / SIGNATURE_TEXT


def read_signature(kind: str, html_path: Optional[Path] = None, text_path: Optional[Path] = None) -> Optional[str]:
    """读签名内容；文件不存在/为空返回 ``None``。

    ``kind``: ``"html"`` | ``"text"``。
    """
    if kind == "html":
        p = html_path or signature_paths()[0]
    elif kind == "text":
        p = text_path or signature_paths()[1]
    else:
        raise ValueError(f"unknown signature kind: {kind}")
    if not p.exists():
        return None
    try:
        content = p.read_text(encoding="utf-8").strip("\ufeff").strip()
    except OSError as e:
        logger.warning("[mailer] 签名读取失败（%s）：%s", p, e)
        return None
    return content or None


def append_html_signature(body_html: str, signature: Optional[str]) -> str:
    """HTML 正文追加签名（``signature`` 为 ``None`` 时原样返回）。"""
    if not signature:
        return body_html
    return f"{body_html.rstrip()}\n{HTML_SEPARATOR}\n{signature}\n"


def append_text_signature(body_text: str, signature: Optional[str]) -> str:
    """纯文本正文追加签名（``signature`` 为 ``None`` 时原样返回）。"""
    if not signature:
        return body_text
    return f"{body_text.rstrip()}\n\n{TEXT_SEPARATOR}\n{signature}\n"
