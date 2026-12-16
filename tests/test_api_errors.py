# -*- coding: utf-8 -*-
"""未捕获异常的响应与日志契约（AP-35）。

原实现既不打日志（traceback 丢失，线上 500 无法定位）又把 ``str(exc)``
直接回传客户端（内部路径/SQL 片段泄露给 LAN 用户）。
"""
import logging

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from doclens.web_v2.api.errors import (
    INTERNAL_ERROR_DETAIL,
    CortexAPIError,
    register_error_handlers,
)


def _app() -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom")
    async def boom():
        raise ValueError("secret-internal-path C:/work/db.sqlite3")

    @app.get("/biz")
    async def biz():
        raise CortexAPIError(409, "SESSION_BUSY", "会话正在生成中")

    return app


def _client() -> TestClient:
    return TestClient(_app(), raise_server_exceptions=False)


def test_unexpected_error_does_not_leak_detail():
    r = _client().get("/boom")
    assert r.status_code == 500
    body = r.json()
    assert body["code"] == "INTERNAL_ERROR"
    assert "secret-internal-path" not in r.text
    assert body["detail"] == INTERNAL_ERROR_DETAIL


def test_unexpected_error_returns_traceback_id():
    r = _client().get("/boom")
    tid = r.json().get("traceback_id")
    assert isinstance(tid, str) and len(tid) == 8
    assert all(c in "0123456789abcdef" for c in tid)


def test_unexpected_error_logs_traceback_with_id(caplog):
    with caplog.at_level(logging.ERROR, logger="doclens.web_v2.api.errors"):
        r = _client().get("/boom")
    tid = r.json()["traceback_id"]
    records = [rec for rec in caplog.records if tid in rec.getMessage()]
    assert records, "日志里必须能用 traceback_id 找到这次异常"
    rec = records[0]
    assert rec.exc_info is not None, "必须带 traceback（logger.exception）"
    assert "secret-internal-path" in caplog.text, "完整异常文本只进日志"
    assert "GET /boom" in rec.getMessage()


def test_business_error_still_passes_detail():
    """CortexAPIError 是给用户看的业务错误——detail 原样透出，不走泛化文案。"""
    r = _client().get("/biz")
    assert r.status_code == 409
    assert r.json() == {"code": "SESSION_BUSY", "detail": "会话正在生成中"}


def test_each_failure_gets_distinct_id():
    c = _client()
    ids = {c.get("/boom").json()["traceback_id"] for _ in range(5)}
    assert len(ids) == 5


def test_client_disconnect_degraded_not_500(caplog):
    """AP-52：客户端断连（BaseHTTPMiddleware No response returned）不是服务端
    bug——返回 499 CLIENT_DISCONNECTED，日志降为 warning，不刷 ERROR。"""
    from doclens.web_v2.client_disconnect import exc_is_disconnect  # noqa: F401
    import anyio

    app = FastAPI()
    register_error_handlers(app)

    @app.get("/drop")
    async def drop():
        # 仿真 starlette 断连连锁：BaseHTTPMiddleware 包装 EndOfStream
        eos = anyio.EndOfStream()
        err = RuntimeError("No response returned.")
        err.__cause__ = eos
        raise err

    with caplog.at_level(logging.WARNING, logger="doclens.web_v2.api.errors"):
        r = TestClient(app, raise_server_exceptions=False).get("/drop")
    assert r.status_code == 499
    assert r.json() == {"code": "CLIENT_DISCONNECTED", "detail": "客户端已断开"}
    assert not any(r.levelno >= logging.ERROR for r in caplog.records), "断连不得记 ERROR"
    assert any("client disconnected" in r.getMessage() for r in caplog.records)


def test_real_error_not_mistaken_for_disconnect():
    """普通异常含相似字样不得误判：No response returned 只认独立消息。"""
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/real")
    async def real():
        raise ValueError("got: No response returned. plus secret")

    r = TestClient(app, raise_server_exceptions=False).get("/real")
    assert r.status_code == 500
    assert r.json()["code"] == "INTERNAL_ERROR"
