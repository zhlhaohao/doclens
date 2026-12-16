"""客户端断连识别（AP-52）：浏览器刷新/关标签页属正常网络行为，不算错误。

典型链条（实测 2026-12-16「关于」弹窗 24 错误的根因）：

1. 浏览器刷新时 RST 在途连接 → asyncio proactor 在
   ``_ProactorBasePipeTransport._call_connection_lost`` 里对已死 socket
   ``shutdown()`` 抛 ``ConnectionResetError (WinError 10054)``，
   经 asyncio 默认 exception handler ``logger.error`` 进日志；
2. starlette ``BaseHTTPMiddleware`` 在请求流被断后 ``EndOfStream`` →
   ``RuntimeError("No response returned.")``，经统一错误处理器
   ``logger.exception("unhandled API error ...")`` 进日志。

两类都是对端行为，不是服务端 bug——识别出来降级（debug / warning），
让错误计数与日志里的 ERROR 只反映真正需要关注的异常。
"""
from __future__ import annotations

import logging
from typing import Optional

# 对端强制断开的异常类型（Windows 10054 / 写已关管道 / 客户端提前断开）
_DISCONNECT_EXCS: tuple[type[BaseException], ...] = (
    ConnectionResetError,
    ConnectionAbortedError,
    BrokenPipeError,
    TimeoutError,
)

# starlette BaseHTTPMiddleware 客户端断连的连锁尾巴（无 exc 时也认消息文案）
_NO_RESPONSE_MARKERS = (
    "No response returned.",
    "Target server closed the connection without a complete response.",
)


def exc_is_disconnect(exc: Optional[BaseException]) -> bool:
    """递归剥 ExceptionGroup / __cause__ / __context__，任一层是对端断开即 True。"""
    seen: set[int] = set()
    stack = [exc]
    while stack:
        e = stack.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        if isinstance(e, _DISCONNECT_EXCS):
            return True
        if isinstance(e, BaseExceptionGroup):
            stack.extend(e.exceptions)
        else:
            stack.append(e.__cause__)
            stack.append(e.__context__)
    return False


# starlette BaseHTTPMiddleware 客户端断连的标志性异常类型（无消息体）
_END_OF_STREAM_NAMES = ("EndOfStream", "ClosedResourceError")


def is_starlette_disconnect(exc: Optional[BaseException]) -> bool:
    """starlette BaseHTTPMiddleware 的断连连锁（结构化判定，不 grep 文本）：
    RuntimeError("No response returned.")，其 __cause__/__context__ 是
    anyio EndOfStream/ClosedResourceError——只认因果链，异常文本里恰好
    含「No response returned」字样的真错误不误判。"""
    e = exc
    seen: set[int] = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if type(e).__name__ in _END_OF_STREAM_NAMES:
            return True
        if isinstance(e, RuntimeError) and str(e) == "No response returned.":
            e = e.__cause__ or e.__context__
            continue
        return False
    return False


def _record_message(record: logging.LogRecord) -> str:
    try:
        return record.getMessage()
    except Exception:  # noqa: BLE001 — 消息格式化失败按原样兜底
        return str(record.msg)


def record_is_client_disconnect(record: logging.LogRecord) -> bool:
    """判定一条日志记录是否「客户端断连噪声」。

    - exc_info 链上是对端断开异常（asyncio connection_lost、httpx ReadError 等）；
    - 或消息/异常文本命中 starlette 断连连锁的标志性文案
      （``No response returned`` 由 EndOfStream 引起，EndOfStream 无消息体，
      只能靠文案识别）。
    """
    if exc_is_disconnect(record.exc_info[1] if record.exc_info else None):
        return True
    text = _record_message(record)
    if any(m in text for m in _NO_RESPONSE_MARKERS):
        return True
    if record.exc_info and record.exc_info[1] is not None:
        if any(m in str(record.exc_info[1]) for m in _NO_RESPONSE_MARKERS):
            return True
    if record.exc_text:
        if any(m in record.exc_text for m in _NO_RESPONSE_MARKERS):
            return True
        if "anyio.EndOfStream" in record.exc_text:
            return True
    return False
