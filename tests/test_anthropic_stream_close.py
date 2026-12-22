# -*- coding: utf-8 -*-
"""AnthropicProvider.astream 的确定性收尾测试。

背景（2026-11-06 日志审计）：unraisable 每天 ~40 次，
全是 ``Response.aiter_raw`` / ``BoundAsyncStream.__aiter__`` +
``ValueError: async generator already executing``，且总出现在「上一轮流结束、
下一轮请求开始」的间隙。根因是 SDK 的 ``AsyncMessageStream._iterator``
（``__stream__`` async generator）只被 ``stream.close()`` 关掉了它持有的
httpx Response，迭代器本身留给 GC 终结器；GC 若在另一协程仍驱动该链时动手，
解释器就抛该 ValueError。

修复两条：
1. 退出时先 ``await _iterator.aclose()``，让 httpx ``aiter_raw`` 的 finally
   在事件循环内正常走完 ``await stream.aclose()``；
2. ``message_stop`` 记 trace 改读快照，不再 ``get_final_message()``
   （后者 ``until_done()`` 会重入同一个迭代器）。
"""
import asyncio
from types import SimpleNamespace

import pytest

from planify.core.llm.anthropic_provider import AnthropicProvider


class _FakeIterator:
    """模拟 SDK 的 ``__stream__`` async generator。"""

    def __init__(self, events):
        self._events = list(events)
        self.closed = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._events:
            raise StopAsyncIteration
        return self._events.pop(0)

    async def aclose(self):
        self.closed += 1


class _FakeStream:
    """模拟 anthropic ``AsyncMessageStream``（含私有 ``_iterator``）。"""

    def __init__(self, events, snapshot=None):
        self._iterator = _FakeIterator(events)
        self._snapshot = snapshot
        self.get_final_calls = 0
        self.close_calls = 0

    def __aiter__(self):
        return self._iterator

    @property
    def current_message_snapshot(self):
        if self._snapshot is None:
            raise AssertionError("snapshot not ready")
        return self._snapshot

    async def get_final_message(self):
        self.get_final_calls += 1
        async for _ in self:
            pass
        return self._snapshot

    def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.close_calls += 1
        return False


class _FakeStreamCM:
    def __init__(self, stream):
        self._stream = stream

    async def __aenter__(self):
        return self._stream

    async def __aexit__(self, *exc):
        return await self._stream.__aexit__(*exc)


class _FakeClient:
    def __init__(self, stream):
        self._stream = stream
        self.messages = SimpleNamespace(stream=lambda **kw: _FakeStreamCM(self._stream))


def _provider_with(stream):
    prov = AnthropicProvider(api_key="k", base_url="http://t.local", model="m")
    prov._ensure_async_client = lambda: _FakeClient(stream)  # type: ignore[method-assign]
    return prov


def _events():
    """message_start / delta / message_stop（provider 归一化只看 type 等字段）。"""
    return [
        SimpleNamespace(
            type="message_start", block_index=None, block_type=None,
            text_delta=None, thinking_delta=None, input_json_delta=None,
            tool_use_id=None, tool_name=None, stop_reason=None, usage=None,
        ),
        SimpleNamespace(
            type="content_block_delta", block_index=0, block_type=None,
            text_delta="hi", thinking_delta=None, input_json_delta=None,
            tool_use_id=None, tool_name=None, stop_reason=None, usage=None,
        ),
        SimpleNamespace(
            type="message_stop", block_index=None, block_type=None,
            text_delta=None, thinking_delta=None, input_json_delta=None,
            tool_use_id=None, tool_name=None, stop_reason="end_turn", usage=None,
        ),
    ]


def _consume(prov):
    """模拟 runner：message_stop 时 break。"""

    async def run():
        got = []
        async for ev in prov.astream(
            messages=[{"role": "user", "content": "hi"}], system="s", tools=[]
        ):
            got.append(ev)
            if getattr(ev, "type", None) == "message_stop":
                break
        return got

    return asyncio.run(run())


def test_iterator_closed_on_break():
    """runner 在 message_stop break 后，SDK 迭代器必须被显式关闭。"""
    stream = _FakeStream(_events(), snapshot={"ok": True})
    _consume(_provider_with(stream))
    assert stream._iterator.closed == 1, "未显式 aclose → 只能等 GC 终结器"
    assert stream.close_calls == 1


def test_iterator_closed_without_tracer():
    """无 tracer 路径同样要关（tracer 不是收尾条件）。"""
    stream = _FakeStream(_events(), snapshot=None)
    _consume(_provider_with(stream))
    assert stream._iterator.closed == 1


def test_no_iterator_double_close_on_full_consumption():
    """流自然读完也不重复关闭（aclose 幂等，只调用一次）。"""
    stream = _FakeStream(_events(), snapshot={"ok": True})

    async def run():
        async for _ in _provider_with(stream).astream(
            messages=[{"role": "user", "content": "hi"}], system="s", tools=[]
        ):
            pass

    asyncio.run(run())
    assert stream._iterator.closed == 1


class _RecordingTracer:
    def __init__(self):
        self.responses = []
        self.errors = []

    def trace_request(self, kwargs):
        return 1

    def trace_response(self, turn, native):
        self.responses.append(native)

    def trace_error(self, turn, err):
        self.errors.append(err)


def test_trace_uses_snapshot_without_reentering_iterator():
    """message_stop 记 trace 不得重入迭代器（get_final_message 会重入）。"""
    snapshot = {"usage": {"output_tokens": 5}}
    stream = _FakeStream(_events(), snapshot=snapshot)
    tracer = _RecordingTracer()

    async def run():
        async for ev in _provider_with(stream).astream(
            messages=[{"role": "user", "content": "hi"}], system="s", tools=[],
            tracer=tracer,
        ):
            if getattr(ev, "type", None) == "message_stop":
                break

    asyncio.run(run())
    assert stream.get_final_calls == 0, "不应重入 until_done"
    assert tracer.responses == [snapshot]
    assert tracer.errors == []


def test_trace_falls_back_when_snapshot_missing():
    """快照不可用时退回 get_final_message（保持 trace 不丢数据）。"""
    stream = _FakeStream(_events(), snapshot=None)
    tracer = _RecordingTracer()

    async def run():
        async for ev in _provider_with(stream).astream(
            messages=[{"role": "user", "content": "hi"}], system="s", tools=[],
            tracer=tracer,
        ):
            if getattr(ev, "type", None) == "message_stop":
                break

    asyncio.run(run())
    assert stream.get_final_calls == 1
    assert len(tracer.responses) == 1


class _FakeRawStream:
    """模拟 anthropic ``AsyncStream``（SDK 内层：其 ``_iterator`` 的 finally
    才是 ``await response.aclose()`` 的落点）。"""

    def __init__(self):
        self._iterator = _FakeIterator([])
        self.close_calls = 0

    async def close(self):
        self.close_calls += 1


class TestCloseHelper:
    """共享收尾工具（planify.core.llm.stream_close）的边界行为。"""

    def test_no_iterator_is_noop(self):
        from planify.core.llm.stream_close import close_sdk_stream_iterator

        asyncio.run(close_sdk_stream_iterator(object()))  # 不抛

    def test_idempotent(self):
        from planify.core.llm.stream_close import close_sdk_stream_iterator

        it = _FakeIterator([])
        asyncio.run(close_sdk_stream_iterator(SimpleNamespace(_iterator=it)))
        asyncio.run(close_sdk_stream_iterator(SimpleNamespace(_iterator=it)))
        assert it.closed == 2  # aclose 幂等，不会抛

    def test_already_executing_swallowed(self):
        """迭代器正在执行（aclose 抛 ValueError）时不得向上冒泡。"""
        from planify.core.llm.stream_close import close_sdk_stream_iterator

        class _Busy:
            async def aclose(self):
                raise ValueError("async generator already executing")

        asyncio.run(close_sdk_stream_iterator(SimpleNamespace(_iterator=_Busy())))

    def test_nested_raw_stream_iterator_closed(self):
        """**内层** ``_raw_stream._iterator`` 也必须被关（2026-12-22 修复）。

        只关 SDK 暴露的那一层不够：它内层 ``async for`` 用的生成器不会自动
        关闭，而**只有更内层的 finally 才会 ``await response.aclose()``**——
        不关则 httpx2 生成器链悬空留给 GC 终结器，撞上就抛
        ``ValueError: async generator already executing``。
        """
        from planify.core.llm.stream_close import close_sdk_stream_iterator

        raw = _FakeRawStream()
        stream = SimpleNamespace(_iterator=_FakeIterator([]), _raw_stream=raw)
        asyncio.run(close_sdk_stream_iterator(stream))
        assert stream._iterator.closed == 1
        assert raw._iterator.closed == 1, "内层迭代器未关 → httpx2 链悬挂给 GC"

    def test_nested_layer_missing_is_noop(self):
        """没有下一层（openai SDK 形态）时不得报错。"""
        from planify.core.llm.stream_close import close_sdk_stream_iterator

        stream = SimpleNamespace(_iterator=_FakeIterator([]))
        asyncio.run(close_sdk_stream_iterator(stream))
        assert stream._iterator.closed == 1

    def test_self_referential_next_layer_skipped(self):
        """下一层指向自身时不得自激（无限递归）。"""
        from planify.core.llm.stream_close import close_sdk_stream_iterator

        stream = SimpleNamespace(_iterator=_FakeIterator([]))
        stream._raw_stream = stream
        asyncio.run(close_sdk_stream_iterator(stream))
        assert stream._iterator.closed == 1


def _free_port():
    """取一个空闲端口（避免与 CI/并行测试撞端口）。"""
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestRealSDKChainClosed:
    """真 SDK 链路的端到端断言（2026-12-22 修复的实测口径）。

    判据不是「mock 的 aclose 被调用了几次」，而是**真 httpx2 生成器链在回合
    结束时是否还有存活**——悬挂的生成器只能等 GC 终结器收尾，而终结器撞上
    仍在 await 的链就抛 ``ValueError: async generator already executing``
    （2026-12-22 生产日志实测 10 次/天）。

    用弱引用采样（强引用会阻止 GC 终结，反而测不出问题）。
    """

    def _run_chain(self, rounds=3):
        """跑 N 轮真 SDK 流（本地 SSE 服务），返回存活生成器计数。"""
        import threading
        import time
        import weakref
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        import httpx2

        port = _free_port()
        msg_start = (
            b"event: message_start\n"
            b'data: {"type":"message_start","message":{"id":"m1","type":"message",'
            b'"role":"assistant","model":"m","content":[],"stop_reason":null,'
            b'"stop_sequence":null,"usage":{"input_tokens":1,"output_tokens":0}}}\n\n'
        )
        delta = (
            b"event: content_block_delta\n"
            b'data: {"type":"content_block_delta","index":0,'
            b'"delta":{"type":"text_delta","text":"hi"}}\n\n'
        )
        stop_event = b'event: message_stop\ndata: {"type":"message_stop"}\n\n'
        # 服务端保持连接开启的闸门
        hold = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                n = int(self.headers.get("content-length", 0))
                self.rfile.read(n)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("transfer-encoding", "chunked")
                self.end_headers()
                for part in (msg_start, delta, stop_event):
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                    self.wfile.flush()
                # **关键**：不发送结束 chunk，保持连接开启——客户端的下一次读
                # 永远 pending（await 悬挂）。真实端点（SSE/流式）在消费方
                # 提前中断时也是这个状态：响应体未读完，读取挂在 socket 上。
                hold.wait(30)

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        srv.daemon_threads = True
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        time.sleep(0.3)

        refs = []
        orig_raw = httpx2.Response.aiter_raw
        orig_bytes = httpx2.Response.aiter_bytes

        def aiter_raw(self, *a, **kw):
            g = orig_raw(self, *a, **kw)
            refs.append(weakref.ref(g))
            return g

        def aiter_bytes(self, *a, **kw):
            g = orig_bytes(self, *a, **kw)
            refs.append(weakref.ref(g))
            return g

        httpx2.Response.aiter_raw = aiter_raw
        httpx2.Response.aiter_bytes = aiter_bytes

        async def run():
            import contextlib

            from planify.core.llm.anthropic_provider import AnthropicProvider

            prov = AnthropicProvider(
                api_key="k", base_url=f"http://127.0.0.1:{port}", model="m"
            )
            for _ in range(rounds):
                async with contextlib.aclosing(
                    prov.astream(
                        messages=[{"role": "user", "content": "hi"}],
                        system="",
                        tools=[],
                        max_tokens=64,
                    )
                ) as stream:
                    async for _ev in stream:
                        break
            await asyncio.sleep(0.2)
            # **在事件循环内测量**——循环关闭会终结生成器，之后再数就看不出
            # 「回合结束时是否悬挂」这个关键差异。
            return sum(1 for r in refs if r() is not None)

        try:
            alive = asyncio.run(run())
        finally:
            httpx2.Response.aiter_raw = orig_raw
            httpx2.Response.aiter_bytes = orig_bytes
            hold.set()
            srv.shutdown()

        total = len(refs)
        return alive, total

    def test_no_generator_left_alive_for_gc(self):
        """回合结束后不得有 httpx2 生成器存活（全部已确定性关闭）。"""
        alive, total = self._run_chain(rounds=3)
        assert total > 0, "未捕获到生成器（采样失效，测试无意义）"
        assert alive == 0, (
            f"回合结束后仍有 {alive}/{total} 个 httpx2 生成器存活 → "
            "悬挂给 GC 终结器 → 可能抛 'async generator already executing'"
        )
