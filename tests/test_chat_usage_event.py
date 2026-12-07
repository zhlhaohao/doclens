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
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=90_000)
    # 命中 500 / 48500 ≈ 1.03% ≤ 15% 阈值 → expired
    _emit_usage(em, input_tokens=48_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=500)
    events = _drain(q)
    miss = [e for e in events if e["type"] == "cache_miss"]
    assert len(miss) == 1
    assert miss[0]["reason"] == "expired"
    assert miss[0]["cache_read"] == 500
    assert miss[0]["total_input"] == 48_500
    assert miss[0]["baseline_input"] == 90_000
    assert miss[0]["hit_ratio"] == round(500 / 48_500, 4)
    assert "cache_miss" in KNOWN_EVENT_TYPES


def test_cache_miss_marked_on_ten_percent_residual_hit():
    """2026-12-07 实测：GLM 隔 2 天后首次调用仍命中 10.0%（公共前缀片段）
    ——这是真失效。全会话库 442 样本分布：真失效残留命中上界 15.5%，
    下一个大簇 49.5%（>128K 上下文的半命中形态，不是失效）。阈值 15%。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=100_000)
    _emit_usage(em, input_tokens=91_954, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=10_264)
    miss = [e for e in _drain(q) if e["type"] == "cache_miss"]
    assert len(miss) == 1 and miss[0]["reason"] == "expired"


def test_cache_miss_not_marked_on_half_hit_long_context():
    """GLM >128K 上下文的「半命中」形态（实测 50 个样本集中在 49.5–50.0%）
    不是失效，不得标记。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=600000, cache_baseline=440_000)
    _emit_usage(em, input_tokens=220_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=220_000)
    assert not [e for e in _drain(q) if e["type"] == "cache_miss"]


def test_cache_miss_threshold_boundary_inclusive():
    """命中率恰等于阈值 → 标记（≤）；略高于阈值 → 不标。"""
    q1: asyncio.Queue = asyncio.Queue()
    em1 = ChatEventEmitter(q1, context_window=200000, cache_baseline=90_000)
    _emit_usage(em1, input_tokens=8_500, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=1_500)
    assert len([e for e in _drain(q1) if e["type"] == "cache_miss"]) == 1
    q2: asyncio.Queue = asyncio.Queue()
    em2 = ChatEventEmitter(q2, context_window=200000, cache_baseline=90_000)
    _emit_usage(em2, input_tokens=8_400, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=1_600)
    assert not [e for e in _drain(q2) if e["type"] == "cache_miss"]


def test_cache_miss_not_marked_when_cache_hits():
    """首次调用命中率高 → 不标记。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=90_000)
    _emit_usage(em, input_tokens=2_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=48_000)
    assert not [e for e in _drain(q) if e["type"] == "cache_miss"]


def test_cache_miss_judged_only_on_first_call():
    """只判本轮首次调用：后续调用前缀已含本轮增量，miss 属正常。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=90_000)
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
                          cache_baseline=90_000, prefix_changed=True)
    _emit_usage(em, input_tokens=48_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=0)
    assert not [e for e in _drain(q) if e["type"] == "cache_miss"]


def test_cache_miss_skipped_without_sufficient_baseline():
    """无基线或基线 < 8 万不判定（2026-12-07 用户决策）。
    四家真机探针：GLM 短前缀（~3.5K）立即重发仍 0%，DB 里 GLM 95%+ 命中
    全是 8 万+长前缀——短会话一律不判。"""
    for baseline in (None, 0, 3_822, 50_000, 79_999):
        q: asyncio.Queue = asyncio.Queue()
        em = ChatEventEmitter(q, context_window=200000, cache_baseline=baseline)
        _emit_usage(em, input_tokens=48_000, output_tokens=10,
                    cache_creation_input_tokens=0, cache_read_input_tokens=0)
        assert not [e for e in _drain(q) if e["type"] == "cache_miss"], baseline


def test_cache_miss_baseline_boundary_inclusive():
    """基线恰等于 8 万 → 判定；略低 → 不判。"""
    q1: asyncio.Queue = asyncio.Queue()
    em1 = ChatEventEmitter(q1, context_window=200000, cache_baseline=80_000)
    _emit_usage(em1, input_tokens=80_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=0)
    assert len([e for e in _drain(q1) if e["type"] == "cache_miss"]) == 1


def test_cache_miss_zero_hit_is_expired_not_no_cache_field():
    """2026-12-07 实测误判回归：GLM /anthropic 端 creation 恒 0，首次调用
    零命中时 read/creation 全 0——旧实现据此推断「端点未上报缓存字段」，
    但同轮第二次调用立刻命中 98%，证明端点支持缓存。单次调用无法区分
    二者，一律 expired。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=90_000)
    _emit_usage(em, input_tokens=48_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=0)
    miss = [e for e in _drain(q) if e["type"] == "cache_miss"]
    assert len(miss) == 1
    assert miss[0]["reason"] == "expired"
    assert miss[0]["hit_ratio"] == 0.0


def test_cache_miss_expired_when_creation_present():
    """有 cache_creation（写缓存）但零命中 → 同样 expired。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=90_000)
    _emit_usage(em, input_tokens=40_000, output_tokens=10,
                cache_creation_input_tokens=8_000, cache_read_input_tokens=0)
    miss = [e for e in _drain(q) if e["type"] == "cache_miss"]
    assert miss and miss[0]["reason"] == "expired"
    assert miss[0]["total_input"] == 48_000


def test_cache_miss_not_persisted():
    """标记只走 SSE 队列：不进 usages（落库通道），刷新后消失。"""
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=90_000)
    _emit_usage(em, input_tokens=48_000, output_tokens=10,
                cache_creation_input_tokens=0, cache_read_input_tokens=0)
    assert len(em.usages) == 1
    assert all(u.get("type") != "cache_miss" for u in em.usages)


# === 四家 /anthropic 端点真机形态回归（2026-12-07 探针实测）===
#
# 探针：同长 ~3.5K 前缀连发两次，原生 SDK dump 原始 usage。结论：
#   Kimi      第2次 read=3328/3472=95.9%  creation 恒 0
#   DeepSeek  第2次 read=3456/3644=94.8%  creation 恒 0
#   MiniMax   第1次 read=180(冷启动残留)  第2次 read=3644/3655=99.7%  creation 恒 0
#   GLM       第2次 read=0（短前缀异步未生效，长上下文 DB 实测 95%+）
#             且响应**无 cache_creation_input_tokens 键**（归一化补 0）
# 四家无一实现「写缓存」计数——印证 no_cache_field 推断必须移除。
#
# 探针前缀 ~3.5K 低于 CACHE_BASELINE_MIN=8 万，所以探针形态本身**一律不判**
# （基线门槛的第二个作用：短会话不判）。下列用例用等比例放大的形态
# （×25，≈9 万 token）验证各家形态在判定阈值下的走向。


def _vendor_first_call(read: int, input_tokens: int, baseline: int) -> list[dict]:
    q: asyncio.Queue = asyncio.Queue()
    em = ChatEventEmitter(q, context_window=200000, cache_baseline=baseline)
    _emit_usage(em, input_tokens=input_tokens, output_tokens=200,
                cache_creation_input_tokens=0, cache_read_input_tokens=read)
    return [e for e in _drain(q) if e["type"] == "cache_miss"]


def test_vendor_probe_prefix_below_baseline_never_judged():
    """探针原尺寸形态（~3.5K）低于基线 8 万：四家第 1/2 次一律不判——
    包括 GLM 的 read=0（短前缀异步未生效不是 TTL 失效，不标）。"""
    for read, inp, base in ((0, 3822, 3822), (3328, 144, 3472), (3456, 188, 3644),
                            (180, 3475, 3655), (3644, 11, 3655)):
        assert not _vendor_first_call(read=read, input_tokens=inp, baseline=base)


def test_vendor_kimi_deepseek_hit_shape_not_marked():
    """Kimi/DeepSeek 命中形态放大到 9 万（read≈95%，input 仅新增）→ 不标。"""
    assert not _vendor_first_call(read=3328 * 25, input_tokens=144 * 25, baseline=3472 * 25)
    assert not _vendor_first_call(read=3456 * 25, input_tokens=188 * 25, baseline=3644 * 25)


def test_vendor_minimax_cold_start_residual_marked():
    """MiniMax 冷启动残留形态（read=4.9%）放大到 9 万 → 标记（本轮确实
    几乎全价）；命中形态（99.7%）→ 不标。"""
    assert len(_vendor_first_call(read=180 * 25, input_tokens=3475 * 25, baseline=3655 * 25)) == 1
    assert not _vendor_first_call(read=3644 * 25, input_tokens=11 * 25, baseline=3655 * 25)


def test_vendor_glm_zero_hit_long_prefix_marked():
    """GLM 零命中（creation 键缺失 → 归一化 0）放大到 9.5 万 → 标记。
    DB 实测 GLM 长前缀 95%+ 命中，长前缀下零命中即真失效。"""
    assert len(_vendor_first_call(read=0, input_tokens=3822 * 25, baseline=3822 * 25)) == 1


def test_vendor_all_creation_zero_still_expired():
    """四家 creation 恒 0 或键缺失（归一化后都是 0）：零命中一律 expired，
    不再推断 no_cache_field。"""
    for read, inp, base in ((0, 3822, 3822), (0, 3472, 3472), (0, 3644, 3644)):
        miss = _vendor_first_call(read=read, input_tokens=inp * 25, baseline=base * 25)
        assert miss and miss[0]["reason"] == "expired"
