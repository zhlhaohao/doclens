#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
流式代理运行器（主循环与流式 LLM 调用；辅助职责拆至同包 Mixin 与 runner_helpers）

基于 LLMProvider 流式接口的代理运行器，支持实时输出推理过程。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import aclosing
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..core.llm.trace import LLMTracer
from ..prompts import BASE_PROMPT_VARIANTS
from ..tools.basic import to_tool_defs
from .emitter import EventEmitter
from .types import (
    FallbackResolver,
    StreamingConfig,
    ToolCallState,
)
from .waiter import GlobalResponseWaiter, get_global_waiter
from ..skills.access_state import (
    reset_current_session_id,
    set_current_session_id,
)
from ..tools.user_interaction import CHAT_ASK_RESULT_PREFIX

from .runner_helpers import (
    CONTEXT_MARKER,
    DIAGRAM_GUIDANCE,
    MODEL_SWITCH_TAG,
    ProgressTicker,
    _IDENTICAL_ROUNDS_LIMIT,
    _PARALLEL_SAFE_TOOLS,
    _POLL_TOOL_NAME,
    _is_pure_poll_round,
    _is_wait_round,
    _poll_backoff_s,
    _refresh_or_insert_context,
    _round_signature,
    fallback_trigger_reason,
    find_named_file,
    is_retryable_llm_error,
    model_switch_message,
)
from .context_injection import ContextInjectionMixin
from .compaction_runner import RoundCompactionMixin
from .tool_executor import ToolExecutionMixin
from .fallback_handler import FallbackSwitchMixin
from .loop_steps import StreamLoopStepsMixin, ToolBudgetState

__all__ = [
    "StreamingAgent", "ProgressTicker", "CONTEXT_MARKER", "DIAGRAM_GUIDANCE",
    "find_named_file", "is_retryable_llm_error", "fallback_trigger_reason",
    "model_switch_message", "MODEL_SWITCH_TAG",
    "_IDENTICAL_ROUNDS_LIMIT", "_PARALLEL_SAFE_TOOLS", "_POLL_TOOL_NAME",
    "_is_pure_poll_round", "_is_wait_round", "_poll_backoff_s",
    "_refresh_or_insert_context", "_round_signature",
]

logger = logging.getLogger(__name__)


class StreamingAgent(ContextInjectionMixin, RoundCompactionMixin, ToolExecutionMixin, FallbackSwitchMixin, StreamLoopStepsMixin):
    """
    流式代理类

    管理流式代理状态和执行循环。
    使用 provider.astream() 实现流式输出（归一化事件，async 客户端不阻塞事件循环）。
    """

    def __init__(
        self,
        client: Any,
        model: str,
        tools: List[Dict],
        tool_handlers: Dict[str, Any],
        emitter: EventEmitter,
        config: Optional[StreamingConfig] = None,
        waiter: Optional[GlobalResponseWaiter] = None,
        todo_manager: Optional[Any] = None,
        bg_manager: Optional[Any] = None,
        bus: Optional[Any] = None,
        skills_loader: Optional[Any] = None,
        logger_instance: Optional[logging.Logger] = None,
        runtime: Optional[Any] = None,
        interrupt_event: Optional[threading.Event] = None,
        system_prompt_extra: Optional[str] = None,
        tracer: Optional[LLMTracer] = None,
        fallback_resolver: Optional[FallbackResolver] = None,
        fallback_base_label: Optional[str] = None,
        model_display_label: Optional[str] = None,
        base_prompt: str = "default",
        scratch_dir: Optional[str] = None,
        pending_work_check: Optional[Callable[[], str]] = None,
    ):
        """
        初始化流式代理。

        Args:
            client: LLM Provider 实例（实际类型为 LLMProvider）
            model: 模型名称
            tools: 工具定义列表
            tool_handlers: 工具处理器字典
            emitter: 事件发射器
            config: 流式配置
            waiter: 用户响应等待器
            todo_manager: Todo 管理器
            bg_manager: 后台管理器
            bus: 消息总线
            skills_loader: 技能加载器
            logger_instance: 日志记录器
            runtime: AgentRuntime 实例
            system_prompt_extra: 宿主应用注入的额外 system prompt 段（可选，
                领域策略如知识库优先由宿主经此注入，planify 自身保持通用）
            tracer: LLM 追踪器（可选，按会话创建；None 即不落盘）
            fallback_resolver: 兜底模型解析器（可选，ADR-0061）。宿主注入的
                「主模型不可用时下一个该用谁」决策方；None = 不做兜底切换
                （CLI/TUI 等未接线宿主行为不变）
            fallback_base_label: 主模型的用户可见名（可选）。兜底切换通知里
                「从谁切走」的标签——与 resolver 给出的候选 label 同口径
                （宿主的预设名），宿主前端据此判定「激活预设是否已换」。
                None 时退回 model 字符串（机制层不知道宿主预设）。
            model_display_label: 主模型的**纯展示名**（可选，2026-12-23）——
                progress 事件 ``model_label`` 的轮首值，供宿主占位行显示
                「正在回答的模型」。与 fallback_base_label 分开：后者服务切换
                通知与「激活预设是否已换」比对，宿主可往里拼 model id；本字段
                只放用户起的名字。None 时事件退回候选 display_name / label / 裸 model id。
            base_prompt: 基础提示词变体（``prompts.BASE_PROMPT_VARIANTS``）。
                ``"default"`` = 现状；``"minimal"`` = 面向无人值守工作代理的
                精简变体（剔除任务管理/技能加载/向人提问引导；头部注入同步
                精简——不注技能清单与全局 AGENTS.md）。未知值回落 default。
            pending_work_check: 「本回合是否还有未完成的工作」判定回调（可选）。
                宿主注入的策略：返回**非空字符串** = 仍有未完成项，串即给模型的
                纠正提示（应说明还剩什么、该继续做什么）；返回空串 / None = 可以结束。
                runner 在模型产出纯文字终答时调用它——非空则把回合拉回循环
                （与 ``bg_manager`` 的退出护栏同构，见退出点）。None = 不检查
                （CLI/TUI 等未接线宿主行为不变）。
            scratch_dir: 临时文件目录（可选，相对工作目录的路径）。指定后
                头部注入的「临时文件」指引指向该目录而非默认的
                ``<数据目录>/tmp/<session_id>/``——供宿主把工作代理的临时
                文件约束在其可写范围内。None = 默认行为。
        """
        self.client = client
        # provider 是 client 的别名（LLMProvider 抽象接口），
        # 所有调用点已迁移到 provider.*。self.client 保留作为兼容字段。
        self.provider = client
        self.model = model
        # 兜底切换（ADR-0061）：resolver 由宿主注入；当前所用模型的用户
        # 可见名（toast / 时间线用），None 时退回 model_id
        self.fallback_resolver = fallback_resolver
        self.fallback_base_label = fallback_base_label
        self._fallback_label: Optional[str] = None
        # 占位行展示名（2026-12-23）：轮首 = 宿主注入的纯展示名，切换后 =
        # 候选 display_name（宿主可选提供）→ 候选 label。与 _fallback_label
        # 分开记账：后者是切换通知口径，宿主可能往里拼 model id。
        # *_init 保留初值供每轮 run_stream 开头复位（CLI/TUI 复用实例）
        self._model_display_label_init = (model_display_label or "").strip() or None
        self._model_display_label = self._model_display_label_init
        # 回合内切换记录：[(from_label, to_label, reason)]——宿主轮末读取
        # 落时间线（planify 不感知存储）
        self.fallback_switches: List[Tuple[str, str, str]] = []
        # 本回合已试过的候选 model_id（resolver 契约：每候选至多一次；
        # runner 负责记账并透传 tried，实现方据此排除）
        self._fallback_tried: List[str] = []
        # 本次调用已流出的正文（中途切换修补用，见 _take_partial_text）
        self._streamed_text: str = ""
        self.tools = tools
        self.tool_handlers = tool_handlers
        self.emitter = emitter
        self.config = config or StreamingConfig()
        self.waiter = waiter or get_global_waiter()
        self.todo_mgr = todo_manager
        self.bg_manager = bg_manager
        self.bus = bus
        self.skills = skills_loader
        self.logger = logger_instance or logger
        self.runtime = runtime
        self._interrupt_event = interrupt_event
        self._system_prompt_extra = system_prompt_extra
        # 基础提示词变体 / 宿主指定的临时目录（ADR-0064 中性扩展；默认不变）
        self.base_prompt = base_prompt if base_prompt in BASE_PROMPT_VARIANTS else "default"
        self.scratch_dir = scratch_dir        # LLM 追踪（调试/缓存命中率观测）：由调用方按会话创建，None 即不落盘
        self.tracer = tracer
        # 未完成工作判定（宿主策略注入）：纯文字终答时仍有未完成项 → 拉回循环
        self.pending_work_check = pending_work_check

        # 本轮消息起点下标（run_stream 内全部头部/尾部注入完成、追加 user
        # query 之后记录）：web 链路落库 raw_messages 时以此切片。
        # 不能用调用方在 run_stream 前捕获的 len(messages)——头部注入
        # （_refresh_or_insert_context 无 marker 时 insert 消息对）会把
        # 既有消息整体后移，旧下标切片会漏进上一轮末尾的消息（孤儿
        # tool_result → OpenAI 兼容后端 400）。
        self.round_start_index: Optional[int] = None

        # 压缩事件打标（宿主轮末读取持久化，planify 不感知存储）：
        # - last_compaction：本轮最后一次 auto compact 的结果，形状
        #   {"messages": [压缩后消息序列], "pre_tokens": 压缩前估算 token}；
        #   同轮多次压缩自然覆盖（前一次已被后一次摘要）。
        # - round_cleared_tool_use_ids：本轮 microcompact 实际清理的
        #   tool_use_id 累积（循环每转幂等，"[cleared]" 长度<100 不重复清理）。
        # 均在 run_stream 开头重置（CLI/TUI 复用实例时防串轮）。
        self.last_compaction: Optional[Dict[str, Any]] = None
        self.round_cleared_tool_use_ids: List[str] = []

        # 工具调用状态追踪
        self._tool_call_states: Dict[int, ToolCallState] = {}

        # 延迟导入压缩模块和提示词构建器（必需组件，导入失败应直接报错）
        from ..context import (
            estimate_tokens,
            estimate_tokens_with_usage,
            microcompact,
            auto_compact,
            aauto_compact,
        )
        from ..context.compact import MICROCOMPACT_GATE_RATIO, summary_input_budget
        from ..prompts import SystemPromptBuilder

        self._estimate_tokens = estimate_tokens
        self._estimate_tokens_with_usage = estimate_tokens_with_usage
        self._summary_input_budget = summary_input_budget
        self._microcompact = microcompact
        self._auto_compact = auto_compact
        # 事件循环上直跑必须用异步压缩（同步 chat 会阻塞整个 loop 数秒~数十秒）
        self._aauto_compact = aauto_compact
        self._microcompact_gate_ratio = MICROCOMPACT_GATE_RATIO
        self._prompt_builder = SystemPromptBuilder()

        # usage-based token 估算基线（借鉴 Claude Code 的
        # tokenCountWithEstimation——其注释标注为 autocompact 阈值判断的
        # canonical 口径）：(total_input, request_messages_len) = 最近一次
        # LLM 调用的实测总输入（input + cache_read + cache_creation，含
        # system prompt 与工具表，真实 tokenizer 计数）及该次请求的
        # messages 长度。此后新增消息按 ÷4 估增量——误差限增量部分而非
        # 全历史，且补上纯 ÷4 不含 system/工具表的盲区。
        # 失效条件：auto_compact 整体替换历史（见压缩分支）；suppress_tools
        # 的终答调用不更新（tools 置空会使 total_input 偏小）。
        self._usage_baseline: Optional[Tuple[int, int]] = None

        # 生成进度回合累计（2026-12-08）：ProgressTicker 按次调用，这里维护
        # 跨调用的累计字符数与回合起点，事件携带 round_tokens / round_elapsed_sec
        # 供宿主占位行显示；run() 每轮重置（CLI/TUI 复用实例时按轮隔离）。
        self._round_progress_chars = 0
        self._round_progress_t0 = time.monotonic()




    async def run_stream(
        self,
        messages: List[Dict],
        user_message: str,
        session_id: str,
        images: Optional[List[Dict]] = None,
    ) -> List[Dict]:
        """
        流式运行代理循环。

        Args:
            messages: 消息历史列表。**注意：就地 mutate**（追加注入消息 /
                user query / assistant 响应 / tool_result），调用方若要保留
                入参原样需自行拷贝。
            user_message: 用户输入消息
            session_id: 会话 ID
            images: 本轮对话图片（可选，ADR-0034）。每项 ``{"data": base64,
                "media_type": str}``；有图时本轮 user 消息构造为 Anthropic
                块数组 ``[image×N, text]``（OpenAI-compat 由 provider 翻译），
                无图时保持纯字符串（既有路径零变化）。

        Returns:
            清理后的消息历史（只保留 user/assistant 文本消息，过滤 tool 链）。
            Web 路径（宿主 chat）丢弃返回值，历史真相在宿主 SQLite。
        """
        # 设置当前 session_id（供工具门禁/load_skill 标记使用）
        ctx_token = set_current_session_id(session_id)
        self._current_session_id = session_id

        # 本轮压缩打标与生成进度累计按轮隔离（CLI/TUI 复用实例防串轮）
        self.last_compaction = None
        self.round_cleared_tool_use_ids = []
        self._round_progress_chars = 0
        self._round_progress_t0 = time.monotonic()

        system = self._prepare_stream_turn(messages, user_message, session_id, images)
        loop_count = 0
        budget_st = ToolBudgetState()
        bg_turn_guard_corrections = 0
        pending_work_corrections = 0
        terminal_submission_phase = False
        terminal_submission_corrections = 0
        terminal_submission_recovered = False
        self.terminal_submission_status: Optional[str] = None
        full_text_output = ""

        try:
            while True:
                loop_count += 1
                self.logger.info(f"[StreamingAgent] 开始循环 #{loop_count}")

                # 1) 纯轮询退避（可被中断/插话/后台完成通知提前唤醒）
                if budget_st.consecutive_poll_rounds > 0:
                    await self._poll_backoff_wait(session_id, budget_st.consecutive_poll_rounds)

                # 2) 中断检查点（工具被中断 hook 杀死后立即退出，不再多烧一轮 LLM）
                if self._interrupt_event and self._interrupt_event.is_set():
                    self.logger.info("[StreamingAgent] 工具执行后检测到中断，结束回合")
                    await self.emitter.emit_done(session_id, None, reason="stopped")
                    return self._cleanup_messages(messages)

                # 3) 插话检查点（只查不建槽位；消费后 suppress_tools 汇报并 continue）
                if await self._consume_interjection_turn(session_id, messages, system):
                    continue

                # 4) 循环顶 microcompact 门控 + 后台通知 / 收件箱注入
                self._run_loop_compact_and_bg(messages)

                # 5) LLM 流式调用（交卷阶段物理只留提交工具）
                if terminal_submission_phase:
                    stop_reason = await self._stream_llm_call(
                        messages, system, suppress_tools=True,
                        force_answer_keep_tools=(self.config.required_terminal_tool,),
                    )
                else:
                    stop_reason = await self._stream_llm_call(messages, system)

                # 6) 结构化交卷契约（required_terminal_tool）
                required_tool = self.config.required_terminal_tool
                if required_tool:
                    terminal_called = (
                        bool(messages and messages[-1].get("role") == "assistant")
                        and any(
                            isinstance(block, dict)
                            and block.get("type") == "tool_use"
                            and block.get("name") == required_tool
                            for block in (messages[-1].get("content") or [])
                        )
                    )
                    if terminal_called:
                        await self._execute_tools(messages)
                        self.terminal_submission_status = (
                            "recovered" if terminal_submission_recovered else "submitted"
                        )
                        await self._finalize_round_compaction(messages, session_id)
                        await self.emitter.emit_done(session_id, reason="submitted")
                        return self._cleanup_messages(messages)
                    if stop_reason != "tool_use":
                        if not terminal_submission_phase:
                            terminal_submission_phase = True
                            terminal_submission_corrections = 0
                            terminal_submission_recovered = True
                            self.logger.warning(
                                "[StreamingAgent] 未调用 %s，进入独立交卷阶段", required_tool,
                            )
                        elif terminal_submission_corrections < 1:
                            terminal_submission_corrections += 1
                        else:
                            self.logger.error(
                                "[StreamingAgent] 独立交卷阶段仍未调用 %s，按协议失败结束",
                                required_tool,
                            )
                            self.terminal_submission_status = "failed"
                            await self._finalize_round_compaction(messages, session_id)
                            await self.emitter.emit_done(session_id, reason="submission_failed")
                            return self._cleanup_messages(messages)
                        messages.append({
                            "role": "user",
                            "content": self.config.terminal_tool_reminder or (
                                f'<required-submission tool="{required_tool}">\n'
                                "调查阶段已结束，禁止继续检索或用文字总结代替提交。"
                                "请仅依据已经获得的证据，立即调用指定工具提交结构化结果。"
                                "证据不足应写入结果的问题/检查项，不得因此拒绝提交。\n"
                                "</required-submission>"
                            ),
                        })
                        continue

                # 7) 非 tool_use：退出护栏（后台运行 1 次 / 宿主未完成工作最多 50 次）→ 回合末压缩 → done
                if stop_reason != "tool_use":
                    if (
                        self.bg_manager is not None
                        and self.bg_manager.has_running_tasks()
                        and bg_turn_guard_corrections < 1
                    ):
                        bg_turn_guard_corrections += 1
                        self.logger.warning(
                            "[StreamingAgent] 退出护栏：后台任务仍在跑，"
                            "纯文字终答被拉回循环（第 %d 次纠正）",
                            bg_turn_guard_corrections,
                        )
                        messages.append({
                            "role": "user",
                            "content": (
                                "<background-guard>\n"
                                "A background task is still running, but ending your turn now "
                                "means NO completion notification will ever reach you — results "
                                "sit unseen until the user's next message. If your task depends "
                                "on the background result, continue polling with check_background "
                                "in this turn (backoff is automatic). Only finish now if you truly "
                                "no longer need the result — in that case say so explicitly in "
                                "your answer.\n"
                                "</background-guard>"
                            ),
                        })
                        continue

                    if self.pending_work_check is not None and pending_work_corrections < 50:
                        pending_hint = self._eval_pending_work_check()
                        if pending_hint:
                            pending_work_corrections += 1
                            self.logger.warning(
                                "[StreamingAgent] 未完成工作护栏：%s（第 %d 次拉回）",
                                pending_hint, pending_work_corrections,
                            )
                            messages.append({
                                "role": "user",
                                "content": (
                                    "<pending-work-guard>\n"
                                    "本回合发起的工作尚未全部完成，现在结束等于把等待转嫁给用户。"
                                    "请继续等待并核验结果，不要输出最终回答。\n"
                                    f"未完成项：{pending_hint}\n"
                                    "按未完成项的说明继续调用对应的等待 / 查询工具，直到拿到完成状态。\n"
                                    "</pending-work-guard>"
                                ),
                            })
                            continue

                    # 回合末自动压缩（ADR-0056）：终答流完后、emit_done 前执行
                    await self._finalize_round_compaction(messages, session_id)
                    summary = full_text_output[:500] if full_text_output else None
                    await self.emitter.emit_done(session_id, summary)
                    self.logger.info(f"[StreamingAgent] 循环结束: stop_reason={stop_reason}")
                    return self._cleanup_messages(messages)

                # 8) 工具执行 + 对话式提问降级（ADR-0033）+ 轮次预算熔断
                round_calls = await self._execute_tools(messages)
                if round_calls and any(
                    output.startswith(CHAT_ASK_RESULT_PREFIX)
                    for _name, _input, output in round_calls
                ):
                    self.logger.info("[StreamingAgent] 对话式提问送达，回合终止（等待用户下一条消息）")
                    await self._finalize_round_compaction(messages, session_id)
                    await self.emitter.emit_done(session_id, reason="waiting_user")
                    return self._cleanup_messages(messages)

                action = await self._handle_tool_budget(
                    messages, system, round_calls or [],
                    budget_st, terminal_submission_phase,
                )
                if action == "enter_submission":
                    terminal_submission_phase = True
                    terminal_submission_corrections = 0
                    continue
                if action == "done":
                    return self._cleanup_messages(messages)

        except Exception as e:
            self.logger.exception(f"[StreamingAgent] 运行异常: {e}")
            # 上游瞬时故障脱敏：技术细节只进日志，用户可见文案用友好句
            await self.emitter.emit_error(self._round_error_text(e), code="AGENT_ERROR")
            return self._cleanup_messages(messages)
        finally:
            reset_current_session_id(ctx_token)

    async def _astream_once(
        self,
        *,
        messages: List[Dict],
        system: str,
        tool_defs: list,
        assistant_content: List[Any],
        block_text_parts: Dict[int, List[str]],
        block_tool_states: Dict[int, ToolCallState],
        call_usage: Dict[str, int],
    ) -> Tuple[str, str]:
        """单次流式调用（_stream_llm_call 的流循环体，2026-11-01 拆出）。

        拆出动机：外层对瞬时 429/5xx 做退避重试（首字节前安全窗口），
        本方法保持单次语义——事件消费、发射与收集逻辑不变。收集器由
        调用方传入（重试时外层 clear 后重用同一批容器）。

        Returns:
            (stop_reason, current_text)：本次调用的停止原因与累计正文。
        """
        cur_stop_reason = "end_turn"
        cur_text = ""
        self._streamed_text = ""
        # 生成进度心跳（2026-12-07）：长思考/长生成期间按时间节流发 progress，
        # 避免「十几分钟无任何事件 → 用户误判系统挂起」。估算 token 数 =
        # 已收 text/thinking/tool 参数增量长度 ÷4（ASCII 口径，与 estimate_tokens
        # 同量级）；真实 output_tokens 在调用结束才由 usage 给出。
        # 回合累计基线（2026-12-08）：带上此前调用累计字符数与回合起点，事件
        # 额外携带 round_tokens / round_elapsed_sec，宿主展示不复位。
        # 可见名：切过兜底 = 候选 display_name（纯预设名）/ label；未切 = 宿主
        # 注入的 model_display_label；都无则 None，事件只带裸 model id。
        progress_ticker = ProgressTicker(
            self.emitter,
            interval=3.0,
            round_chars_base=self._round_progress_chars,
            round_t0=self._round_progress_t0,
            model=self.model,
            model_label=self._model_display_label,
            thinking_depth=getattr(self.provider, "thinking_depth", None),
        )
        # 调用结束把本次字符数并入回合基线（2026-12-08）：下次调用的 ticker
        # 在此基础上累计，事件里的 round_tokens 不在工具轮之间归零。finally：
        # 中断 / 半途失败也计入用户已看到的部分——纯展示信号，不计代价。
        try:
            async with aclosing(
                self.provider.astream(
                    messages=messages,
                    system=system,
                    tools=tool_defs,
                    max_tokens=self.config.max_tokens,
                    tracer=self.tracer,
                )
            ) as stream:
                async for event in stream:
                    # 检查中断
                    if self._interrupt_event and self._interrupt_event.is_set():
                        self.logger.info("[StreamingAgent] 流式调用被中断")
                        break

                    event_type = event.type

                    if event.usage:
                        for k, v in event.usage.items():
                            if v and v > call_usage.get(k, 0):
                                call_usage[k] = v

                    if event_type == "content_block_start":
                        index = event.block_index
                        if index is None:
                            continue
                        block_type = event.block_type
                        if block_type == "text":
                            block_text_parts.setdefault(index, [])
                        elif block_type == "tool_use":
                            # 工具调用开始
                            self._tool_call_states[index] = ToolCallState(
                                tool_use_id=event.tool_use_id or "",
                                name=event.tool_name or "",
                            )
                            block_tool_states[index] = self._tool_call_states[index]
                            # 发射工具调用开始事件（直接 await：emit 是轻操作且天然保序）
                            await self.emitter.emit_tool_call(
                                tool_use_id=event.tool_use_id or "",
                                name=event.tool_name or "",
                                input_data={},
                                is_complete=False,
                            )

                    elif event_type == "content_block_delta":
                        index = event.block_index
                        if index is None:
                            continue
                        if event.text_delta:
                            text = event.text_delta
                            cur_text += text
                            self._streamed_text += text
                            block_text_parts.setdefault(index, []).append(text)
                            # 发射文本事件
                            await self.emitter.emit_text(text, is_end=False)
                            await progress_ticker.feed(len(text))
                        elif event.thinking_delta:
                            # 思考流增量（2026-10-05）：getattr 防御鸭子类型 emitter
                            # （旧宿主未实现 emit_thinking 时静默跳过，协议默认
                            # 实现只惠及显式继承 EventEmitter 的实现类）
                            emit_thinking = getattr(self.emitter, "emit_thinking", None)
                            if emit_thinking is not None:
                                await emit_thinking(event.thinking_delta)
                            await progress_ticker.feed(len(event.thinking_delta), phase="thinking")
                        elif event.input_json_delta:
                            # 工具参数增量
                            if index in self._tool_call_states:
                                state = self._tool_call_states[index]
                                state.append_chunk(event.input_json_delta)
                            await progress_ticker.feed(len(event.input_json_delta))

                    elif event_type == "content_block_stop":
                        index = event.block_index
                        if index is None:
                            continue
                        if index in block_tool_states:
                            # 工具调用完成
                            state = block_tool_states[index]
                            complete_input = state.get_complete_input()

                            # 发射工具调用完成事件
                            await self.emitter.emit_tool_call(
                                tool_use_id=state.tool_use_id,
                                name=state.name,
                                input_data=complete_input,
                                is_complete=True,
                            )
                            assistant_content.append({
                                "type": "tool_use",
                                "id": state.tool_use_id,
                                "name": state.name,
                                "input": complete_input,
                            })
                        elif index in block_text_parts:
                            # 文本块完成
                            text = "".join(block_text_parts[index])
                            if text:
                                assistant_content.append({
                                    "type": "text",
                                    "text": text,
                                })

                    elif event_type == "message_delta":
                        # 消息级别更新
                        if event.stop_reason:
                            cur_stop_reason = event.stop_reason

                    elif event_type == "message_stop":
                        # 消息结束
                        break
        finally:
            self._round_progress_chars += progress_ticker.chars
        return cur_stop_reason, cur_text


    async def _stream_llm_call(
        self,
        messages: List[Dict],
        system: str,
        suppress_tools: bool = False,
        force_answer_keep_tools: Optional[tuple] = None,
    ) -> str:
        """
        执行流式 LLM 调用。

        使用 LLMProvider.astream() 归一化事件接口（async 迭代）。

        Args:
            messages: 消息历史
            system: 系统提示词
            suppress_tools: True 时置空工具定义（强制文本作答，硬阈值终答用）

        Returns:
            停止原因
        """
        # 重置工具调用状态
        self._tool_call_states.clear()

        # 用于收集完整响应
        assistant_content: List[Any] = []
        current_text = ""
        stop_reason = "end_turn"

        # 累积每个 block 的状态（按 block_index）
        block_text_parts: Dict[int, List[str]] = {}
        block_tool_states: Dict[int, ToolCallState] = {}
        # token 用量（缓存命中率观测）：message_start 带输入/缓存字段，
        # message_delta 带 output_tokens；同键取最大（字段单调不减，避免
        # message_delta 的 0 值覆盖 message_start 的缓存计数）
        call_usage: Dict[str, int] = {}

        self.logger.debug(f"[StreamingAgent] 开始流式调用, 消息数: {len(messages)}")

        # 记录完整的请求内容（确保 JSON 合法且完整）
        self._log_request_payload(messages, system)

        # 把工具定义转换为 Tool dataclass（suppress_tools 时置空强制文本作答）；
        # 描述占位符（如超时秒数）在转换时现值替换（热生效）。
        # suppress_tools 时仍可按 force_answer_keep_tools 保留「提交结果」类工具。
        if suppress_tools:
            keep = set(
                self.config.force_answer_keep_tools or ()
                if force_answer_keep_tools is None else force_answer_keep_tools
            )
            kept = [t for t in self.tools if t.get("name") in keep] if keep else []
            tool_defs = to_tool_defs(kept)
        else:
            tool_defs = to_tool_defs(self.tools)

        # 本次请求的输入 messages 长度（usage 基线锚点）：astream 拿到的
        # 输入就是此刻的 messages 全量，usage 的 input 类字段精确覆盖它
        request_len = len(messages)

        # 模型级外循环（ADR-0061 兜底切换）：每次切换到新模型重新进入；
        # 未注入 resolver 时最多只跑一轮，行为与旧版完全一致。
        while True:
            # 瞬时 429/5xx 退避重试（2026-11-01 P2）：SDK 内建 2 次重试耗尽后
            # 整轮对话报废（debug_20261027.log：tools=68 的长任务在循环 #66
            # 撞 "engine is currently overloaded"，68 轮成果全丢）。与子代理
            # _chat_with_retry 同构：仅重试 retryable 异常（429/网络），指数
            # 退避，最多 _RETRY_MAX_ATTEMPTS 次。
            # 安全边界：**仅在未发射任何字节时重试**——emit_text 已把增量推给
            # 用户，重试会造成正文重复；一旦有发射（或已收到任何事件），维持
            # 原语义上抛。首字节前静默期正是 429 的发生位置（请求被网关拒绝，
            # 尚无流事件），重试覆盖面与事故形态吻合。
            max_attempts = 4
            base_delay = 3.0
            switch_reason: Optional[str] = None
            last_error: Optional[BaseException] = None
            # 「未识别错误」最后机会（2026-12-07）：既不可重试、也不在已知
            # 不可重试清单的上游错误（如 GLM 偶发 400 api_error）额外给
            # 一次机会。与瞬时退避互斥：重试计数与上限各算各的。
            from ..core.llm.retry_policy import is_unclassified_llm_error
            unclassified_attempted = False
            for attempt in range(1, max_attempts + 1):
                try:
                    stop_reason, current_text = await self._astream_once(
                        messages=messages,
                        system=system,
                        tool_defs=tool_defs,
                        assistant_content=assistant_content,
                        block_text_parts=block_text_parts,
                        block_tool_states=block_tool_states,
                        call_usage=call_usage,
                    )
                    break
                except Exception as e:
                    emitted = bool(current_text or assistant_content)
                    retryable = is_retryable_llm_error(e)
                    if (
                        not retryable
                        and not unclassified_attempted
                        and not emitted
                        and not (self._interrupt_event and self._interrupt_event.is_set())
                        and is_unclassified_llm_error(e)
                    ):
                        unclassified_attempted = True
                        self.logger.warning(
                            "[StreamingAgent] LLM 调用未识别错误（%s），最后机会重试 1 次: %s",
                            type(e).__name__, e,
                        )
                        assistant_content.clear()
                        block_text_parts.clear()
                        block_tool_states.clear()
                        self._tool_call_states.clear()
                        await asyncio.sleep(base_delay)
                        continue

                    if (
                        retryable
                        and attempt < max_attempts
                        and not emitted
                        and not (self._interrupt_event and self._interrupt_event.is_set())
                    ):
                        delay = min(base_delay * (2 ** (attempt - 1)), 30.0)
                        self.logger.warning(
                            "[StreamingAgent] LLM 调用可重试失败（%s），"
                            "%.1fs 后重试（attempt=%d/%d）: %s",
                            type(e).__name__, delay, attempt, max_attempts, e,
                        )
                        # 重试前清空半途状态（call_usage 的 dict 在外层持引用，
                        # 由成功轮覆盖；此处只清块级收集器）
                        assistant_content.clear()
                        block_text_parts.clear()
                        block_tool_states.clear()
                        self._tool_call_states.clear()
                        await asyncio.sleep(delay)
                        continue

                    # 放弃重试：判定是否值得兜底切换（ADR-0061）
                    interrupted = bool(
                        self._interrupt_event and self._interrupt_event.is_set()
                    )
                    reason = None if interrupted else fallback_trigger_reason(e)
                    if reason and self.fallback_resolver is not None:
                        switch_reason = reason
                        last_error = e
                        break
                    if retryable:
                        self.logger.error(
                            "[StreamingAgent] LLM 调用重试耗尽/不可安全重试"
                            "（attempt=%d/%d, 已发射字节=%s）: %s",
                            attempt, max_attempts, bool(emitted), e,
                        )
                    self.logger.exception(f"[StreamingAgent] LLM 调用异常: {e}")
                    raise

            if switch_reason is None:
                break  # 成功 break 出重试循环，或已 raise

            # === 兜底切换：问 resolver 要下一个候选 ===
            switched = await self._try_fallback_switch(
                messages=messages,
                reason=switch_reason,
                emitted=bool(current_text or assistant_content),
                error=last_error,
            )
            if not switched:
                # 无可用候选：按原错误收场（resolver 已发 failed 通知）
                self.logger.exception(
                    f"[StreamingAgent] 兜底切换无可用候选，按原错误收场: {last_error}"
                )
                raise last_error  # type: ignore[misc]

            # 切换成功：清空本次半途状态，用新模型重发同一请求
            assistant_content.clear()
            block_text_parts.clear()
            block_tool_states.clear()
            self._tool_call_states.clear()
            current_text = ""
            call_usage.clear()
            request_len = len(messages)  # 中途切换可能追加了两条消息
            continue

        # suppress_tools 下模型违规返回 tool_use（2026-11-02 实测 Kimi 端
        # bug：tools=[] 时仍下发 tool_use block，id 形如 "check_background:1119"，
        # stop_reason=tool_use）——就地剥除。tools=[] 时这些 block 物理上不可能
        # 被执行；留着会 append 到 messages 末尾成孤儿 tool_use（无配对
        # tool_result），插话分支 continue 跳过 _execute_tools 后，下一轮
        # 请求带孤儿 tool_use → 网关 400 整轮报废。
        if suppress_tools and not tool_defs and assistant_content:
            dropped = sum(
                1 for b in assistant_content
                if isinstance(b, dict) and b.get("type") == "tool_use"
            )
            if dropped:
                self.logger.warning(
                    "[StreamingAgent] suppress_tools 下模型违规返回 %d 个 "
                    "tool_use block，已剥除（Kimi 等端点 tools=[] 仍下发 "
                    "tool_calls 的协议偏差兜底）",
                    dropped,
                )
                # 就地过滤（不 rebind）：本列表与 _astream_once 共享引用，
                # 重绑定会让将来"再次写入"的修改路径漏改
                assistant_content[:] = [
                    b for b in assistant_content
                    if not (isinstance(b, dict) and b.get("type") == "tool_use")
                ]
                # stop_reason 同步改写：调用方（插话 continue / 硬阈值终答）
                # 均不消费 tool_use，留着会让后续分支按「需执行工具」误判
                if stop_reason == "tool_use":
                    stop_reason = "end_turn"

        # 添加助手响应到消息历史
        messages.append({"role": "assistant", "content": assistant_content})

        # token 用量日志：前缀缓存命中率观测（cache_read / 总输入）
        if call_usage:
            cache_read = call_usage.get("cache_read_input_tokens", 0)
            total_in = (
                call_usage.get("input_tokens", 0)
                + cache_read
                + call_usage.get("cache_creation_input_tokens", 0)
            )
            hit_pct = cache_read * 100 // total_in if total_in else 0
            self.logger.info(
                f"[StreamingAgent] usage: input={call_usage.get('input_tokens', 0)} "
                f"cache_read={cache_read} "
                f"cache_creation={call_usage.get('cache_creation_input_tokens', 0)} "
                f"output={call_usage.get('output_tokens', 0)} "
                f"(前缀命中率 {hit_pct}%)"
            )
            # usage-based 压缩估算基线（见 __init__ 注释）：实测总输入覆盖
            # 本次请求全部输入（含 system prompt 与工具表），后续新增消息
            # 只需 ÷4 估增量。suppress_tools 的终答调用不更新——tools 置空
            # 会使 total_in 偏小，污染正常调用的基线
            if not suppress_tools and total_in > 0:
                self._usage_baseline = (total_in, request_len)
            # 透传给宿主（2026-09-17：GUI 会话信息弹窗展示上下文占用）；
            # 一轮工具链多次调用各发一次，最后一次即该轮峰值占用
            await self.emitter.emit_usage(call_usage)

        # 发射文本结束事件（如果有文本）
        if current_text:
            await self.emitter.emit_text("", is_end=True)

        self.logger.info(f"[StreamingAgent] LLM 调用完成: stop_reason={stop_reason}")
        return stop_reason
