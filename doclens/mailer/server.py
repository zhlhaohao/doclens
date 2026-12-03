"""发信 MCP stdio server 壳（GUI 内置注册，ADR-0066）。

启动形态：``python -m doclens.mailer``（mcp_client 内置注册经
``sys.executable -m doclens.mailer`` spawn；不经设置页 mcp_servers.json）。

单工具 ``send``（注册名 ``mcp__mailer__send``），同步阻塞语义：SMTP 服务器
接受/拒绝才返回（MCP 条目 timeout 兜底）。**无发送前确认**——直接投递，
安全网 = 通讯录多命中拒发 + 工具描述要求「收件人不明确先问用户」。

子进程 cwd = 宿主 spawn 时传的 cwd（GUI 的知识库工作目录），附件/内嵌图
相对路径按此解析。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from mcp.server.mcpserver import MCPServer

from doclens.mailer.client import MailError, send_mail
from doclens.mailer.contacts import ContactResolutionError

SERVER_NAME = "mailer"

_TOOL_DESCRIPTION = """经 SMTP 发送邮件（用户说「发邮件 / 发给 X / mail to」时用本工具，调用即发、无二次确认）。

收件人解析：人名（须在通讯录 contacts.json 中，支持别名）/ "me"（用户本人）/ 完整邮箱地址
三选一；**人名匹配到多个联系人时拒发**并返回候选，请向用户确认后重发。
收件人**不明确时先问用户**（ask_user_question）再调用——邮件发出不可撤回。

参数：
- to（必填）：收件人，字符串（逗号/分号分隔）或列表
- subject（必填）：标题
- body（必填）：正文；默认按 **Markdown** 书写（表格/列表/代码块/链接均支持），
  html=true 时 body 视为 HTML 源码
- html：true = body 是 HTML（默认 false = Markdown）
- cc / bcc：抄送 / 密送，规则同 to（bcc 不进邮件头）
- attachments：附件文件路径列表（知识库相对路径或绝对路径）
- inline_images：正文内嵌图片 {"cid名": "图片路径"}，cid 名限字母数字下划线连字符；
  Markdown 里用 ![说明](cid:cid名) 引用，收件人端无需联网即可显示
- signature：false 关闭签名（默认 true，读数据目录 signature.html/.txt）
- reply_to：回复地址（可选）

返回：投递摘要 JSON（to/cc/bcc/附件/是否带签名）；失败以 "Error: ..." 返回，
配置缺失时提示在全局 .env 设置 SMTP_* 键。"""


def _load_config() -> Any:
    """加载 doclens 配置（读全局 .env + 工作目录 .env；cwd = 宿主 spawn 传入）。"""
    from doclens.config import CortexConfig

    return CortexConfig.load()


def _as_list(value: Any) -> Optional[List[str]]:
    """字符串按逗号/分号切分；列表原样；None/空 → None。"""
    if value is None:
        return None
    if isinstance(value, str):
        items = [v.strip() for v in value.replace(";", ",").split(",") if v.strip()]
        return items or None
    return [str(v) for v in value] or None


def create_mailer_server() -> MCPServer:
    """构建 mailer MCP server（工具注册）。"""
    mcp = MCPServer(SERVER_NAME)

    @mcp.tool(name="send", description=_TOOL_DESCRIPTION)
    def send(
        to: Union[str, List[str]],
        subject: str,
        body: str,
        html: bool = False,
        cc: Optional[Union[str, List[str]]] = None,
        bcc: Optional[Union[str, List[str]]] = None,
        attachments: Optional[List[str]] = None,
        inline_images: Optional[Dict[str, str]] = None,
        signature: bool = True,
        reply_to: Optional[str] = None,
    ) -> str:
        config = _load_config()
        if not getattr(config, "smtp_host", None):
            return (
                "Error: 未配置 SMTP。请在全局配置 .env（发行版 ~/.doclens/.env，"
                "开发版 ~/.cortex/.env）设置 SMTP_HOST / SMTP_PORT / SMTP_SECURITY / "
                "SMTP_USER / SMTP_PASSWORD 后重启应用。"
            )
        try:
            result = send_mail(
                cfg=config,
                to=_as_list(to),
                subject=subject,
                body=body,
                html=html,
                cc=_as_list(cc),
                bcc=_as_list(bcc),
                reply_to=reply_to,
                attachments=attachments or (),
                inline_images=inline_images,
                signature=signature,
            )
        except ContactResolutionError as e:
            return f"Error: {e}"
        except MailError as e:
            return f"Error: {e}"
        except ValueError as e:  # cid 名非法等
            return f"Error: {e}"
        return json.dumps(result, ensure_ascii=False)

    return mcp


def main() -> None:
    """stdio 入口：python -m doclens.mailer"""
    server = create_mailer_server()
    server.run()


if __name__ == "__main__":
    main()
