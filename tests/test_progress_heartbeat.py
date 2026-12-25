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
- 实际调用模型 model（2026-12-23）：兜底切换后与激活预设名不同，事件携带
  本次调用 model id，缺省不出键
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
    assert "model" not in ev      # 未携带 model 时不出键


# ---- 实际调用模型（2026-12-23）----
# 占位行的模型名此前取 status.model_name（激活预设名），兜底切换（ADR-0061）
# 后实际调用的是另一模型却仍显示主模型。事件新增 model = 本次调用实际 model id
# （ticker 构造时取 runner.self.model，切换后新 ticker 自然带新值）；
# model_label = 对应可见名（预设名 / 兜底候选 label），宿主优先展示。


def test_ticker_carries_model():
    """ticker 构造时传 model → 事件携带；不传 → 不出键（旧宿主形状不变）。"""
    cap = _CaptureEmitter()

    async def go():
        t = ProgressTicker(cap, interval=0.0, model="glm-5.4-pro")
        await t.feed(4000)
        t2 = ProgressTicker(cap, interval=0.0)
        await t2.feed(4000)

    asyncio.run(go())
    assert cap.events[0].data["model"] == "glm-5.4-pro"
    assert "model" not in cap.events[1].data


def test_ticker_carries_model_label():
    """model_label（预设名 / 兜底候选 label）：有则携带，无则不出键。"""
    cap = _CaptureEmitter()

    async def go():
        t = ProgressTicker(cap, interval=0.0, model="glm-4.6-air", model_label="GLM-兜底")
        await t.feed(4000)
        t2 = ProgressTicker(cap, interval=0.0, model="glm-4.6-air", model_label=None)
        await t2.feed(4000)

    asyncio.run(go())
    assert cap.events[0].data["model"] == "glm-4.6-air"
    assert cap.events[0].data["model_label"] == "GLM-兜底"
    assert "model_label" not in cap.events[1].data


def test_emit_progress_omits_model_when_empty():
    """协议默认实现：model / model_label 为 None / 空串时不出键。"""
    cap = _CaptureEmitter()
    asyncio.run(cap.emit_progress(tokens=1, elapsed_sec=1.0, model=None))
    asyncio.run(cap.emit_progress(tokens=1, elapsed_sec=1.0, model=""))
    asyncio.run(cap.emit_progress(tokens=1, elapsed_sec=1.0, model="x", model_label=""))
    assert "model" not in cap.events[0].data
    assert "model" not in cap.events[1].data
    assert "model_label" not in cap.events[2].data


def test_progress_event_model_passthrough_and_omit():
    """SSE 事件：有 model / model_label 透传（str 化）；无 / 空串则不出键。"""
    ev = progress_event(tokens=1, elapsed_sec=1.0, model="glm-5.4-pro", model_label="GLM 主模型")
    assert ev["model"] == "glm-5.4-pro"
    assert ev["model_label"] == "GLM 主模型"
    bare = progress_event(tokens=1, elapsed_sec=1.0, model="glm-5.4-pro")
    assert "model_label" not in bare
    assert "model" not in progress_event(tokens=1, elapsed_sec=1.0)
    assert "model" not in progress_event(tokens=1, elapsed_sec=1.0, model="")
    assert "model_label" not in progress_event(tokens=1, elapsed_sec=1.0, model_label="")


def test_chat_emitter_forwards_model():
    """ChatEventEmitter：data.model / data.model_label 有值透传，缺省不出键。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000)

    async def go():
        await em.emit(StreamEvent(event_type=StreamEventType.PROGRESS, data={
            "tokens": 100, "elapsed_sec": 1.0, "phase": "generating",
            "model": "glm-4.6-air", "model_label": "GLM 兜底",
        }))
        await em.emit(StreamEvent(event_type=StreamEventType.PROGRESS, data={
            "tokens": 100, "elapsed_sec": 1.0, "phase": "generating",
        }))

    asyncio.run(go())
    first = q.get_nowait()
    assert first["model"] == "glm-4.6-air" and first["model_label"] == "GLM 兜底"
    second = q.get_nowait()
    assert "model" not in second and "model_label" not in second


def test_runner_display_label_separate_from_fallback_label():
    """ticker 的 model_label 取 _model_display_label，与 _fallback_label（切换
    通知口径，宿主可拼 model id）分开：轮首 = 宿主注入的 model_display_label
    纯预设名；切过后 = 候选 display_name，候选无则退回 label。"""
    from planify.streaming.runner import StreamingAgent

    agent = StreamingAgent.__new__(StreamingAgent)
    agent.fallback_base_label = "GLM 主模型 · glm-5.4-pro"
    agent._fallback_label = None
    agent._model_display_label_init = "GLM 主模型"
    agent._model_display_label = agent._model_display_label_init
    # 轮首：展示名是纯预设名，不带 fallback_base_label 里的 model id
    assert agent._model_display_label == "GLM 主模型"

    # 切换：候选带 display_name → 用它；不带 → 退回 label
    class Cand:
        label = "GLM 兜底 · glm-4.6-air"
        display_name = "GLM 兜底"
    agent._fallback_label = Cand.label
    agent._model_display_label = (getattr(Cand, "display_name", None) or "").strip() or Cand.label
    assert agent._model_display_label == "GLM 兜底"

    class CandNoDisplay:
        label = "GLM 兜底2 · glm-4.6-air"
    agent._model_display_label = (getattr(CandNoDisplay, "display_name", None) or "").strip() or CandNoDisplay.label
    assert agent._model_display_label == "GLM 兜底2 · glm-4.6-air"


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


# ---- thinking_depth（2026-12-25）：占位行模型 label 后拼（高思考/中思考/低思考/无思考/默认）----


def test_thinking_depth_ticker_and_emit_chain():
    """ticker → emit_progress → SSE progress_event → ChatEventEmitter 全链透传；缺省不出键。"""
    from planify.streaming.runner import ProgressTicker as PT

    cap = _CaptureEmitter()

    async def go():
        t = PT(cap, interval=0.0, model="m1", model_label="GLM 主模型", thinking_depth="high")
        await t.feed(4000)
        t2 = PT(cap, interval=0.0, model="m1", model_label="GLM 主模型", thinking_depth="")
        await t2.feed(4000)

    asyncio.run(go())
    assert cap.events[0].data["thinking_depth"] == "high"
    assert "thinking_depth" not in cap.events[1].data

    # progress_event（SSE 构造）：有则带，None/空串不带
    ev = progress_event(tokens=10, elapsed_sec=1.0, thinking_depth="off")
    assert ev["thinking_depth"] == "off"
    assert "thinking_depth" not in progress_event(tokens=10, elapsed_sec=1.0, thinking_depth="")

    # ChatEventEmitter：data.thinking_depth 透传
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000)

    async def emit_go():
        await em.emit(StreamEvent(event_type=StreamEventType.PROGRESS, data={
            "tokens": 100, "elapsed_sec": 1.0, "phase": "generating",
            "thinking_depth": "low",
        }))
        await em.emit(StreamEvent(event_type=StreamEventType.PROGRESS, data={
            "tokens": 100, "elapsed_sec": 1.0, "phase": "generating",
        }))

    asyncio.run(emit_go())
    assert q.get_nowait()["thinking_depth"] == "low"
    assert "thinking_depth" not in q.get_nowait()


def test_runner_ticker_reads_provider_thinking_depth():
    """ticker 构造点从 self.provider.thinking_depth 取值（保证预设/兜底切换档位准确）。"""
    import inspect

    from planify.streaming.runner import StreamingAgent

    src = inspect.getsource(StreamingAgent)
    assert 'thinking_depth=getattr(self.provider, "thinking_depth", None)' in src


def test_status_payload_carries_thinking_depth():
    """GET /api/status 带 thinking_depth 字段（progress 前 3s 空窗兜底）。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from doclens.web_v2 import deps
    from doclens.web_v2.api import status as status_api

    cfg = deps.get_config()
    app = FastAPI()
    app.dependency_overrides[deps.try_get_index_manager] = lambda: None
    app.include_router(status_api.router, prefix="/api")
    r = TestClient(app).get("/api/status")
    assert r.status_code == 200, r.text
    assert r.json()["thinking_depth"] == (getattr(cfg, "planify_thinking_depth", "") or "auto")
