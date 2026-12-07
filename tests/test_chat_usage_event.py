"""usage 事件链路（2026-09-17 会话信息弹窗）：

- planify EventEmitter.emit_usage 默认实现 → StreamEvent(USAGE)
- ChatEventEmitter 逐条收集全量 usage（含宿主注入的 context_window）并直推队列
"""
import asyncio

from planify.streaming.types import EventEmitter, StreamEvent, StreamEventType

from doclens.web_v2.api._chat_emitter import ChatEventEmitter
from doclens.web_v2.api._chat_events import KNOWN_EVENT_TYPES, usage_event


class _CaptureEmitter(EventEmitter):
    """只实现 emit() 的最小 emitter：验证协议便捷方法默认实现。"""

    def __init__(self):
        self.events: list[StreamEvent] = []

    async def emit(self, event: StreamEvent) -> None:
        self.events.append(event)


def test_emit_usage_default_impl_wraps_stream_event():
    cap = _CaptureEmitter()
    usage = {"input_tokens": 100, "output_tokens": 10,
             "cache_creation_input_tokens": 5, "cache_read_input_tokens": 20}
    asyncio.run(cap.emit_usage(usage))
    assert len(cap.events) == 1
    ev = cap.events[0]
    assert ev.event_type == StreamEventType.USAGE
    assert ev.data == usage
    # to_sse_dict 线格式：type 在外，字段平铺
    assert ev.to_sse_dict() == {"type": "usage", **usage}


def test_usage_event_known_type_and_shape():
    assert "usage" in KNOWN_EVENT_TYPES
    ev = usage_event({"input_tokens": 7}, context_window=200000)
    assert ev["type"] == "usage"
    assert ev["input_tokens"] == 7
    assert ev["context_window"] == 200000
    # 缺省字段补 0
    assert ev["cache_read_input_tokens"] == 0


def test_chat_emitter_collects_all_usages_and_pushes():
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000)
    first = {"input_tokens": 100, "output_tokens": 10,
             "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    second = {"input_tokens": 300, "output_tokens": 20,
              "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}

    async def go():
        await em.emit_usage(first)
        await em.emit_usage(second)

    asyncio.run(go())
    # 逐条全量收集（工具循环的中间调用也进累计，弹窗与 trace 同口径）；
    # 末条即该轮峰值占用
    assert len(em.usages) == 2
    assert em.usages[0]["input_tokens"] == 100
    assert em.usages[-1]["input_tokens"] == 300
    assert em.usages[-1]["context_window"] == 200000
    # 队列两次入队，线格式与 usage_event 同构
    ev1 = q.get_nowait()
    ev2 = q.get_nowait()
    assert ev1["type"] == "usage" and ev1["input_tokens"] == 100
    assert ev2["type"] == "usage" and ev2["input_tokens"] == 300


def test_emit_notice_default_impl_wraps_stream_event():
    """协议默认实现：emit_notice 包 StreamEvent(NOTICE)，detail/level 平铺。"""
    cap = _CaptureEmitter()
    asyncio.run(cap.emit_notice("上下文已达约 160K tokens，已自动压缩会话历史"))
    assert len(cap.events) == 1
    ev = cap.events[0]
    assert ev.event_type == StreamEventType.NOTICE
    assert ev.data["detail"].startswith("上下文已达约")
    assert ev.data["level"] == "info"


def test_chat_emitter_notice_becomes_toast_and_not_persisted():
    """普通 NOTICE（无 compact_phase）→ toast 直推队列（前端 toast 通道
    零改动复用）；不进任何积累通道（text/tool_calls/usages 均不受影响）。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000)

    async def go():
        await em.emit_notice("已自动压缩会话历史")

    asyncio.run(go())
    ev = q.get_nowait()
    assert ev == {"type": "toast", "level": "info", "detail": "已自动压缩会话历史"}
    # 纯通知：不污染任何积累状态
    assert em.text_parts == []
    assert em.tool_calls == []
    assert em.usages == []


def test_chat_emitter_compact_notice_becomes_compact_event():
    """带 compact_phase 的 NOTICE（ADR-0056 回合末压缩）→ 专用 compact
    SSE 事件（phase/pre/post）；start 无 post、done 带 post。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000)

    async def go():
        await em.emit_notice(
            "正在压缩会话上下文…", compact_phase="start", pre_tokens=160_000,
        )
        await em.emit_notice(
            "已压缩", compact_phase="done",
            pre_tokens=160_000, post_tokens=25_000,
        )

    asyncio.run(go())
    ev1 = q.get_nowait()
    ev2 = q.get_nowait()
    assert ev1 == {
        "type": "compact", "phase": "start", "detail": "正在压缩会话上下文…",
        "pre_tokens": 160_000,
    }
    assert ev2["type"] == "compact" and ev2["phase"] == "done"
    assert ev2["pre_tokens"] == 160_000 and ev2["post_tokens"] == 25_000
    assert "compact" in KNOWN_EVENT_TYPES


# === 前缀缓存失效标记（cache_miss，仅当轮 SSE，不落库）===


def _drain(q: asyncio.Queue) -> list[dict]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def _emit_usage(em: ChatEventEmitter, **usage) -> None:
    async def go():
        await em.emit_usage(usage)
    asyncio.run(go())


def test_cache_miss_marked_on_cold_first_call():
    """有基线 + 本轮首次调用命中率极低 → 推 cache_miss（reason=expired）。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=50_000)
    # 命中 500 / 48500 ≈ 1.03% < 10% 阈值，且 cache 字段非全零 → expired
    _emit_usage(em, input_tokens=48_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=500)
    events = _drain(q)
    miss = [e for e in events if e["type"] == "cache_miss"]
    assert len(miss) == 1
    assert miss[0]["reason"] == "expired"
    assert miss[0]["cache_read"] == 500
    assert miss[0]["total_input"] == 48_500
    assert miss[0]["baseline_input"] == 50_000
    assert miss[0]["hit_ratio"] == round(500 / 48_500, 4)
    assert "cache_miss" in KNOWN_EVENT_TYPES


def test_cache_miss_not_marked_when_cache_hits():
    """首次调用命中率高 → 不标记。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=50_000)
    _emit_usage(em, input_tokens=2_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=48_000)
    assert not [e for e in _drain(q) if e["type"] == "cache_miss"]


def test_cache_miss_judged_only_on_first_call():
    """只判本轮首次调用：后续调用前缀已含本轮增量，miss 属正常。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=50_000)
    _emit_usage(em, input_tokens=2_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=48_000)
    _emit_usage(em, input_tokens=9_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=0)
    assert not [e for e in _drain(q) if e["type"] == "cache_miss"]


def test_cache_miss_suppressed_when_prefix_changed_by_us():
    """本轮我们自己改过前缀（压缩/回退/技能体注入）→ 抑制标记：
    那类 miss 与厂家 TTL 无关，标记会误导成「缓存过期」。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000,
                          cache_baseline=50_000, prefix_changed=True)
    _emit_usage(em, input_tokens=48_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=0)
    assert not [e for e in _drain(q) if e["type"] == "cache_miss"]


def test_cache_miss_skipped_without_sufficient_baseline():
    """无基线或基线太小（前缀太短，命中与否无统计意义）→ 不判定。"""
    for baseline in (None, 0, 500):
        q: asyncio.Queue = asyncio.Queue()
        em = ChatEventEmitter(q, context_window=200000, cache_baseline=baseline)
        _emit_usage(em, input_tokens=400, output_tokens=10,
                    cache_creation_input_tokens=0, cache_read_input_tokens=0)
        assert not [e for e in _drain(q) if e["type"] == "cache_miss"]


def test_cache_miss_reason_no_cache_field():
    """三项 cache 字段全 0 → 端点可能未实现缓存/代理不透传字段，
    标 no_cache_field（前端不据此断言失效）。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=50_000)
    _emit_usage(em, input_tokens=48_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=0)
    miss = [e for e in _drain(q) if e["type"] == "cache_miss"]
    assert miss and miss[0]["reason"] == "no_cache_field"


def test_cache_miss_expired_when_creation_present():
    """有 cache_creation（写缓存）但零命中 → expired 而非 no_cache_field
    （端点确实上报了缓存字段，只是没命中）。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=50_000)
    _emit_usage(em, input_tokens=40_000, output_tokens=10,
                cache_creation_input_tokens=8_000, cache_read_input_tokens=0)
    miss = [e for e in _drain(q) if e["type"] == "cache_miss"]
    assert miss and miss[0]["reason"] == "expired"
    assert miss[0]["total_input"] == 48_000


def test_cache_miss_not_persisted():
    """标记只走 SSE 队列：不进 usages（落库通道），刷新后消失。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=50_000)
    _emit_usage(em, input_tokens=48_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=0)
    assert len(em.usages) == 1
    assert all(u.get("type") != "cache_miss" for u in em.usages)
