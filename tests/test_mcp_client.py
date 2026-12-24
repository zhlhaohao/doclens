"""MCP client 测试（ADR-0014）：store CRUD/脱敏 + 结果归一 + 工具命名。

每个用例用独立临时目录隔离 mcp_servers.json，互不污染真实配置。
连接/管理器全链路测试见 test_mcp_client_e2e.py（stdio echo fixture）。
"""
from pathlib import Path

import pytest
from mcp.types import CallToolResult, TextContent

from doclens.mcp_client import (
    normalize_tool_result,
    tool_registered_name,
)
from doclens.web_v2 import mcp_servers_store


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    """把全局配置目录重定向到临时目录。"""
    monkeypatch.setattr(mcp_servers_store, "get_global_cortex_dir", lambda: Path(tmp_path))
    yield


def _stdio(**over):
    base = {
        "name": "echo",
        "transport": "stdio",
        "command": "python",
        "args": ["server.py"],
        "env": {"TOKEN": "secret1"},
    }
    base.update(over)
    return base


# ---------- store ----------

def test_create_masks_env_and_headers():
    s = mcp_servers_store.create_server(_stdio())
    assert s["env"] == {"TOKEN": "***"}
    raw = mcp_servers_store.get_server_raw(s["id"])
    assert raw["env"] == {"TOKEN": "secret1"}


def test_create_http_masks_headers():
    s = mcp_servers_store.create_server({
        "name": "h", "transport": "http", "url": "http://x/mcp",
        "headers": {"Authorization": "Bearer abc"},
    })
    assert s["headers"] == {"Authorization": "***"}


def test_name_unique_case_insensitive():
    mcp_servers_store.create_server(_stdio())
    with pytest.raises(mcp_servers_store.McpServerError, match="同名"):
        mcp_servers_store.create_server(_stdio(name="ECHO"))


def test_stdio_requires_command():
    with pytest.raises(mcp_servers_store.McpServerError, match="command"):
        mcp_servers_store.create_server({"name": "x", "transport": "stdio", "command": ""})


def test_http_requires_url():
    with pytest.raises(mcp_servers_store.McpServerError, match="url"):
        mcp_servers_store.create_server({"name": "x", "transport": "http"})


def test_update_mask_placeholder_keeps_original():
    s = mcp_servers_store.create_server(_stdio())
    mcp_servers_store.update_server(s["id"], {
        "env": {"TOKEN": "***", "EXTRA": "new"},
        "notes": "n",
    })
    raw = mcp_servers_store.get_server_raw(s["id"])
    assert raw["env"] == {"TOKEN": "secret1", "EXTRA": "new"}
    assert raw["notes"] == "n"


def test_update_renamed_conflict():
    a = mcp_servers_store.create_server(_stdio())
    mcp_servers_store.create_server(_stdio(name="other"))
    with pytest.raises(mcp_servers_store.McpServerError, match="同名"):
        mcp_servers_store.update_server(a["id"], {"name": "OTHER"})


def test_set_enabled_roundtrip():
    s = mcp_servers_store.create_server(_stdio())
    out = mcp_servers_store.set_enabled(s["id"], False)
    assert out["enabled"] is False
    assert mcp_servers_store.get_server_raw(s["id"])["enabled"] is False


def test_delete():
    s = mcp_servers_store.create_server(_stdio())
    assert mcp_servers_store.delete_server(s["id"]) is True
    assert mcp_servers_store.get_server(s["id"]) is None
    assert mcp_servers_store.delete_server(s["id"]) is False


def test_get_all_raw_unmasked():
    mcp_servers_store.create_server(_stdio())
    all_raw = mcp_servers_store.get_all_raw()
    assert all_raw[0]["env"] == {"TOKEN": "secret1"}


def test_corrupt_file_returns_empty():
    mcp_servers_store._servers_path().parent.mkdir(parents=True, exist_ok=True)
    mcp_servers_store._servers_path().write_text("not json", encoding="utf-8")
    assert mcp_servers_store.list_servers() == []


# ---------- normalize_tool_result ----------

def test_normalize_multi_text_joins():
    r = CallToolResult(content=[
        TextContent(type="text", text="a"),
        TextContent(type="text", text="b"),
    ])
    assert normalize_tool_result(r) == "a\n\nb"


def test_normalize_is_error_prefix():
    r = CallToolResult(content=[TextContent(type="text", text="boom")], is_error=True)
    assert normalize_tool_result(r) == "Error: boom"


def test_normalize_empty_error_has_fallback_text():
    r = CallToolResult(content=[], is_error=True)
    assert normalize_tool_result(r) == "Error: MCP tool error"


def test_normalize_structured_only_when_no_text():
    r = CallToolResult(
        content=[],
        structured_content={"result": 42},
    )
    assert '"result"' in normalize_tool_result(r)


def test_normalize_structured_skipped_when_text_present():
    """SDK 2.0 自动生成的 structuredContent 与文本重复——有文本就不附加。"""
    r = CallToolResult(
        content=[TextContent(type="text", text="hello")],
        structured_content={"result": "hello"},
    )
    assert normalize_tool_result(r) == "hello"


def test_normalize_truncates_long_output():
    r = CallToolResult(content=[TextContent(type="text", text="x" * 40000)])
    out = normalize_tool_result(r)
    assert len(out) < 40000
    assert "已截断" in out


# ---------- naming ----------

def test_tool_registered_name():
    assert tool_registered_name("ctx", "query-docs") == "mcp__ctx__query-docs"


# ---------- reconcile 脏标记（日志刷屏修复） ----------


def _make_manager_with_sync_counter(monkeypatch):
    """McpClientManager + _sync_runtime_tools 调用计数。

    隔离真实环境 JIMENG_API_KEY（~/.cortex/.env 文件直读，delenv 无效）——
    patch builtin_server_configs 为空，防止内置 jimeng server 挂载污染对账
    断言（2026-10-28 合并 1028-1 引入）。
    """
    from doclens import mcp_client
    from doclens.mcp_client import McpClientManager, _ServerConnection

    monkeypatch.setattr(mcp_client, "builtin_server_configs", lambda: [])
    mgr = McpClientManager()
    calls = []
    monkeypatch.setattr(mgr, "_sync_runtime_tools", lambda: calls.append(1))
    return mgr, calls, _ServerConnection


def test_reconcile_no_change_no_sync(monkeypatch):
    """无配置变化时不同步工具表（修复前每轮轮询刷一条 INFO 日志）。"""
    import asyncio

    mgr, calls, _ = _make_manager_with_sync_counter(monkeypatch)
    monkeypatch.setattr(mcp_servers_store, "get_all_raw", lambda: [])
    for _ in range(5):
        asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    assert calls == []


def test_reconcile_disabled_first_seen_no_sync(monkeypatch):
    """首次见到 disabled server（不建连接只补壳）：工具表未变，不同步。"""
    import asyncio

    mgr, calls, _ = _make_manager_with_sync_counter(monkeypatch)
    cfg = {"id": "srv1", "name": "echo", "transport": "stdio",
           "command": "python", "enabled": False}
    monkeypatch.setattr(mcp_servers_store, "get_all_raw", lambda: [dict(cfg)])
    asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    assert calls == []
    assert mgr._connections["srv1"].status == "disabled"  # noqa: SLF001


def test_reconcile_reap_triggers_sync(monkeypatch):
    """配置删除 → 收割连接 → 同步一次（工具表真变了）。"""
    import asyncio

    mgr, calls, conn_cls = _make_manager_with_sync_counter(monkeypatch)
    cfg = {"id": "srv1", "name": "echo", "transport": "stdio", "command": "python"}
    mgr._connections["srv1"] = conn_cls(cfg)  # noqa: SLF001
    monkeypatch.setattr(mcp_servers_store, "get_all_raw", lambda: [])
    asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    assert len(calls) == 1
    assert mgr._connections == {}  # noqa: SLF001
    # 第二轮无变化 → 不再同步
    asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    assert len(calls) == 1


# ---------- failed 自动重连（2026-12-14 事故：瞬时断流 → server 永久下线） ----------


def test_retry_backoff_sequence():
    """30 → 60 → 120 → 240 → 300 封顶；0/负数按首次处理。"""
    from doclens.mcp_client import _retry_backoff

    assert _retry_backoff(0) == 30.0
    assert _retry_backoff(1) == 30.0
    assert _retry_backoff(2) == 60.0
    assert _retry_backoff(3) == 120.0
    assert _retry_backoff(4) == 240.0
    assert _retry_backoff(5) == 300.0
    assert _retry_backoff(50) == 300.0   # 封顶，不会指数爆炸


def test_describe_error_expands_exception_group():
    """ExceptionGroup 必须展开子异常类型与消息（str() 只给「N sub-exception」）。"""
    from doclens.mcp_client import _describe_error

    eg = ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionResetError("boom")])
    out = _describe_error(eg)
    assert "ExceptionGroup[1]" in out
    assert "ConnectionResetError" in out
    assert "boom" in out
    # 普通异常原样给类型 + 消息
    assert _describe_error(ValueError("bad")) == "ValueError: bad"


def test_unavailable_text_tells_llm_not_to_retry():
    """短路文案必须明确「重试无效」——否则 agent 持旧工具快照反复撞墙。"""
    from doclens.mcp_client import _unavailable_text

    failed = _unavailable_text("anysearch", "failed")
    assert "重试本工具当前无效" in failed and "自动重连" in failed
    # 每种不可用状态都必须带明确的「别重试」指令（措辞可以是「请勿」或「不要」）
    for status in ("failed", "connecting", "removed", "stopped"):
        text = _unavailable_text("srv", status)
        assert "重试" in text
        assert ("请勿" in text) or ("不要" in text)


def _failed_manager(monkeypatch, *, failed_ago: float, retry_count: int = 1):
    """建一个含 failed 连接、且 _spawn 被记录（不真建协程）的 manager。"""
    import time

    from doclens import mcp_client
    from doclens.mcp_client import McpClientManager, _ServerConnection

    monkeypatch.setattr(mcp_client, "builtin_server_configs", lambda: [])
    mgr = McpClientManager()
    cfg = {"id": "srv1", "name": "anysearch", "transport": "http", "url": "http://x/mcp"}
    conn = _ServerConnection(cfg)
    conn.status = "failed"
    conn.error = "Connection closed"
    conn.retry_count = retry_count
    conn.failed_at = time.monotonic() - failed_ago
    mgr._connections["srv1"] = conn  # noqa: SLF001
    spawned = []
    monkeypatch.setattr(
        mgr, "_spawn",
        lambda sid, c, retry_count=0: spawned.append((sid, retry_count)),
    )
    monkeypatch.setattr(mcp_servers_store, "get_all_raw", lambda: [dict(cfg)])
    return mgr, spawned


def test_reconcile_failed_backoff_not_due_no_respawn(monkeypatch):
    """退避未到期：不重连（避免坏 server 每 10s 重试刷日志）。"""
    import asyncio

    mgr, spawned = _failed_manager(monkeypatch, failed_ago=1.0, retry_count=1)
    asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    assert spawned == []
    assert mgr._connections["srv1"].status == "failed"  # noqa: SLF001


def test_reconcile_failed_backoff_due_auto_respawn(monkeypatch):
    """退避到期：自动重连并继承 retry_count（失败计数跨重建累积）。"""
    import asyncio

    mgr, spawned = _failed_manager(monkeypatch, failed_ago=31.0, retry_count=1)
    asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    assert spawned == [("srv1", 1)]


def test_reconcile_failed_retry_count_grows_backoff(monkeypatch):
    """第 3 次失败退避 120s：60s 前不重连，121s 后才重连。"""
    import asyncio

    mgr, spawned = _failed_manager(monkeypatch, failed_ago=60.0, retry_count=3)
    asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    assert spawned == []

    mgr, spawned = _failed_manager(monkeypatch, failed_ago=121.0, retry_count=3)
    asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    assert spawned == [("srv1", 3)]


def test_reconcile_failed_no_timestamp_retries(monkeypatch):
    """failed_at 缺失（异常路径兜底）：立即可重试，不因时间戳缺失永久卡死。"""
    import asyncio

    mgr, spawned = _failed_manager(monkeypatch, failed_ago=0.0)
    mgr._connections["srv1"].failed_at = None  # noqa: SLF001
    asyncio.run(mgr._reconcile_once())  # noqa: SLF001
    assert spawned == [("srv1", 1)]


# ---------- handler 短路（按 server_id 现查连接表 + 文案 + 日志） ----------


def _handler_manager(status=None, *, in_table=True, session=None):
    from doclens.mcp_client import McpClientManager, _ServerConnection

    mgr = McpClientManager()
    cfg = {"id": "srv1", "name": "anysearch", "transport": "http", "url": "http://x/mcp"}
    conn = _ServerConnection(cfg)
    conn.session = session
    if status:
        conn.status = status
    if in_table:
        mgr._connections["srv1"] = conn  # noqa: SLF001
    mgr._loop = object()   # 非 None：短路判定走连接状态而非 loop 缺失
    return mgr, conn, mgr._make_handler(conn, "search")


def test_handler_failed_returns_no_retry_text_and_logs(caplog):
    """failed 连接：文案明确别重试，且短路必须有日志（旧实现静默）。"""
    import logging

    mgr, _conn, handler = _handler_manager("failed")
    with caplog.at_level(logging.WARNING, logger="doclens.mcp_client"):
        out = handler(query="x")
    assert "重试本工具当前无效" in out
    assert any("短路" in r.getMessage() for r in caplog.records)


def test_handler_connecting_returns_no_retry_text():
    _mgr, _conn, handler = _handler_manager("connecting")
    out = handler(query="x")
    assert "不要连续重试" in out


def test_handler_removed_from_table_never_calls_stale_session():
    """连接已从表中摘除：即便旧闭包对象挂着 session，也绝不投递调用。"""
    _mgr, _conn, handler = _handler_manager("ok", in_table=False, session=object())
    out = handler(query="x")
    assert "已下线" in out


def test_handler_reads_live_connection_not_closure():
    """自动重连会换新连接对象：旧 handler 必须用表里的新连接，而非闭包旧对象。"""
    from doclens.mcp_client import _ServerConnection

    mgr, old, handler = _handler_manager("ok", session=object())
    new = _ServerConnection(dict(old.cfg))
    new.status = "failed"       # 重连后又失败
    new.session = None
    mgr._connections["srv1"] = new  # noqa: SLF001
    out = handler(query="x")
    assert "连接已断开" in out   # 读的是新连接状态，不是旧闭包的 ok


# ---------- 会话失效自动重连（2026-12-24 weixin 401 事故） ----------


def test_is_transport_failure_classifies_correctly():
    """传输层异常 → True；JSON-RPC 业务错误 / 普通异常 → False。"""
    import anyio
    import httpx2
    from mcp.shared.exceptions import MCPError

    from doclens.mcp_client import is_transport_failure

    # 直接
    assert is_transport_failure(httpx2.ReadError("reset")) is True
    assert is_transport_failure(anyio.ClosedResourceError()) is True
    # ExceptionGroup 嵌套（SDK 常见形态）
    grp = ExceptionGroup("tg", [httpx2.ConnectError("refused")])
    assert is_transport_failure(grp) is True
    # __cause__ 链式
    try:
        raise httpx2.ReadError("x")
    except httpx2.ReadError as inner:
        wrapped = RuntimeError("wrapped")
        wrapped.__cause__ = inner
    assert is_transport_failure(wrapped) is True
    # 业务错误：不重连
    assert is_transport_failure(MCPError(-32602, "Invalid params")) is False
    assert is_transport_failure(MCPError(-32601, "Unknown tool")) is False
    assert is_transport_failure(ValueError("bug")) is False
    # 循环引用不炸（ExceptionGroup 的 exceptions 列表可被塞回自身）
    a = ExceptionGroup("a", [ValueError("leaf")])
    b = ExceptionGroup("b", [a])
    a.exceptions  # noqa: B018
    outer = ExceptionGroup("c", [b, a])
    assert is_transport_failure(outer) is False
    assert is_transport_failure(ExceptionGroup("d", [a, outer])) is False


def test_handler_transport_failure_zaps_ok_connection():
    """ok 连接 + 传输层异常 → 置 failed + invalidated + 取消协程（投递到 loop）。

    handler 经 ``run_coroutine_threadsafe`` 投递到专属 loop，这里用真 loop
    跑一个挂起的 _run_connection 占位协程当 conn.task。
    """
    import asyncio
    import httpx2

    from doclens.mcp_client import McpClientManager, _ServerConnection

    async def scenario():
        mgr = McpClientManager()
        cfg = {"id": "srv1", "name": "weixin", "transport": "http",
               "url": "http://x/mcp", "timeout": 30}
        conn = _ServerConnection(cfg)
        conn.status = "ok"

        async def _hang():
            await asyncio.Event().wait()

        conn.task = asyncio.get_running_loop().create_task(_hang())

        class _Session:
            async def call_tool(self, *_a, **_k):
                raise ExceptionGroup("tg", [httpx2.ReadError("401 invalid token")])

        conn.session = _Session()  # type: ignore[assignment]
        mgr._loop = asyncio.get_running_loop()
        mgr._connections["srv1"] = conn  # noqa: SLF001
        handler = mgr._make_handler(conn, "notify")
        # handler 同步阻塞，放到线程里跑，避免堵住本 loop
        out = await asyncio.to_thread(handler, text="x")
        await asyncio.sleep(0.05)   # 让 call_soon_threadsafe 投递的 cancel 生效
        try:
            await conn.task
        except asyncio.CancelledError:
            pass
        return conn, out

    conn, out = asyncio.run(scenario())
    assert conn.invalidated is True
    assert conn.status == "failed"
    assert conn.task.done() is True
    # 走不可用短路文案（含「别重试」语义）
    assert "重试" in out


def test_handler_mcp_business_error_keeps_connection():
    """JSON-RPC 业务错误（Invalid params）不触发 zap——服务端健康，重连无意义。"""
    import asyncio

    from mcp.shared.exceptions import MCPError

    from doclens.mcp_client import McpClientManager, _ServerConnection

    async def scenario():
        mgr = McpClientManager()
        cfg = {"id": "srv1", "name": "weixin", "transport": "http",
               "url": "http://x/mcp", "timeout": 30}
        conn = _ServerConnection(cfg)
        conn.status = "ok"
        conn.task = None   # 任务缺失也不该崩

        class _Session:
            async def call_tool(self, *_a, **_k):
                raise MCPError(-32602, "Invalid params")

        conn.session = _Session()  # type: ignore[assignment]
        mgr._loop = asyncio.get_running_loop()
        mgr._connections["srv1"] = conn  # noqa: SLF001
        handler = mgr._make_handler(conn, "notify")
        out = await asyncio.to_thread(handler, text="x")
        return conn, out

    conn, out = asyncio.run(scenario())
    assert conn.invalidated is False
    assert conn.status == "ok"
    assert "调用失败" in out


async def _run_connection_cancelled(monkeypatch, *, invalidated: bool):
    """跑 _run_connection 到挂起后取消，观察 CancelledError 分支落的状态。"""
    import asyncio

    from doclens import mcp_client as mc

    monkeypatch.setattr(mc, "HANDSHAKE_TIMEOUT", 1.0)
    mgr = mc.McpClientManager()
    synced = []
    monkeypatch.setattr(mgr, "_sync_runtime_tools", lambda: synced.append(1))

    class _Session:
        async def initialize(self):
            return None

        async def list_tools(self):
            return type("R", (), {"tools": []})()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

    class _Transport:
        async def __aenter__(self):
            return (None, None)

        async def __aexit__(self, *a):
            return None

    monkeypatch.setattr(mgr, "_open_transport", lambda cfg: _Transport())
    monkeypatch.setattr(mc, "ClientSession", lambda r, w: _Session())
    cfg = {"id": "srv1", "name": "weixin", "transport": "http", "url": "http://x/mcp"}
    conn = mc._ServerConnection(cfg)
    mgr._connections["srv1"] = conn  # noqa: SLF001
    conn.invalidated = invalidated
    task = asyncio.get_running_loop().create_task(
        mgr._run_connection("srv1", conn))
    await asyncio.sleep(0.05)
    assert conn.status == "ok"
    synced.clear()   # 握手成功后的那次同步不算，只看取消分支
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    return conn, synced


def test_run_connection_cancelled_invalidated_marks_failed(monkeypatch):
    """zap 路径：CancelledError 分支落 failed + failed_at + retry_count，并摘工具。"""
    import asyncio

    conn, synced = asyncio.run(_run_connection_cancelled(monkeypatch, invalidated=True))
    assert conn.status == "failed"
    assert conn.failed_at is not None
    assert conn.retry_count == 1
    assert conn.session is None
    assert conn.tools == []
    assert synced == [1]


def test_run_connection_cancelled_by_reap_stays_silent(monkeypatch):
    """_reap 收割路径：不落 failed、不计数、不同步（避免误导日志与重复同步）。"""
    import asyncio

    conn, synced = asyncio.run(_run_connection_cancelled(monkeypatch, invalidated=False))
    assert conn.status == "ok"       # 未被 zap 分支改写
    assert conn.failed_at is None
    assert conn.retry_count == 0
    assert synced == []

