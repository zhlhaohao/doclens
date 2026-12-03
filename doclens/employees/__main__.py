"""``python -m doclens.employees`` → MCP stdio server 入口。

外部 MCP 客户端用此命令 spawn 本模块即可获得数字员工工具；
派活经环回 HTTP 转发到运行中的 GUI 进程执行。
"""
from doclens.employees.server import main

if __name__ == "__main__":
    main()
