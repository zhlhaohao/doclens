"""发信核心：MIME 组装 + ``smtplib`` 投递。

单入口 :func:`send_mail`，被 MCP server 壳与 CLI 共享（单一真相源）。
组装结构（全部走 ``email.message.EmailMessage``，由标准库处理编码/边界）::

    multipart/mixed                      ← 有附件或内嵌图时才出现
    ├─ multipart/related                ← 有内嵌图时才出现
    │  └─ multipart/alternative
    │     ├─ text/plain                 ← 纯文本替代（Markdown 原文或 HTML 去标签）
    │     └─ text/html
    │  └─ image/* (Content-ID, inline)  ← 内嵌图片
    └─ application/octet-stream…        ← 附件（按扩展名猜 maintype/subtype）

无附件无内嵌图 → 直接 multipart/alternative；纯文本单部分不出现（总是带
HTML 替代部分，空 HTML 也带——保证客户端一致性）。

投递：按 ``smtp_security`` 选 SMTP_SSL / SMTP + starttls / 明文；``smtp_user``
非空则 login。同步阻塞，返回即最终结果；失败抛 :class:`MailError`。
"""
from __future__ import annotations

import logging
import mimetypes
import re
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from html import unescape
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from doclens.mailer.contacts import (
    ContactResolutionError,
    load_contacts,
    resolve_recipients,
)
from doclens.mailer.render import render_markdown, validate_cid
from doclens.mailer.signature import append_html_signature, append_text_signature, read_signature

logger = logging.getLogger(__name__)


class MailError(RuntimeError):
    """发信失败（配置缺失 / 文件不可读 / SMTP 拒绝）。"""


class MailConfigError(MailError):
    """SMTP 配置缺失或非法。"""


# 附件按扩展名猜 MIME；猜不出用 octet-stream。文本类走 text/*，
# 其余一律 application/octet-stream（安全：不让客户端按 text/html 渲染附件）。
def _guess_type(path: Path) -> tuple[str, str]:
    ctype, _ = mimetypes.guess_type(str(path))
    if not ctype:
        return "application", "octet-stream"
    maintype, _, subtype = ctype.partition("/")
    if maintype in ("text", "image", "audio", "video", "application") and subtype:
        return maintype, subtype
    return "application", "octet-stream"


def _read_file(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as e:
        raise MailError(f"文件读取失败：{path}（{e}）") from e


def _resolve_path(workdir: Path, raw: str) -> Path:
    """相对路径按知识库工作目录解析；绝对路径原样。"""
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (workdir / p)


HTML_SHELL = (
    '<!DOCTYPE html><html><body style="margin:0;padding:0">'
'<div style="max-width:720px;margin:0 auto;padding:16px;font-family:'
'-apple-system,BlinkMacSystemFont,\'Segoe UI\',Roboto,\'PingFang SC\','
'\'Microsoft YaHei\',sans-serif;font-size:14px;line-height:1.7;color:#222">'
"{body}</div></body></html>"
)


def build_message(
    *,
    from_addr: str,
    to: Sequence[str],
    subject: str,
    body: str,
    html: bool = False,
    from_name: Optional[str] = None,
    cc: Sequence[str] = (),
    reply_to: Optional[str] = None,
    attachments: Sequence[str] = (),
    inline_images: Optional[Dict[str, str]] = None,
    signature: bool = True,
    workdir: Optional[Path] = None,
    signature_html_path: Optional[Path] = None,
    signature_text_path: Optional[Path] = None,
) -> EmailMessage:
    """组装 ``EmailMessage``（纯函数，不触网；测试直接断言结构）。

    ``to/cc/bcc`` 必须已是**解析后的邮箱地址**（通讯录解析在 :func:`send_mail`）。
    ``inline_images``: ``{cid: 路径}``，cid 名经校验。
    """
    workdir = workdir or Path.cwd()
    sig_html = read_signature("html", html_path=signature_html_path) if signature else None
    sig_text = read_signature("text", text_path=signature_text_path) if signature else None

    # 正文：Markdown 模式下 HTML = 渲染结果、纯文本 = 原文；HTML 模式下
    # 纯文本 = 粗去标签（保底可读，不做完美转换）
    if html:
        body_html = body
        body_text = _html_to_text(body)
    else:
        body_html = render_markdown(body)
        body_text = body
    body_html = append_html_signature(body_html, sig_html)
    body_text = append_text_signature(body_text, sig_text)

    msg = EmailMessage()
    msg["From"] = formataddr((from_name, from_addr)) if from_name else from_addr
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=from_addr.rpartition("@")[2] or "local")
    msg["Date"] = formatdate()

    # BCC 只进信封（send_message 的 recipients 参数），不写头——写了就泄露
    msg.set_content(body_text)
    msg.add_alternative(HTML_SHELL.format(body=body_html), subtype="html")

    if inline_images:
        # alternative 不能直接转 related（标准库 _make_multipart 禁止，且
        # make_related 会把既有 payload 再包一层）——正确做法：新建 related 根，
        # 把已组装的 alternative 整体 attach 进去，头部从 alternative 搬到根上
        root = EmailMessage()
        for key, value in msg.items():
            if key.lower() not in ("content-type", "content-transfer-encoding", "mime-version"):
                root[key] = value
        root.make_related()
        root.attach(msg)
        msg = root
        for cid, path_raw in inline_images.items():
            validate_cid(cid)
            p = _resolve_path(workdir, path_raw)
            data = _read_file(p)
            maintype, subtype = _guess_type(p)
            if maintype != "image":
                raise MailError(f"内嵌图片不是图片类型：{p}（{maintype}/{subtype}）")
            msg.add_related(
                data,
                maintype=maintype,
                subtype=subtype,
                cid=f"<{cid}>",
                filename=p.name,
                disposition="inline",
            )

    for path_raw in attachments:
        p = _resolve_path(workdir, path_raw)
        data = _read_file(p)
        maintype, subtype = _guess_type(p)
        msg.add_attachment(
            data,
            maintype=maintype,
            subtype=subtype,
            filename=p.name,
        )

    return msg


def _html_to_text(html: str) -> str:
    """粗去标签（保底可读）。块级标签换行，``<br>`` 换行，其余标签剥除。"""
    s = re.sub(r"(?i)<br\s*/?>", "\n", html)
    s = re.sub(r"(?i)</(p|div|li|tr|h[1-6]|blockquote|section|article|table|ul|ol)>", "\n", s)
    s = re.sub(r"(?s)<(script|style).*?</\1>", "", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = unescape(s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def _smtp_client(host: str, port: int, security: str, timeout: float):
    security = (security or "ssl").lower()
    try:
        if security == "ssl":
            return smtplib.SMTP_SSL(host, port, timeout=timeout)
        client = smtplib.SMTP(host, port, timeout=timeout)
        try:
            if security == "starttls":
                client.starttls()
        except Exception:
            client.quit()
            raise
        return client
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"连接 SMTP 服务器失败 {host}:{port}（{security}）：{e}") from e


def send_mail(
    *,
    cfg: Any,
    to: Any,
    subject: str,
    body: str,
    html: bool = False,
    cc: Any = None,
    bcc: Any = None,
    reply_to: Optional[str] = None,
    attachments: Sequence[str] = (),
    inline_images: Optional[Dict[str, str]] = None,
    signature: bool = True,
) -> Dict[str, Any]:
    """发一封邮件（解析通讯录 → 组装 → 投递），返回投递摘要。

    ``cfg``: ``CortexConfig``（读 ``smtp_*`` 字段与 ``search_path``）。
    ``to/cc/bcc``: 字符串（逗号/分号切分）或列表；人名 / ``me`` / 邮箱。
    抛 :class:`ContactResolutionError`（收件人无法唯一解析）/ :class:`MailError`。
    """
    host = getattr(cfg, "smtp_host", None)
    if not host:
        raise MailConfigError(
            "未配置 SMTP_HOST。请在全局配置 .env（发行版 ~/.doclens/.env，"
            "开发版 ~/.cortex/.env）设置 SMTP_HOST / SMTP_PORT / SMTP_SECURITY / "
            "SMTP_USER / SMTP_PASSWORD"
        )
    security = (getattr(cfg, "smtp_security", "ssl") or "ssl").lower()
    if security not in ("ssl", "starttls", "none"):
        raise MailConfigError(f"SMTP_SECURITY 非法：{security!r}（ssl | starttls | none）")

    book = load_contacts()
    me = book["me"]
    contacts = book["contacts"]
    to_addrs = resolve_recipients(to, me, contacts)
    if not to_addrs:
        raise ContactResolutionError("收件人不能为空")
    cc_addrs = resolve_recipients(cc, me, contacts)
    bcc_addrs = resolve_recipients(bcc, me, contacts)

    from_addr = getattr(cfg, "smtp_from", None) or getattr(cfg, "smtp_user", None)
    if not from_addr:
        raise MailConfigError("未配置发件人地址（SMTP_FROM 或 SMTP_USER）")

    msg = build_message(
        from_addr=from_addr,
        from_name=getattr(cfg, "smtp_from_name", None),
        to=to_addrs,
        subject=subject,
        body=body,
        html=html,
        cc=cc_addrs,
        reply_to=reply_to,
        attachments=attachments,
        inline_images=inline_images,
        signature=signature,
        workdir=Path(getattr(cfg, "search_path", "") or Path.cwd()),
    )

    port = int(getattr(cfg, "smtp_port", 465) or 465)
    timeout = float(getattr(cfg, "smtp_timeout", 30.0) or 30.0)
    user = getattr(cfg, "smtp_user", None)
    password = getattr(cfg, "smtp_password", None)

    client = _smtp_client(host, port, security, timeout)
    try:
        try:
            client.ehlo()
            if user:
                client.login(user, password or "")
            # 信封收件人 = To + Cc + Bcc（BCC 不进头，只进信封）
            refused = client.send_message(msg, to_addrs=to_addrs + cc_addrs + bcc_addrs)
        finally:
            try:
                client.quit()
            except Exception:  # noqa: BLE001  quit 失败不影响已完成的投递
                pass
    except smtplib.SMTPAuthenticationError as e:
        raise MailError(f"SMTP 认证失败（检查 SMTP_USER / SMTP_PASSWORD，多数服务商用授权码）：{e}") from e
    except smtplib.SMTPException as e:
        raise MailError(f"SMTP 投递失败：{e}") from e
    except OSError as e:
        raise MailError(f"SMTP 网络错误：{e}") from e

    if refused:
        raise MailError(f"部分收件人被服务器拒绝：{refused}")

    result: Dict[str, Any] = {
        "ok": True,
        "from": from_addr,
        "to": to_addrs,
        "cc": cc_addrs,
        "bcc": bcc_addrs,
        "subject": subject,
        "attachments": [Path(a).name for a in attachments],
        "inline_images": sorted(inline_images) if inline_images else [],
        "signature": bool(signature and (read_signature("html") or read_signature("text"))),
    }
    logger.info("[mailer] 已发送：%s → %s", subject, to_addrs)
    return result


__all__ = [
    "MailError",
    "MailConfigError",
    "ContactResolutionError",
    "build_message",
    "send_mail",
]
