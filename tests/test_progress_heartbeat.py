"""生成进度心跳（2026-12-07）回归。

事故背景：一次调用生成 7.7 万 token（几乎全是 thinking）耗时十几分钟，
而多数端点不透传 thinking 增量、正文缓冲到 done 才推——界面近乎静止，
用户误判系统挂起并插话。修复 = runner 按时间节流发 progress 事件。

覆盖：
- ProgressTicker 的时间节流（短调用不发、长调用按间隔发）
- 估算 token 数（增量字符数 ÷4）与 phase 透传
- emitter 无 emit_progress 时静默跳过（鸭子类型/旧宿主）
- emit_progress 异常不中断主流程
- ChatEventEmitter 透传 progress 到 SSE 队列（不积累不落库）
- 回合累计口径 round_tokens / round_elapsed_sec（2026-12-08）：工具链多次
  调用之间不归零，缺省不出键（旧宿主 data 形状不变）
"""
import asyncio
import time

import pytest

from planify.streaming.runner import ProgressTicker
from planify.streaming.types import EventEmitter, StreamEvent, StreamEventType

from doclens.web_v2.api._chat_emitter import ChatEventEmitter
from doclens.web_v2.api._chat_events import KNOWN_EVENT_TYPES, progress_event


class _CaptureEmitter(EventEmitter):
    def __init__(self):
        self.events: list[StreamEvent] = []

    async def emit(self, event: StreamEvent) -> None:
        self.events.append(event)


def test_progress_event_shape_and_known_type():
    ev = progress_event(tokens=1234, elapsed_sec=12.34, phase="thinking")
    assert ev["type"] == "progress"
    assert ev["tokens"] == 1234
    assert ev["elapsed_sec"] == 12.3  # round 到 1 位
    assert ev["phase"] == "thinking"
    assert "progress" in KNOWN_EVENT_TYPES


def test_progress_event_defaults_phase_generating():
    assert progress_event(tokens=1, elapsed_sec=0.0)["phase"] == "generating"


def test_emit_progress_default_impl_wraps_stream_event():
    """协议默认实现：emit_progress 包 StreamEvent(PROGRESS)，字段平铺。"""
    cap = _CaptureEmitter()
    asyncio.run(cap.emit_progress(tokens=500, elapsed_sec=3.5, phase="thinking"))
    assert len(cap.events) == 1
    ev = cap.events[0]
    assert ev.event_type == StreamEventType.PROGRESS
    assert ev.data == {"tokens": 500, "elapsed_sec": 3.5, "phase": "thinking"}
    assert ev.to_sse_dict() == {"type": "progress", "tokens": 500,
                                "elapsed_sec": 3.5, "phase": "thinking"}


def test_ticker_throttles_by_time_not_by_tokens():
    """时间节流：短间隔内的多次 feed 不发事件（避免刷爆 SSE）。"""
    cap = _CaptureEmitter()

    async def go():
        t = ProgressTicker(cap, interval=60.0)
        for _ in range(50):
            await t.feed(100)

    asyncio.run(go())
    assert cap.events == []


def test_ticker_emits_after_interval():
    """达到节流间隔后发一次，且 tokens 按字符数 ÷4 估算。"""
    cap = _CaptureEmitter()

    async def go():
        t = ProgressTicker(cap, interval=0.01)
        await t.feed(4000)
        await asyncio.sleep(0.02)
        await t.feed(4000)

    asyncio.run(go())
    assert len(cap.events) == 1
    d = cap.events[0].data
    assert d["tokens"] == 2000  # 8000 字符 ÷ 4
    assert d["phase"] == "generating"
    assert d["elapsed_sec"] >= 0.0


def test_ticker_phase_thinking_propagates():
    """thinking 增量把 phase 标成 thinking（前端文案区分「推理中」）。"""
    cap = _CaptureEmitter()

    async def go():
        t = ProgressTicker(cap, interval=0.01)
        await t.feed(4000, phase="thinking")
        await asyncio.sleep(0.02)
        await t.feed(4000, phase="thinking")

    asyncio.run(go())
    assert cap.events and cap.events[0].data["phase"] == "thinking"


def test_ticker_ignores_zero_and_negative():
    cap = _CaptureEmitter()

    async def go():
        t = ProgressTicker(cap, interval=0.0)
        await t.feed(0)
        await t.feed(-5)

    asyncio.run(go())
    assert cap.events == []


def test_ticker_silent_when_emitter_lacks_emit_progress():
    """旧宿主/鸭子类型 emitter 无 emit_progress → 静默跳过，不抛错。"""

    class _Duck:
        pass

    async def go():
        t = ProgressTicker(_Duck(), interval=0.0)
        await t.feed(4000)

    asyncio.run(go())  # 不抛即通过


def test_ticker_swallows_emitter_errors():
    """进度心跳是纯展示层信号：emitter 抛错绝不能中断主流程。"""

    class _Boom:
        async def emit_progress(self, **kw):
            raise RuntimeError("宿主实现坏了")

    async def go():
        t = ProgressTicker(_Boom(), interval=0.0)
        await t.feed(4000)  # 不抛即通过

    asyncio.run(go())


def test_ticker_min_one_token():
    """不足 4 字符也至少报 1 token（避免显示 0）。"""
    cap = _CaptureEmitter()

    async def go():
        t = ProgressTicker(cap, interval=0.0)
        await t.feed(1)

    asyncio.run(go())
    assert cap.events[0].data["tokens"] == 1


def test_chat_emitter_pushes_progress_without_accumulating():
    """ChatEventEmitter 透传 progress 到队列，不进任何积累/落库通道。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000)

    async def go():
        await em.emit(StreamEvent(
            event_type=StreamEventType.PROGRESS,
            data={"tokens": 4321, "elapsed_sec": 18.7, "phase": "thinking"},
        ))

    asyncio.run(go())
    ev = q.get_nowait()
    assert ev == {"type": "progress", "tokens": 4321,
                  "elapsed_sec": 18.7, "phase": "thinking"}
    # ephemeral：不污染积累通道（刷新后消失）
    assert em.text_parts == []
    assert em.tool_calls == []
    assert em.usages == []


def test_chat_emitter_progress_defaults_on_missing_fields():
    """字段缺失时补默认值（不抛 KeyError）。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000)

    async def go():
        await em.emit(StreamEvent(event_type=StreamEventType.PROGRESS, data={}))

    asyncio.run(go())
    ev = q.get_nowait()
    assert ev == {"type": "progress", "tokens": 0, "elapsed_sec": 0.0,
                  "phase": "generating"}


@pytest.mark.parametrize("phase", ["generating", "thinking"])
def test_chat_emitter_progress_phase_passthrough(phase):
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000)

    async def go():
        await em.emit(StreamEvent(
            event_type=StreamEventType.PROGRESS,
            data={"tokens": 10, "elapsed_sec": 1.0, "phase": phase},
        ))

    asyncio.run(go())
    assert q.get_nowait()["phase"] == phase


# ---- 回合累计口径（2026-12-08）----
# 占位行显示的 token 数 / 秒表必须按**整回合**累计：ProgressTicker 按次调用，
# 工具链每次 LLM 调用重新构造 → 调用级 tokens / elapsed_sec 在工具轮之间归零
# 复位。事件额外携带 round_tokens / round_elapsed_sec（基线由 runner 维护）。


def test_ticker_round_fields_accumulate_across_calls():
    """两次调用（基线 4000 字符、回合起点 10s 前）：第二次事件的 round_tokens
    = (基线 + 本次) ÷4，round_elapsed_sec 从回合起点算而非本次调用起点。"""
    cap = _CaptureEmitter()

    async def go():
        t = ProgressTicker(
            cap, interval=0.0, round_chars_base=4000,
            round_t0=time.monotonic() - 10.0,
        )
        await t.feed(4000)

    asyncio.run(go())
    d = cap.events[0].data
    assert d["tokens"] == 1000            # 调用级：只算本次 4000 ÷4
    assert d["round_tokens"] == 2000      # 回合级：(4000 基线 + 4000) ÷4
    assert d["elapsed_sec"] < 2.0          # 调用级：刚起跑
    assert d["round_elapsed_sec"] >= 10.0  # 回合级：从回合起点算


def test_ticker_round_fields_default_to_call_scope():
    """不传基线：round_* 退化为调用级口径（首次调用即是回合起点）。"""
    cap = _CaptureEmitter()

    async def go():
        t = ProgressTicker(cap, interval=0.0)
        await t.feed(4000)

    asyncio.run(go())
    d = cap.events[0].data
    assert d["round_tokens"] == d["tokens"] == 1000
    assert d["round_elapsed_sec"] >= 0.0


def test_emit_progress_omits_round_fields_when_not_given():
    """协议默认实现：未传 round_* 时不出键（旧宿主 data 字典形状不变）。"""
    cap = _CaptureEmitter()
    asyncio.run(cap.emit_progress(tokens=500, elapsed_sec=3.5))
    assert set(cap.events[0].data) == {"tokens", "elapsed_sec", "phase"}


def test_emit_progress_carries_round_fields():
    cap = _CaptureEmitter()
    asyncio.run(cap.emit_progress(
        tokens=100, elapsed_sec=1.23, round_tokens=77000, round_elapsed_sec=812.34,
    ))
    d = cap.events[0].data
    assert d["round_tokens"] == 77000
    assert d["round_elapsed_sec"] == 812.3


def test_progress_event_round_passthrough_and_omit():
    """SSE 事件：有 round_* 透传（round 到 1 位）；无则不出键。"""
    ev = progress_event(tokens=1, elapsed_sec=1.0, round_tokens=2, round_elapsed_sec=3.456)
    assert ev["round_tokens"] == 2 and ev["round_elapsed_sec"] == 3.5
    assert "round_tokens" not in progress_event(tokens=1, elapsed_sec=1.0)
    assert "round_elapsed_sec" not in progress_event(tokens=1, elapsed_sec=1.0)


def test_chat_emitter_forwards_round_fields():
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000)

    async def go():
        await em.emit(StreamEvent(event_type=StreamEventType.PROGRESS, data={
            "tokens": 100, "elapsed_sec": 1.0, "phase": "thinking",
            "round_tokens": 5000, "round_elapsed_sec": 42.0,
        }))

    asyncio.run(go())
    ev = q.get_nowait()
    assert ev["round_tokens"] == 5000 and ev["round_elapsed_sec"] == 42.0
    assert ev["tokens"] == 100  # 调用级字段原样保留


def test_runner_round_accumulators_reset_per_run():
    """StreamingAgent 的回合累计基线：实例属性存在且 run() 开头重置。"""
    import inspect

    from planify.streaming import runner as runner_mod

    src = inspect.getsource(runner_mod.StreamingAgent.__init__)
    assert "_round_progress_chars" in src and "_round_progress_t0" in src
    run_src = inspect.getsource(runner_mod.StreamingAgent.run_stream)
    # run() 内重置（CLI/TUI 复用实例时按轮隔离，与 round_cleared_tool_use_ids 同处）
    assert "_round_progress_chars = 0" in run_src
    assert "_round_progress_t0 = time.monotonic()" in run_src
    # _astream_once 的 finally 把本次字符数并入回合基线
    once_src = inspect.getsource(runner_mod.StreamingAgent._astream_once)
    assert "self._round_progress_chars += progress_ticker.chars" in once_src
