"""故意「首次启动即失败」的 stdio MCP server（e2e 回归用）。

第一次被拉起时只写一个标记文件就退出（退出码 1）——宿主侧表现为连接 failed；
标记已存在后再启动就正常提供 echo 工具。用于验证「failed → 退避到期自动重连
→ 恢复可用」全链路（2026-12-14 anysearch 断流事故的回归）。
"""
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

marker = Path(sys.argv[1])

if not marker.exists():
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("1", encoding="utf-8")
    print("flaky: 首次启动故意失败", file=sys.stderr)
    sys.exit(1)

mcp = MCPServer("echo-fixture")


@mcp.tool()
def echo(text: str) -> str:
    """原样返回输入文本。"""
    return text


if __name__ == "__main__":
    mcp.run("stdio")
