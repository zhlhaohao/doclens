"""MCP client 管理器全链路 e2e（ADR-0014）：stdio echo fixture。

真实拉起子进程 server（tests/fixtures/mcp_echo_server_fixture.py），验证：
连接 → list_tools → 工具注入 runtime → 跨线程调用 → 停用下架 → 删除收割。
Windows 上 stdio 子进程握手较慢，用例超时放宽。
"""
import sys
import time
from pathlib import Path

import pytest

from doclens.web_v2 import mcp_servers_store

FIXTURE = Path(__file__).parent / "fixtures" / "mcp_echo_server_fixture.py"
FLAKY = Path(__file__).parent / "fixtures" / "mcp_flaky_server_fixture.py"


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_servers_store, "get_global_cortex_dir", lambda: Path(tmp_path))
    yield


class _FakeRuntime:
    """最小 runtime 替身：只承载 tools / tool_handlers（chat 现读的字段）。"""

    def __init__(self):
        self.tools = [{"name": "bash", "description": "x", "input_schema": {}}]
        self.tool_handlers = {"bash": lambda **kw: "ok"}


def _wait_status(mgr, server_id, want, timeout=30.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        for s in mgr.status_snapshot():
            if s["server_id"] == server_id and s["status"] == want:
                return s
        time.sleep(0.3)
    return None


@pytest.fixture
def manager(monkeypatch):
    from doclens import mcp_client
    from doclens.mcp_client import McpClientManager

    # 生产轮询间隔 10s，e2e 每次配置变更都要等对账——收窄回 0.2s 保测试速度
    # （_loop_main 每轮现读模块常量，monkeypatch 即生效）
    monkeypatch.setattr(mcp_client, "RECONCILE_INTERVAL", 0.2)

    mgr = McpClientManager()
    mgr.start(runtime=_FakeRuntime())
    yield mgr
    mgr.stop()



def test_stdio_full_lifecycle(manager):
    created = mcp_servers_store.create_server({
        "name": "echo",
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-X", "utf8", str(FIXTURE)],
        "env": {},
        "timeout": 15,
    })
    sid = created["id"]

    # 连接成功 + 工具注入
    snap = _wait_status(manager, sid, "ok")
    assert snap is not None, manager.status_snapshot()
    assert snap["tool_count"] == 1

    rt = manager._runtime
    names = [t["name"] for t in rt.tools]
    assert "bash" in names  # 原有工具不受影响
    assert "mcp__echo__echo" in names
    tool_def = next(t for t in rt.tools if t["name"] == "mcp__echo__echo")
    assert "来自 MCP server: echo" in tool_def["description"]
    assert "text" in tool_def["input_schema"].get("properties", {})

    # server_tools 清单带注册名
    info = manager.server_tools(sid)
    assert info and info[0]["registered_name"] == "mcp__echo__echo"

    # 跨线程调用（模拟 uvicorn 请求 loop 上的同步 handler）
    result = rt.tool_handlers["mcp__echo__echo"](text="你好 MCP")
    assert result == "你好 MCP"

    # 停用 → 工具下架
    mcp_servers_store.set_enabled(sid, False)
    deadline = time.time() + 15
    while time.time() < deadline and "mcp__echo__echo" in [t["name"] for t in rt.tools]:
        time.sleep(0.3)
    assert "mcp__echo__echo" not in [t["name"] for t in rt.tools]

    # 删除 → 状态消失
    mcp_servers_store.delete_server(sid)
    deadline = time.time() + 15
    while time.time() < deadline and any(
        s["server_id"] == sid for s in manager.status_snapshot()
    ):
        time.sleep(0.3)
    assert not any(s["server_id"] == sid for s in manager.status_snapshot())



def test_reenable_after_disable_reconnects(manager):
    """停用 → 再启用必须重建连接（回归：disabled 壳曾被对账逻辑跳过，永远卡 disabled）。"""
    created = mcp_servers_store.create_server({
        "name": "echo",
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-X", "utf8", str(FIXTURE)],
        "env": {},
        "timeout": 15,
    })
    sid = created["id"]
    assert _wait_status(manager, sid, "ok") is not None, manager.status_snapshot()

    # 停用 → 状态转 disabled（配置直读，先于收割）+ 工具下架（等 reconcile 异步收割）
    mcp_servers_store.set_enabled(sid, False)
    assert _wait_status(manager, sid, "disabled") is not None, manager.status_snapshot()
    deadline = time.time() + 15
    while time.time() < deadline and "mcp__echo__echo" in [t["name"] for t in manager._runtime.tools]:
        time.sleep(0.3)
    assert "mcp__echo__echo" not in [t["name"] for t in manager._runtime.tools]

    # 再启用 → 重连回 ok + 工具重新上架
    mcp_servers_store.set_enabled(sid, True)
    snap = _wait_status(manager, sid, "ok")
    assert snap is not None, manager.status_snapshot()
    assert snap["tool_count"] == 1
    assert "mcp__echo__echo" in [t["name"] for t in manager._runtime.tools]


def test_failed_server_does_not_block(manager):
    """坏命令的 server 降级 failed，不阻塞其他工具。"""
    bad = mcp_servers_store.create_server({
        "name": "bad", "transport": "stdio",
        "command": "definitely_not_exist_cmd_xyz",
    })
    snap = _wait_status(manager, bad["id"], "failed", timeout=30)
    assert snap is not None
    assert snap["error"]
    assert "bash" in [t["name"] for t in manager._runtime.tools]


def test_failed_server_auto_reconnects_after_backoff(manager, monkeypatch, tmp_path):
    """failed 不再是终态：首次启动失败 → 退避到期自动重连 → 工具恢复可用。

    回归 2026-12-14 anysearch 断流事故：旧行为下 failed 永不自动重连，
    server 在进程生命周期内永久下线，需人工手动重连。
    """
    from doclens import mcp_client

    # 退避基数收窄到 0.5s（生产 30s），配合 fixture 的 RECONCILE_INTERVAL=0.2s
    monkeypatch.setattr(mcp_client, "RETRY_BACKOFF_BASE", 0.5)
    marker = tmp_path / "flaky_marker"
    created = mcp_servers_store.create_server({
        "name": "flaky",
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-X", "utf8", str(FLAKY), str(marker)],
        "env": {},
        "timeout": 15,
    })
    sid = created["id"]

    # 首次启动故意失败 → failed
    assert _wait_status(manager, sid, "failed", timeout=30) is not None, \
        manager.status_snapshot()

    # 无人工干预：自动重连回 ok（marker 已写，第二次启动正常提供工具）
    snap = _wait_status(manager, sid, "ok", timeout=30)
    assert snap is not None, manager.status_snapshot()
    assert snap["tool_count"] == 1
    assert "mcp__flaky__echo" in [t["name"] for t in manager._runtime.tools]
    # 成功连接后失败计数清零
    assert manager._connections[sid].retry_count == 0  # noqa: SLF001
    assert manager._connections[sid].failed_at is None  # noqa: SLF001
    # 重连后旧 handler 也能正常调用（按 server_id 现查连接表）
    result = manager._runtime.tool_handlers["mcp__flaky__echo"](text="恢复")
    assert result == "恢复"
