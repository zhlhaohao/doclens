"""Chat SSE 专用 EventEmitter — 收集流式事件并直推 SSE 队列。

双职责：
1. 积累（tool_calls 配对回填、正文 text_parts）——供 chat.py 完成后的
   参考资料策展与原始轮次落库使用；
2. 运输（emit 即 asyncio.Queue.put_nowait）——与 StreamingAgent 跑在
   同一个 ASGI 事件循环上，事件发生处直接入队，天然保序，
   无需旧版的「生成线程 + _feed 轮询 diff」桥接。

token 不实时推（缓冲到 done 后整体推策展文本）——与旧版一致的
展示取舍：正文要过参考资料策展重写，边流边推会造成内容跳变。

推送的事件字典一律经 ``_chat_events`` 构造函数生成（字段名单一真相源）。

ask_user_question 结构化问答经一等协议 ``emit_ask_questions`` 到达：
questions 为结构化数组直推 SSE "ask" 事件（前端免二次 JSON.parse）。
悬置 ask 的中断唤醒由 waiter.interrupt_session 负责（会话维度索引在
waiter 侧），emitter 不再维护 pending_asks 影子表。
旧 ask_user 形态（旧工具）在 GUI 工具集中已被过滤，正常不会到达这里，
到达时记录告警。
"""

import logging
import time
from typing import Any, Dict, List, Optional

from planify.streaming.types import EventEmitter, StreamEvent, StreamEventType

from ._chat_events import (
    ask_event,
    cache_miss_event,
    compact_event,
    done_event,
    fallback_event,
    interject_ack_event,
    interject_report_event,
    progress_event,
    thinking_event,
    toast_event,
    tool_call_event,
    tool_result_event,
    usage_event,
)

logger = logging.getLogger(__name__)

#: 兜底切换原因码 → 用户可读标签（合成条目 output 用）
_REASON_LABEL = {"quota": "额度耗尽", "transient": "服务暂时不可用"}


class ChatEventEmitter(EventEmitter):
    """收集 + 直推：emit 在事件循环上被 await 调用，put_nowait 安全。

    协议的便捷方法（emit_text/emit_tool_call/emit_tool_result/emit_done/
    emit_error）用 EventEmitter 默认实现（包 StreamEvent 走 self.emit）；
    只保留三个真实定制：emit（积累+直推）、emit_ask_questions（直推
    ask_event）、emit_ask_user（legacy 告警）。
    """

    def __init__(
        self,
        queue: Optional[Any] = None,
        context_window: int = 0,
        *,
        cache_baseline: Optional[int] = None,
        prefix_changed: bool = False,
    ):
        # queue: asyncio.Queue，属主与 emit 调用方同为 ASGI 主 loop
        self.queue = queue
        # 宿主配置注入：usage 事件/落库条目携带，供前端算占用百分比
        self.context_window = context_window
        # 缓存失效判定基线（上一轮末尾总输入 token）与「本轮我们是否自己
        # 改过前缀」标记——两者都由 chat.py 在轮首从会话库读出注入。
        # prefix_changed=True（压缩/回退/技能体注入或改写）时不做判定：
        # 那类 miss 是我们自己打废的，与厂家 TTL 无关，标记会误导。
        self.cache_baseline = cache_baseline
        self.prefix_changed = prefix_changed
        # 判定只对**本轮首次** LLM 调用有意义（后续调用前缀已含本轮增量，
        # miss 属正常），消费后置 True 不再判定。
        self._cache_judged = False
        self.text_parts: list[str] = []
        self.tool_calls: list[dict] = []
        self.done: bool = False
        self.error: Optional[str] = None
        # 本轮全部 token 用量（每次 LLM 调用一条，逐次追加）：落库走全量，
        # 弹窗累计命中率与 trace 文件 / 实时 SSE 同口径（2026-09-17 修正：
        # 此前只留最后一条，工具循环的中间调用进不了累计）；末条即峰值占用
        self.usages: list[dict] = []
        # 插话改道状态（ADR-0048）：runner 消费插话时 begin/end_interjection
        # 包夹 suppress_tools 汇报调用——期间 TEXT 事件不进 text_parts
        # （防污染正文策展文本），改积累到 _interject_text 并一次性经
        # interject_report 推送；合成条目（user_interject）追加进 tool_calls
        # 随回合落库（input.question + output=汇报，回放随 raw_messages
        # 天然一致，展示层按序渲染插话卡）。
        self._interject_active: bool = False
        self._interject_text: list[str] = []
        self._interject_entry: Optional[dict] = None
        # 思考流尾部环形缓冲（2026-12-04）：恢复态（无本地 SSE 流）时前端
        # 经 GET /api/chat/trace 轮询取尾——数字员工派活 emitter 的 queue=None
        # （无 SSE 消费端），不缓冲的话占位只能显示静态「后台继续生成」。
        # ephemeral 滑窗缓冲；全文另存 _thinking_full 随展示层落库。正文首 token 到达前端撤下滑窗。
        self._thinking_buf: list[str] = []
        self._thinking_chars: int = 0
        # 思考内容全文（2026-12-29）：全程累积 thinking_delta，回合结束随
        # message_ai.thinking 落库，专供「思考内容」弹窗查看（不进 LLM 回放/
        # 会话搜索/正文）。与 _thinking_buf（滑窗 4K 尾部）互不干扰。
        self._thinking_full: list[str] = []
        self._thinking_open: bool = False

    #: 思考流尾部缓冲上限（字符）——前端滑窗只展示末尾两行，4K 足够
    THINKING_TAIL_CHARS = 4096

    #: 缓存失效判定阈值（仅当轮 SSE 标记用，不落库）。
    #: - 命中率上限：本轮首次调用的 cache_read 占比**不高于**此值即判失效。
    #:   2026-12-07 按全会话库 442 个轮首样本的分布定 15%：真失效的残留命中
    #:   （GLM 公共前缀片段）上界实测 15.5%，而下一个大簇是 49.5–50.0%
    #:   （上下文 >128K 的「半命中」形态，**不是失效**，不得标记），
    #:   15% 与之留 34 个百分点安全边际。
    CACHE_HIT_RATIO_MAX = 0.15
    #: - 基线下限：上一轮末尾总输入低于此值不判定。四家真机探针
    #:   （2026-12-07）：同长 ~3.5K 前缀立即重发，Kimi/DeepSeek/MiniMax 命中
    #:   95–99.7%，**GLM 仍 0%**（缓存异步生效，短前缀来不及落盘）；DB 里
    #:   GLM 95%+ 命中样本全是 8 万–10 万 token 长前缀。各家最小命中门槛
    #:   不同，取 GLM 实测下限 8 万——短会话一律不判，消除「短前缀 GLM
    #:   被误标为缓存已冷」的已知偏差。
    CACHE_BASELINE_MIN = 80_000

    def _maybe_judge_cache_miss(self, usage_ev: dict) -> None:
        """本轮首次调用的 usage 到达后判定前缀缓存是否失效，失效则推 cache_miss。

        仅当轮 SSE 标记（不落库）：刷新/切会话后消失。判定条件全部满足才推：
        1. 只判本轮**首次** LLM 调用——后续调用前缀已含本轮增量，miss 属正常；
        2. 有基线（上一轮末尾总输入）且 ≥ CACHE_BASELINE_MIN；
        3. 本轮未自己改过前缀（压缩/回退/技能体注入或改写）——那类 miss 与
           厂家 TTL 无关，标记会误导成「缓存过期」；
        4. 首次调用总输入 > 0，且命中率 ≤ CACHE_HIT_RATIO_MAX。

        **不做「端点未上报缓存字段」推断**：曾按 read==0 ∧ creation==0 判为
        no_cache_field，2026-12-07 实测误判——GLM /anthropic 端 creation 恒 0
        （无写缓存计数），首次调用零命中时两字段全 0 与「没字段」形态相同，
        而同轮第二次调用立刻命中 98%，证明端点完全支持缓存。单次调用无法
        区分二者，一律按 expired 标记；reason 字段保留供前端文案分支。
        """
        if self._cache_judged:
            return
        self._cache_judged = True
        baseline = self.cache_baseline
        if not baseline or baseline < self.CACHE_BASELINE_MIN:
            return
        if self.prefix_changed:
            return
        cache_read = int(usage_ev.get("cache_read_input_tokens", 0) or 0)
        creation = int(usage_ev.get("cache_creation_input_tokens", 0) or 0)
        input_tokens = int(usage_ev.get("input_tokens", 0) or 0)
        total = input_tokens + cache_read + creation
        if total <= 0:
            return
        ratio = cache_read / total
        if ratio > self.CACHE_HIT_RATIO_MAX:
            return
        self._push(
            cache_miss_event(
                hit_ratio=ratio,
                cache_read=cache_read,
                total_input=total,
                baseline_input=baseline,
                reason="expired",
            )
        )

    def _push(self, ev: dict) -> None:
        """事件直达 SSE 队列（emit 处同步入队，顺序与发生顺序一致）。"""
        if self.queue is not None:
            self.queue.put_nowait(ev)

    def get_full_text(self) -> str:
        """获取当前累积的全部文本"""
        return "".join(self.text_parts)

    def get_thinking_tail(self) -> str:
        """思考流尾部缓冲全文（GET /api/chat/trace 恢复态快照数据源）。"""
        return "".join(self._thinking_buf)

    def get_thinking_full(self) -> str:
        """本回合全部思考增量的拼接全文（落库 message_ai.thinking 用）。"""
        return "".join(self._thinking_full)

    def get_display_text(self) -> str:
        """获取带工具调用标注的完整显示文本"""
        parts = []
        text = self.get_full_text()
        if text:
            parts.append(text)
        for tc in self.tool_calls:
            name = tc.get("name", "")
            if tc.get("output"):
                output = tc["output"]
                if len(output) > 300:
                    output = output[:300] + "..."
                parts.append(f"\n\n**🔧 {name}**\n```\n{output}\n```")
        return "".join(parts)

    async def emit(self, event: StreamEvent) -> None:
        # 非思考事件（正文/工具调用/工具结果等）打断当前思考段，下一段思考前补空行
        if event.event_type not in (
            StreamEventType.THINKING, StreamEventType.PROGRESS, StreamEventType.HEARTBEAT
        ):
            self._thinking_open = False

        if event.event_type == StreamEventType.TEXT:
            content = event.data.get("content", "")
            if content:
                if self._interject_active:
                    # 插话汇报（ADR-0048）：不进正文 text_parts，旁路积累
                    self._interject_text.append(content)
                else:
                    self.text_parts.append(content)

        elif event.event_type == StreamEventType.TOOL_CALL:
            if event.data.get("is_complete", False):
                call = {
                    "tool_use_id": event.data.get("tool_use_id", ""),
                    "name": event.data.get("name", ""),
                    "input": event.data.get("input", {}),
                    "_t0": time.monotonic(),
                }
                self.tool_calls.append(call)
                # 线格式与 StreamEvent.data 同构（to_sse_dict 等价形态，
                # 经共享构造函数成形）
                self._push(
                    tool_call_event(
                        tool_use_id=call["tool_use_id"],
                        name=call["name"],
                        input_data=call["input"],
                        is_complete=True,
                    )
                )

        elif event.event_type == StreamEventType.TOOL_RESULT:
            tool_use_id = event.data.get("tool_use_id", "")
            name = event.data.get("name", "")
            output = event.data.get("output", "")
            is_error = event.data.get("is_error", False)

            def _fill(tc: dict) -> int:
                duration_ms = int((time.monotonic() - tc.pop("_t0", time.monotonic())) * 1000)
                tc["tool_use_id"] = tool_use_id
                tc["output"] = output
                tc["is_error"] = is_error
                tc["duration_ms"] = duration_ms
                return duration_ms

            # 优先按 tool_use_id 匹配未回填的调用
            matched = False
            for tc in reversed(self.tool_calls):
                if tc.get("tool_use_id") == tool_use_id and tool_use_id and "output" not in tc:
                    duration_ms = _fill(tc)
                    matched = True
                    break
            if not matched:
                # 降级：按 name 匹配未回填的调用
                for tc in reversed(self.tool_calls):
                    if tc.get("name") == name and "output" not in tc:
                        duration_ms = _fill(tc)
                        matched = True
                        break
            if not matched:
                # 没找到对应调用，单独记录
                self.tool_calls.append({
                    "tool_use_id": tool_use_id, "name": name,
                    "output": output, "is_error": is_error,
                })
                duration_ms = None

            self._push(
                tool_result_event(
                    tool_use_id=tool_use_id,
                    name=name,
                    output=output,
                    is_error=is_error,
                    duration_ms=duration_ms,
                )
            )

        elif event.event_type == StreamEventType.DONE:
            self.done = True
            # 对话式提问（ADR-0033）：带 reason 的收尾推给前端（供渲染
            # 「等待回复」状态）；正常完成不推——终端 done 由 chat.py 兜底
            # （见 event_stream 的 saw_done 去重），保证前端只收一个 done。
            reason = event.data.get("reason")
            if reason:
                self._push(done_event(str(reason)))

        elif event.event_type == StreamEventType.ERROR:
            self.error = event.data.get("error", "未知错误")
            self.done = True

        elif event.event_type == StreamEventType.USAGE:
            # 一轮多次调用各发一次，逐条收集全量；SSE 同步直推
            ev = usage_event(event.data, self.context_window)
            self.usages.append({k: v for k, v in ev.items() if k != "type"})
            self._push(ev)
            self._maybe_judge_cache_miss(ev)

        elif event.event_type == StreamEventType.NOTICE:
            # 兜底切换进度（ADR-0061）：带 fallback_phase 的 notice 转专用
            # fallback 事件（前端进时间线）；switched/failed 另落 tool_calls
            # 合成条目 model_switch（随回合落库，回看历史可见）。
            fb_phase = event.data.get("fallback_phase")
            if fb_phase:
                self._handle_fallback_notice(event.data)
            # 压缩进度（ADR-0056 回合末压缩）：带 compact_phase 的 notice 转
            # 专用 compact 事件——前端弹不可关闭模态进度框；不带
            # compact_phase 的普通 notice 仍走 toast。
            elif event.data.get("compact_phase"):
                self._push(
                    compact_event(
                        str(event.data.get("compact_phase", "")),
                        detail=str(event.data.get("detail", "")),
                        pre_tokens=event.data.get("pre_tokens"),
                        post_tokens=event.data.get("post_tokens"),
                    )
                )
            else:
                # 中性通知（如后台任务完成）→ toast 直推；不进任何积累/落库通道
                self._push(
                    toast_event(
                        str(event.data.get("level", "info")),
                        str(event.data.get("detail", "")),
                    )
                )

        elif event.event_type == StreamEventType.THINKING:
            # 思考流增量（2026-10-05）：直推 SSE（前端滑窗展示）+ 全程累积
            # _thinking_full 供落库（思考弹窗）；_thinking_buf 仅留 4K 尾部供滑窗快照
            delta = str(event.data.get("delta", ""))
            if delta:
                if not self._thinking_open and self._thinking_full:
                    delta = "\n\n" + delta
                self._thinking_open = True
                self._thinking_full.append(delta)
                # 尾部缓冲：段列表 + 字符计数，超限从头部丢弃整段；
                # 单段自身超限时截取其尾部（否则 while 永不收敛）
                self._thinking_buf.append(delta)
                self._thinking_chars += len(delta)
                if len(delta) > self.THINKING_TAIL_CHARS:
                    self._thinking_buf = [delta[-self.THINKING_TAIL_CHARS:]]
                    self._thinking_chars = len(self._thinking_buf[0])
                else:
                    while self._thinking_chars > self.THINKING_TAIL_CHARS:
                        dropped = self._thinking_buf.pop(0)
                        self._thinking_chars -= len(dropped)
                self._push(thinking_event(delta))

        elif event.event_type == StreamEventType.PROGRESS:
            # 生成进度心跳（2026-12-07）：长生成期间按时间节流直推 SSE，
            # 纯展示层存活信号——不积累不落库（刷新后消失）。
            # round_*（2026-12-08）整回合累计口径透传，前端占位行优先显示。
            self._push(
                progress_event(
                    tokens=int(event.data.get("tokens", 0) or 0),
                    elapsed_sec=float(event.data.get("elapsed_sec", 0.0) or 0.0),
                    phase=str(event.data.get("phase", "generating") or "generating"),
                    round_tokens=(
                        int(event.data["round_tokens"])
                        if event.data.get("round_tokens") is not None else None
                    ),
                    round_elapsed_sec=(
                        float(event.data["round_elapsed_sec"])
                        if event.data.get("round_elapsed_sec") is not None else None
                    ),
                    model=(
                        str(event.data["model"])
                        if event.data.get("model") else None
                    ),
                    model_label=(
                        str(event.data["model_label"])
                        if event.data.get("model_label") else None
                    ),
                    thinking_depth=(
                        str(event.data["thinking_depth"])
                        if event.data.get("thinking_depth") else None
                    ),
                )
            )

    # ---- EventEmitter 协议定制（其余便捷方法用协议默认实现） ----

    async def emit_ask_questions(
        self,
        request_id: str,
        questions: List[Dict[str, Any]],
    ) -> None:
        """结构化问答（ask_user_question 一等协议）：questions 数组直推。"""
        self._push(ask_event(request_id, questions))

    async def emit_ask_user(
        self,
        request_id: str,
        question: str,
        input_type: str = "text",
        options: Optional[List[Dict[str, str]]] = None,
        default: Optional[str] = None,
    ) -> None:
        # 旧工具形态不应出现在 GUI（工具集已过滤），兜底告警不吞细节。
        # （ask_user_question 已迁一等协议 emit_ask_questions，不再走此通道）
        logger.warning("legacy ask_user not supported in SSE mode: %s", question)

    # ---- 插话通道（ADR-0048）----

    async def begin_interjection(self, question: str) -> None:
        """插话送达（runner 消费插话时调用）：推 interject_ack + 在
        tool_calls 建合成条目（user_interject，output 待汇报回填）。"""
        import time
        import uuid

        tool_use_id = f"interject_{uuid.uuid4().hex[:8]}"
        self._interject_active = True
        self._interject_text = []
        self._interject_entry = {
            "tool_use_id": tool_use_id,
            "name": "user_interject",
            "input": {"question": question},
            "_t0": time.monotonic(),
        }
        self.tool_calls.append(self._interject_entry)
        self._push(interject_ack_event(question, tool_use_id))

    async def end_interjection(self) -> None:
        """插话汇报完成（suppress_tools 调用返回后调用）：一次性推
        interject_report + 回填合成条目 output/duration（随回合落库）。"""
        import time

        if self._interject_entry is None:
            return
        text = "".join(self._interject_text)
        entry = self._interject_entry
        duration_ms = int((time.monotonic() - entry.pop("_t0", time.monotonic())) * 1000)
        entry["output"] = text
        entry["is_error"] = False
        entry["duration_ms"] = duration_ms
        self._push(interject_report_event(entry["tool_use_id"], text))
        self._interject_active = False
        self._interject_entry = None
        self._interject_text = []

    def _handle_fallback_notice(self, data: Dict[str, Any]) -> None:
        """兜底切换 notice（ADR-0061）：推 fallback 事件；落定态落合成条目。

        合成条目 name="model_switch"，input={from,to,reason}，output=可读
        一行；与 user_interject 同构（tool_calls 随回合落库，展示层按序
        渲染）。searching 态只推事件不落条目（进行中状态由前端本地维护，
        落定态到达即替换）。
        """
        import uuid

        phase = str(data.get("fallback_phase", ""))
        from_model = data.get("fallback_from")
        to_model = data.get("fallback_to")
        reason = data.get("fallback_reason")
        report = list(data.get("fallback_report") or [])
        self._push(fallback_event(
            phase, str(data.get("detail", "")),
            from_model=from_model, to_model=to_model, reason=reason, report=report,
        ))
        if phase == "switched":
            self.tool_calls.append({
                "tool_use_id": f"model_switch_{uuid.uuid4().hex[:8]}",
                "name": "model_switch",
                "input": {"from": from_model, "to": to_model, "reason": reason},
                "output": f"{from_model} → {to_model}（{_REASON_LABEL.get(reason, reason or '')}）",
                "is_error": False,
                "duration_ms": None,
            })
        elif phase == "failed":
            lines = [f"{r.get('label', '')}：{r.get('reason', '')}" for r in report]
            self.tool_calls.append({
                "tool_use_id": f"model_switch_{uuid.uuid4().hex[:8]}",
                "name": "model_switch",
                "input": {"from": from_model, "to": None, "reason": reason, "report": report},
                "output": "全部兜底模型不可用" + ("；" + "；".join(lines) if lines else ""),
                "is_error": True,
                "duration_ms": None,
            })
