"""``python -m doclens.mailer`` → MCP stdio server 入口。

mcp_client 内置注册用 ``sys.executable -m doclens.mailer`` spawn 本模块。
"""
from doclens.mailer.server import main

if __name__ == "__main__":
    main()
