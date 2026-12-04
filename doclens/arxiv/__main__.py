"""``python -m doclens.arxiv`` → MCP stdio server 入口。

mcp_client 内置注册用 ``sys.executable -m doclens.arxiv`` spawn 本模块。
"""
from doclens.arxiv.server import main

if __name__ == "__main__":
    main()
