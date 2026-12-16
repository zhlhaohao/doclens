# -*- coding: utf-8 -*-
"""客户端断连识别与降噪（AP-52）。

2026-12-16「关于」弹窗 24 错误实证：浏览器刷新 RST 在途连接 →
proactor connection_lost 抛 ConnectionResetError（WinError 10054）+
starlette「No response returned」连锁——对端行为不该计入错误数。
"""
import asyncio
import logging

import pytest

from doclens.web_v2.client_disconnect import (
    exc_is_disconnect,
    record_is_client_disconnect,
)


def test_connection_reset_is_disconnect():
    assert exc_is_disconnect(ConnectionResetError(10054, "远程主机强迫关闭"))


def test_broken_pipe_and_aborted_are_disconnect():
    assert exc_is_disconnect(BrokenPipeError())
    assert exc_is_disconnect(ConnectionAbortedError())


def test_unrelated_exception_is_not_disconnect():
    assert not exc_is_disconnect(ValueError("boom"))
    assert not exc_is_disconnect(RuntimeError("No response returned."))


def test_cause_chain_is_unwrapped():
    # starlette 连锁：RuntimeError ← EndOfStream ← (无 exc_info 的 recv_stream)
    root = ConnectionResetError(10054)
    chain = RuntimeError("No response returned.")
    chain.__cause__ = root
    assert exc_is_disconnect(chain)


def test_exception_group_is_unwrapped():
    group = ExceptionGroup("unhandled", [ConnectionResetError(10054)])
    assert exc_is_disconnect(group)
    assert not exc_is_disconnect(ExceptionGroup("unhandled", [ValueError("x")]))


def test_none_and_context_cycle_safe():
    assert not exc_is_disconnect(None)
    a = ValueError("a")
    b = TypeError("b")
    a.__context__ = b
    b.__context__ = a  # 环：不得死循环
    assert not exc_is_disconnect(a)


def test_record_by_exc_info():
    rec = logging.LogRecord(
        "asyncio", logging.ERROR, "p", 1,
        "Exception in callback _call_connection_lost()", (), None,
    )
    rec.exc_info = (ConnectionResetError, ConnectionResetError(10054), None)
    assert record_is_client_disconnect(rec)


def test_record_by_message_marker():
    rec = logging.LogRecord(
        "doclens.web_v2.api.errors", logging.ERROR, "p", 1,
        "unhandled API error [abcd1234] GET /", (), None,
    )
    rec.exc_info = (
        RuntimeError, RuntimeError("No response returned."), None,
    )
    assert record_is_client_disconnect(rec)


def test_record_unrelated_error_not_exempt():
    rec = logging.LogRecord(
        "x", logging.ERROR, "p", 1, "boom: secret failure", (), None,
    )
    rec.exc_info = (ValueError, ValueError("secret"), None)
    assert not record_is_client_disconnect(rec)


def test_counter_exempts_disconnect():
    """install_error_counter：断连记录不计入 errors，真异常计入。"""
    from doclens.web_v2 import runtime_vitals

    runtime_vitals.install_error_counter()
    before = runtime_vitals.error_count()

    logging.getLogger("test.ap52").error(
        "noise", exc_info=ConnectionResetError(10054)
    )
    assert runtime_vitals.error_count() == before, "断连噪声不得计入错误数"

    logging.getLogger("test.ap52").error("real failure %s", "x")
    assert runtime_vitals.error_count() == before + 1, "真异常必须计数"


@pytest.mark.asyncio
async def test_app_loop_handler_quiets_connection_reset(caplog):
    """lifespan 装的 exception handler：connection_lost 的 ConnectionResetError 降 debug，其余走默认。"""
    from doclens.web_v2.app import _quiet_connection_reset

    loop = asyncio.get_running_loop()
    reset_ctx = {
        "message": "_ProactorBasePipeTransport._call_connection_lost()",
        "exception": ConnectionResetError(10054),
    }
    with caplog.at_level(logging.DEBUG, logger=asyncio.__name__.split(".")[0]):
        with caplog.at_level(logging.DEBUG, logger="asyncio"):
            _quiet_connection_reset(loop, reset_ctx)
    assert any(r.levelno == logging.DEBUG for r in caplog.records), "断连须降为 debug"

    real_ctx = {"message": "Task exception was never retrieved", "exception": ValueError("boom")}
    with caplog.at_level(logging.ERROR, logger="asyncio"):
        _quiet_connection_reset(loop, real_ctx)  # 走 default_exception_handler
    assert any(
        r.levelno == logging.ERROR and "never retrieved" in r.getMessage()
        for r in caplog.records
    ), "非断连异常必须维持默认 handler 行为（ERROR 记录）"
