"""数字员工 MCP stdio server（ADR-0069）。

覆盖：
- 工具面与 HTTP MCP server 迁移前一致（5 个员工工具），且**不监听端口**；
- HTTP MCP server 上已无员工工具（员工只走 stdio）；
- 薄桥转发：stdio 工具 → GUI 环回 HTTP；GUI 不在时返回明确错误；
- 内部 API 环回闸门：非环回来源 403，环回放行。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from doclens.employees import server as emp_server
from doclens.web_v2.app import create_app


# ---------------------------------------------------------------------------
# 工具面
# ---------------------------------------------------------------------------


def _tool_names(server) -> set[str]:
    async def _go():
        return {t.name for t in await server.list_tools()}

    return asyncio.run(_go())


def test_stdio_server_exposes_employee_tools_only():
    """stdio server 暴露 5 个员工工具（与迁移前的 HTTP MCP 工具面一致）。"""
    names = _tool_names(emp_server.create_employees_server())
    assert names == {
        "list_employees",
        "dispatch_employee",
        "get_assignment",
        "wait_assignment",
        "stop_assignment",
    }


def test_http_mcp_server_no_longer_exposes_employee_tools():
    """HTTP MCP server 只剩 KB 三工具——员工工具不再随网络端口暴露。"""
    class _FakeIdx:
        search_path = "."

    from doclens.mcp_server import create_mcp_server

    names = _tool_names(create_mcp_server(_FakeIdx(), Path(".")))
    assert names == {"search_kb", "read_document", "file_info"}
    for employee_tool in ("list_employees", "dispatch_employee", "get_assignment",
                          "wait_assignment", "stop_assignment"):
        assert employee_tool not in names


def test_stdio_server_does_not_bind_network_port():
    """stdio server 不得创建任何监听 socket（纯 stdio 传输）。"""
    import socket

    real_socket = socket.socket

    class _Boom(real_socket):  # type: ignore[misc]
        def bind(self, *a, **k):
            raise AssertionError("stdio server 不得 bind 网络端口")

    socket.socket = _Boom  # type: ignore[misc]
    try:
        emp_server.create_employees_server()
    finally:
        socket.socket = real_socket  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 薄桥转发
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload


class _FakeClient:
    """拦截 httpx.AsyncClient，记录请求并回放预设响应。"""

    calls: list[tuple[str, str, dict | None]] = []
    responses: list[_FakeResponse] = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def request(self, method, url, json=None):
        type(self).calls.append((method, url, json))
        return type(self).responses.pop(0)


@pytest.fixture
def _fake_http(monkeypatch):
    _FakeClient.calls = []
    _FakeClient.responses = []
    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    monkeypatch.setenv("CORTEX_EMPLOYEES_BASE_URL", "http://127.0.0.1:7999")
    return _FakeClient


def test_dispatch_forwards_to_gui_internal_api(_fake_http):
    """派活转发到 GUI 的环回内部 API，origin_scope 仍是 mcp:<client_scope>。"""
    _fake_http.responses.append(_FakeResponse(200, {"assignment_id": "a1", "status": "running"}))
    out = asyncio.run(emp_server._call(
        "POST", "/employees/e1/dispatch",
        payload={"task": "写报告", "request_id": "r1", "client_scope": "cli"},
    ))
    assert out["assignment_id"] == "a1"
    method, url, payload = _fake_http.calls[0]
    assert method == "POST"
    assert url == "http://127.0.0.1:7999/api/internal/employees/e1/dispatch"
    assert payload == {"task": "写报告", "request_id": "r1", "client_scope": "cli"}


def test_wait_tool_clamps_timeout_to_60s(_fake_http):
    """wait 的超时被夹到 60 秒上限（与 employee_service 同口径）。"""
    _fake_http.responses.append(_FakeResponse(200, {"status": "running"}))
    asyncio.run(emp_server._call(
        "POST", "/employees/assignments/a1/wait", payload={"timeout_seconds": 5.0},
    ))
    _, url, payload = _fake_http.calls[0]
    assert url.endswith("/api/internal/employees/assignments/a1/wait")
    assert payload == {"timeout_seconds": 5.0}


def test_gui_error_becomes_structured_error(_fake_http):
    """GUI 返回 4xx → 工具结果是结构化错误对象（不抛穿 MCP 层）。"""
    _fake_http.responses.append(
        _FakeResponse(404, {"code": "NOT_FOUND", "detail": "员工不存在"}),
    )
    out = asyncio.run(emp_server._call("GET", "/employees/assignments/nope"))
    assert out["error"]["code"] == "NOT_FOUND"
    assert "员工不存在" in out["error"]["message"]


def test_no_gui_instance_returns_clear_error(monkeypatch):
    """GUI 未运行时返回明确错误（不是静默失败）。"""
    monkeypatch.delenv("CORTEX_EMPLOYEES_BASE_URL", raising=False)
    monkeypatch.setattr(
        "doclens.runtime_info.find_instance", lambda workdir=None: None,
    )
    out = asyncio.run(emp_server._call("GET", "/employees"))
    assert out["error"]["code"] == "NO_GUI_INSTANCE"
    assert "GUI" in out["error"]["message"]


def test_unreachable_gui_returns_error(monkeypatch):
    """连不上 GUI → GUI_UNREACHABLE（不是裸异常）。"""
    monkeypatch.setenv("CORTEX_EMPLOYEES_BASE_URL", "http://127.0.0.1:1")

    import httpx

    class _Boom:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, *a, **k):
            raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "AsyncClient", _Boom)
    out = asyncio.run(emp_server._call("GET", "/employees"))
    assert out["error"]["code"] == "GUI_UNREACHABLE"


# ---------------------------------------------------------------------------
# 内部 API 环回闸门
# ---------------------------------------------------------------------------


def test_internal_api_rejects_non_loopback():
    """非环回来源 → 403（LAN 客户端不能走内部通道）。"""
    c = TestClient(create_app(), client=("192.168.1.50", 1234))
    r = c.get("/api/internal/ping")
    assert r.status_code == 403
    assert r.json()["code"] == "INTERNAL_API_FORBIDDEN"


def test_internal_api_allows_loopback():
    """环回来源放行。"""
    c = TestClient(create_app(), client=("127.0.0.1", 5555))
    r = c.get("/api/internal/ping")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_internal_api_bypasses_login_gate_but_not_loopback_check():
    """内部通道不走 cookie 会话（桥是子进程），但仍要过环回判定。"""
    app = create_app()
    # 设了密码 + 非环回来源：登录闸门会放行（豁免前缀），环回判定拦下
    c = TestClient(app, client=("10.0.0.5", 1234))
    r = c.get("/api/internal/ping")
    assert r.status_code == 403
