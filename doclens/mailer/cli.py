"""发信 CLI 子命令（``doclens mail send`` / ``doclens mail contacts``）。

skill/脚本直调入口（与 MCP server 共享同一核心客户端）：周报等技能生成
Markdown 后可直接 ``doclens mail send --body-file 周报.md --to 老板``。
handler 不依赖索引组件（cortex_cli.main 特判跳过 _init_components，仿 jimeng）。

双形态调用：发行版 ``doclens mail ...``，开发版
``.venv/Scripts/python.exe -m doclens mail ...``——同一模块，
is_installed_mode() 自动分对配置目录。
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, List, Optional


def register_parser(sub: argparse._SubParsersAction) -> None:
    """注册 ``doclens mail`` 子命令（二级 subparsers，仿 jimeng）。"""
    mail_parser = sub.add_parser(
        "mail",
        help="SMTP 发信（正文 Markdown；收件人可写通讯录人名 / me / 邮箱）",
    )
    mail_sub = mail_parser.add_subparsers(dest="mail_action", required=True)

    send = mail_sub.add_parser("send", help="发送一封邮件")
    send.add_argument("--to", required=True, help="收件人：人名 / me / 邮箱，多个用逗号分隔")
    send.add_argument("--subject", required=True, help="标题")
    body_group = send.add_mutually_exclusive_group(required=True)
    body_group.add_argument("--body", help="正文（Markdown）")
    body_group.add_argument("--body-file", help="正文文件路径（Markdown 或 HTML，见 --html）")
    send.add_argument("--html", action="store_true", help="正文按 HTML 源码发送（默认 Markdown）")
    send.add_argument("--cc", default=None, help="抄送，规则同 --to")
    send.add_argument("--bcc", default=None, help="密送，规则同 --to")
    send.add_argument("--reply-to", default=None, help="回复地址")
    send.add_argument(
        "--attach", action="append", default=None, metavar="PATH",
        help="附件路径（可多次传；知识库相对路径或绝对路径）",
    )
    send.add_argument(
        "--inline", action="append", default=None, metavar="CID=PATH",
        help="正文内嵌图片 cid=路径（可多次传）；正文用 ![x](cid:cid) 引用",
    )
    send.add_argument("--no-signature", action="store_true", help="不追加签名")
    send.set_defaults(func=_cli_mail_send)

    contacts = mail_sub.add_parser("contacts", help="列出通讯录（人名 → 邮箱）")
    contacts.set_defaults(func=_cli_mail_contacts)

    mail_parser.set_defaults(func=None)


def _parse_inline(items: Optional[List[str]]) -> Optional[dict]:
    if not items:
        return None
    out = {}
    for item in items:
        cid, sep, path = item.partition("=")
        if not sep or not cid.strip() or not path.strip():
            raise SystemExit(f"错误: --inline 须为 CID=PATH 形式，收到 {item!r}")
        out[cid.strip()] = path.strip()
    return out


def _cli_mail_send(args: Any, config: Any, idx: Any) -> None:
    """``doclens mail send`` handler。"""
    from pathlib import Path

    from doclens.config import CortexConfig
    from doclens.mailer.client import MailError, send_mail
    from doclens.mailer.contacts import ContactResolutionError

    cfg = CortexConfig.load()
    if not getattr(cfg, "smtp_host", None):
        print(
            "错误: 未配置 SMTP_HOST。请在全局配置 .env"
            "（发行版 ~/.doclens/.env，开发版 ~/.cortex/.env）中设置 SMTP_* 键。",
        )
        raise SystemExit(1)

    if args.body_file:
        p = Path(args.body_file)
        try:
            body = p.read_text(encoding="utf-8")
        except OSError as e:
            print(f"错误: 读取正文文件失败 {p}：{e}")
            raise SystemExit(1) from e
    else:
        body = args.body or ""

    try:
        result = send_mail(
            cfg=cfg,
            to=args.to,
            subject=args.subject,
            body=body,
            html=args.html,
            cc=args.cc,
            bcc=args.bcc,
            reply_to=args.reply_to,
            attachments=args.attach or (),
            inline_images=_parse_inline(args.inline),
            signature=not args.no_signature,
        )
    except (ContactResolutionError, MailError, ValueError) as e:
        print(f"发送失败: {e}")
        raise SystemExit(1) from e

    print(f"已发送：{result['subject']}")
    print(f"  发件人: {result['from']}")
    print(f"  收件人: {', '.join(result['to'])}")
    if result["cc"]:
        print(f"  抄送:   {', '.join(result['cc'])}")
    if result["bcc"]:
        print(f"  密送:   {', '.join(result['bcc'])}")
    if result["attachments"]:
        print(f"  附件:   {', '.join(result['attachments'])}")
    if result["inline_images"]:
        print(f"  内嵌图: {', '.join(result['inline_images'])}")
    print(f"  签名:   {'是' if result['signature'] else '否'}")


def _cli_mail_contacts(args: Any, config: Any, idx: Any) -> None:
    """``doclens mail contacts`` handler：列通讯录。"""
    from doclens.mailer.contacts import contacts_path, list_contacts

    data = list_contacts()
    p = contacts_path()
    if not data["me"] and not data["contacts"]:
        print(f"通讯录为空（{p}）。示例：")
        print(json.dumps({
            "me": "me@example.com",
            "contacts": {"张伟": {"email": "zhangwei@example.com", "aliases": ["张总"]}},
        }, ensure_ascii=False, indent=2))
        return
    print(f"通讯录（{p}）：")
    print(f"  me: {data['me'] or '<未配置>'}")
    for row in data["contacts"]:
        aliases = f"（别名：{'、'.join(row['aliases'])}）" if row["aliases"] else ""
        print(f"  {row['name']} <{row['email']}>{aliases}")
