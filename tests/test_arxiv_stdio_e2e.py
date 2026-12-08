"""arxiv stdio server 真实子进程 e2e（不触网：只验握手/工具表/参数校验路径）。

复用 test_jimeng_stdio_e2e 的形态：真实 spawn `python -m doclens.arxiv`
子进程 → 握手 → list_tools → 跨线程调用。真实搜索/下载链路需要外网，
不在自动化测试范围——由 test_arxiv.py 的 mock 层覆盖逻辑。
"""
import sys
import time
from pathlib import Path

import pytest

from doclens.config import CortexConfig
from doclens.web_v2 import mcp_servers_store


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_servers_store, "get_global_cortex_dir", lambda: Path(tmp_path))
    monkeypatch.setattr(CortexConfig, "load", classmethod(lambda cls: cls(search_path=str(tmp_path))))
    yield


class _FakeRuntime:
    def __init__(self):
        self.tools = []
        self.tool_handlers = {}


def test_stdio_server_handshake_and_tools(monkeypatch, tmp_path):
    """真实子进程：握手 + 四工具注册名 + 本地参数校验返回可读错误。"""
    from doclens import mcp_client
    from doclens.mcp_client import McpClientManager

    repo_root = str(Path(__file__).resolve().parent.parent)
    monkeypatch.setattr(mcp_client, "RECONCILE_INTERVAL", 0.2)
    monkeypatch.chdir(tmp_path)
    # 内置注册现无条件含 arxiv——与下面手动条目同名会撞工具名，patch 掉只测手动条目
    monkeypatch.setattr(mcp_client, "builtin_server_configs", lambda: [])

    created = mcp_servers_store.create_server({
        "name": "arxiv",
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-m", "doclens.arxiv"],
        "env": {"PYTHONPATH": repo_root},
        "timeout": 15,
    })
    sid = created["id"]

    rt = _FakeRuntime()
    mgr = McpClientManager()
    try:
        assert mgr.start(runtime=rt)
        snap = None
        deadline = time.time() + 40.0
        while time.time() < deadline:
            for s in mgr.status_snapshot():
                if s["server_id"] == sid and s["status"] == "ok":
                    snap = s
                    break
            if snap:
                break
            time.sleep(0.3)
        assert snap is not None, mgr.status_snapshot()
        assert snap["tool_count"] == 5

        names = sorted(t["name"] for t in rt.tools)
        assert names == [
            "mcp__arxiv__download", "mcp__arxiv__download_many",
            "mcp__arxiv__download_pdf", "mcp__arxiv__search",
            "mcp__arxiv__verify",
        ]
        search_def = next(t for t in rt.tools if t["name"] == "mcp__arxiv__search")
        assert search_def["input_schema"].get("required") == ["query"]
        verify_def = next(t for t in rt.tools if t["name"] == "mcp__arxiv__verify")
        assert verify_def["input_schema"].get("required") == ["title"]
        dl_def = next(t for t in rt.tools if t["name"] == "mcp__arxiv__download")
        assert dl_def["input_schema"].get("required") == ["arxiv_id"]
        pdf_def = next(t for t in rt.tools if t["name"] == "mcp__arxiv__download_pdf")
        assert pdf_def["input_schema"].get("required") == ["arxiv_id"]
        many_def = next(t for t in rt.tools if t["name"] == "mcp__arxiv__download_many")
        assert "format" in many_def["input_schema"]["properties"]
        assert "星数" in search_def["description"]  # 告知 agent 无星数排序

        # 本地参数校验（不触网）：空 query / 坏 ID / 坏 format → 可读 Error
        result = rt.tool_handlers["mcp__arxiv__search"](query="   ")
        assert result.startswith("Error:")
        result = rt.tool_handlers["mcp__arxiv__download"](arxiv_id="../bad")
        assert result.startswith("Error:") and "不合法" in result
        result = rt.tool_handlers["mcp__arxiv__download_pdf"](arxiv_id="../bad")
        assert result.startswith("Error:") and "不合法" in result
        result = rt.tool_handlers["mcp__arxiv__download_many"](arxiv_ids=["2606.13643"], format="epub")
        assert result.startswith("Error:") and "format" in result
        result = rt.tool_handlers["mcp__arxiv__download"](arxiv_id="../bad", format="all")
        assert result.startswith("Error:") and "不合法" in result
        dl_schema = dl_def["input_schema"]["properties"]
        assert "format" in dl_schema
    finally:
        mgr.stop()
