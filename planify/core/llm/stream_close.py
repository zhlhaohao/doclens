# -*- coding: utf-8 -*-
"""流式 SDK 的确定性收尾工具。

Why：``AsyncStream.close()`` / ``AsyncMessageStream.close()`` 只关闭持有的
httpx Response，SDK 内部的 ``__stream__`` async generator（属性名
``_iterator``）仍挂起在 yield 上，它持有
``_iter_events → aiter_bytes/aiter_raw → BoundAsyncStream.__aiter__`` 整条
生成器链。只靠 GC 终结器收尾时，若终结恰好发生在另一协程仍在驱动该链的
时刻，解释器就抛 unraisable：

    Exception ignored in: <async_generator object Response.aiter_raw>
    ValueError: async generator already executing

2026-11-06 日志审计：该噪音约 40 次/天，全部指向 httpx 的
``aiter_raw`` / ``BoundAsyncStream.__aiter__``，且都出现在「上一轮流结束、
下一轮请求开始」的间隙——即上一轮的流未确定性关闭。

做法：退出流消费时先 ``await _iterator.aclose()``，httpx ``aiter_raw`` 的
``finally`` 才能在事件循环内正常走完 ``await stream.aclose()``，再把
Response 交给 SDK 的上下文管理器关闭。

**2026-12-22 补充（只关一层不够）**：上面那条修的是 SDK 的第一层
（``AsyncMessageStream._iterator``）。但它内层的 ``async for sse_event in
self._raw_stream`` 用的 ``AsyncStream.__aiter__`` **生成器**同样不会被
``async for`` 自动关闭——而**只有它的 finally 才会执行
``await response.aclose()``**。只关第一层的后果是：

    L2 AsyncMessageStream._iterator   已关 ✓
    L0 AsyncStream._iterator          未关 ✗ ← 其 finally 永不执行
      └ response.aiter_bytes / aiter_raw / BoundAsyncStream.__aiter__
        / AsyncResponseStream.__aiter__ 四个 httpx2 生成器全部悬空

悬空的生成器留给 GC 终结器：终结器若恰在另一协程仍驱动该链时动手，
就抛 ``ValueError: async generator already executing``（2026-12-22 生产日志
实测 10 次/天，签名与上文三个 httpx2 生成器一一对应）。

修法：把关闭链向下再走一层——``_raw_stream._iterator``（anthropic SDK 的
``AsyncStream._iterator``，``cached_property``）与 openai SDK 的
``AsyncStream._iterator``（同名不同层）都要显式 aclose。L0 一关，其 finally
里的 ``await response.aclose()`` 在事件循环内跑完，内层 httpx2 链随之
解冻并逐层正常退出（全链归零，不再有悬挂生成器留给 GC）。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

# SDK 流的「下一层」容器属性名：anthropic 的 ``AsyncMessageStream._raw_stream``
# 持有 ``AsyncStream``，其 ``_iterator`` 才是持有 response.aclose() 的那层。
# openai SDK 的 ``AsyncStream`` 直接挂在 stream 对象上（无下一层），
# 其 ``_iterator`` 的 finally 已含 ``await response.aclose()``，本层即已到位。
_NEXT_LAYER_ATTRS = ("_raw_stream", "_stream")


async def _aclose_iterator(obj: Any) -> None:
    """关掉 ``obj._iterator``（若它是可关闭的 async generator）。"""
    iterator = getattr(obj, "_iterator", None)
    if iterator is None:
        return
    aclose = getattr(iterator, "aclose", None)
    if aclose is None:
        return
    try:
        await aclose()
    except (RuntimeError, ValueError) as e:
        # 已被消费/关闭，或恰好正在执行——都属幂等收尾，不需要噪音
        logger.debug("关闭 SDK 流迭代器失败（忽略）: %s", e)
    except BaseException:  # noqa: BLE001 —— 含取消途中的 CancelledError
        # 取消态下 await 会被立即打断：转后台补一次，别把未关的流丢给 GC
        try:
            asyncio.ensure_future(aclose())
        except Exception:  # noqa: BLE001
            pass


async def close_sdk_stream_iterator(stream: Any) -> None:
    """确定性地关闭流式 SDK 的内部事件迭代器（**逐层**）。

    私有属性按 ``getattr`` 防御访问——SDK 换实现时静默跳过，不制造新崩溃点。
    幂等：已读完/已关闭的生成器再 aclose 无副作用。

    逐层下探的原因见模块 docstring：只关 SDK 暴露的那一层（``_iterator``）
    不够——它内层 ``async for`` 用的生成器同样不会自动关闭，而**只有更内层
    的 finally 才会 ``await response.aclose()``**。逐层显式 aclose 后，
    response 的关闭在事件循环内确定完成，httpx2 的生成器链不再悬挂给 GC。
    """
    await _aclose_iterator(stream)

    # 下探一层（anthropic: stream._raw_stream；openai: 无或同名属性）。
    # 只下探一层即可——更内层的 httpx2 生成器由 L0 的 finally 负责收尾。
    for attr in _NEXT_LAYER_ATTRS:
        nxt = getattr(stream, attr, None)
        if nxt is None or nxt is stream:
            continue
        await _aclose_iterator(nxt)
