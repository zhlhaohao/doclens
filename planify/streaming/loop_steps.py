"""主循环拆段步骤 Mixin（自 StreamingAgent.run_stream 拆出，行为保持原样）。

把纯轮询退避、插话消费汇报、循环内 microcompact 与后台/收件箱注入、用户消息
构造与轮次预算熔断拆成独立方法，供 runner.py 的精简主循环顺序调用。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .interjection import interjection_ack_message, interjection_message
from .runner_helpers import (
    _IDENTICAL_ROUNDS_LIMIT,
    _is_pure_poll_round,
    _is_wait_round,
    _poll_backoff_s,
    _round_signature,
)


@dataclass
class ToolBudgetState:
    """工具轮次预算与轮询退避的轮内可变状态（作用域为一次 run_stream）。"""

    tool_rounds: int = 0
    last_round_signature: Optional[tuple] = None
    identical_rounds: int = 0
    saw_pending_bg: bool = False
    consecutive_poll_rounds: int = 0


class StreamLoopStepsMixin:
    """主循环各检查点/注入步骤（方法均通过 self.* 访问 StreamingAgent 状态）。"""

    def _append_user_message(self, messages: List[Dict], user_message: str, images: Optional[List[Dict]]) -> None:
        """追加用户消息（带图时构造 Anthropic 块数组，无图纯字符串）。"""
        if images:
            blocks: List[Dict] = [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": img.get("media_type", "application/octet-stream"), "data": img.get("data", "")},
                }
                for img in images
                if isinstance(img, dict) and img.get("data")
            ]
            blocks.append({"type": "text", "text": user_message})
            messages.append({"role": "user", "content": blocks})
        else:
            messages.append({"role": "user", "content": user_message})

    def _prepare_stream_turn(self, messages: List[Dict], user_message: str, session_id: str, images: Optional[List[Dict]]) -> str:
        """轮首注入复位与首条用户消息入列，返回 system prompt 并记录 round_start_index。"""
        self.fallback_switches = []
        self._fallback_tried = []
        base_label = (self.fallback_base_label or "").strip()
        self._fallback_label = base_label or None
        self._model_display_label = self._model_display_label_init

        self._inject_head_context(messages, session_id)
        self._inject_loaded_skill_bodies(messages, session_id)
        self._append_user_message(messages, user_message, images)
        # 全部注入完成后再追加的本轮消息才计入 raw_messages 切片起点
        self.round_start_index = len(messages) - 1
        return self.get_system_prompt()

    async def _poll_backoff_wait(self, session_id: str, consecutive_poll_rounds: int) -> None:
        """纯轮询退避（P3）：可被中断、插话槽位、后台完成通知提前唤醒。

        禁止在 asyncio.wait_for 参数位直接求值 threading.Event.wait()——参数先于
        调用求值会阻塞事件循环；统一走 run_in_executor（2026-10-10 事故教训）。
        """
        delay = _poll_backoff_s(
            consecutive_poll_rounds,
            self.config.poll_backoff_initial_s,
            self.config.poll_backoff_max_s,
        )
        if delay <= 0:
            return
        self.logger.info(
            "[StreamingAgent] 纯轮询第 %d 轮，退避 %.0fs（防热轮询空转）",
            consecutive_poll_rounds, delay,
        )
        from .interjection import get_interjection_slot, has_interjection_slot

        _slot = (
            get_interjection_slot(session_id)
            if session_id and has_interjection_slot(session_id)
            else None
        )
        loop = asyncio.get_running_loop()
        if _slot is None and self.bg_manager is None:
            if self._interrupt_event is not None:
                await loop.run_in_executor(None, self._interrupt_event.wait, delay)
            else:
                await asyncio.sleep(delay)
            return

        remaining = delay
        while remaining > 0:
            wait_s = min(1.0, remaining)
            remaining -= wait_s
            if self._interrupt_event is not None:
                await loop.run_in_executor(None, self._interrupt_event.wait, wait_s)
            else:
                await asyncio.sleep(wait_s)
            if _slot is not None and _slot.has_pending():
                self.logger.info("[StreamingAgent] 退避被插话提前唤醒")
                break
            if self.bg_manager is not None and self.bg_manager.has_pending_notifications():
                self.logger.info("[StreamingAgent] 退避被后台完成通知提前唤醒")
                break

    async def _consume_interjection_turn(self, session_id: str, messages: List[Dict], system: str) -> bool:
        """消费插话单槽位（ADR-0048）：suppress_tools 汇报 + 追加 user ack。

        返回 True = 已消费并处理完一轮插话（调用方 continue 回循环顶，不计工具轮预算）。
        """
        if not session_id:
            return False
        from .interjection import get_interjection_slot, has_interjection_slot

        if not has_interjection_slot(session_id):
            return False
        interject_text = get_interjection_slot(session_id).take()
        if not interject_text:
            return False

        self.logger.info("[StreamingAgent] 消费插话（suppress_tools 汇报）")
        report_switch = getattr(self.emitter, "begin_interjection", None)
        if report_switch is not None:
            await report_switch(interject_text)
        messages.append({"role": "user", "content": interjection_message(interject_text)})

        report_timeout = getattr(self.config, "interject_report_timeout_s", 120.0)
        try:
            if report_timeout and report_timeout > 0:
                await asyncio.wait_for(
                    self._stream_llm_call(messages, system, suppress_tools=True),
                    timeout=report_timeout,
                )
            else:
                await self._stream_llm_call(messages, system, suppress_tools=True)
        except (asyncio.TimeoutError, TimeoutError):
            self.logger.warning(
                "[StreamingAgent] 插话汇报超过 %.0fs 未完成，放弃本次汇报并继续原任务",
                report_timeout,
            )
            await self._emit_notice_best_effort(
                f"插话汇报超过 {report_timeout:.0f}s 未返回，已跳过（原任务继续）",
                level="error",
            )
        else:
            # 汇报成功：追加 user 确认把末尾从 assistant 翻回 user，防 thinking 端点 prefill 400
            messages.append({"role": "user", "content": interjection_ack_message()})

        report_end = getattr(self.emitter, "end_interjection", None)
        if report_end is not None:
            await report_end()
        return True

    def _run_loop_compact_and_bg(self, messages: List[Dict]) -> None:
        """循环顶 microcompact 门控 + 后台通知 drain + 收件箱注入（仅纯轮内副作用）。"""
        baseline = self._usage_baseline
        estimated = self._estimate_tokens_with_usage(
            messages,
            baseline[0] if baseline else None,
            baseline[1] if baseline else None,
        )
        cleared = self._microcompact(
            messages,
            min_estimated_tokens=int(self.config.compact_threshold * self._microcompact_gate_ratio),
            estimated_tokens=estimated,
        )
        if cleared:
            self.round_cleared_tool_use_ids.extend(cleared)

        if self.bg_manager:
            notifs = self.bg_manager.drain()
            if notifs:
                txt = "\n".join(f"[bg:{n['task_id']}] {n['status']}: {n['result']}" for n in notifs)
                messages.append({"role": "user", "content": f"<background-results>\n{txt}\n</background-results>"})
                self._append_injection_ack(messages, "Noted background results.")

        if self.bus:
            inbox = self.bus.read_inbox("lead")
            if inbox:
                import json

                messages.append({"role": "user", "content": f"<inbox>{json.dumps(inbox, indent=2)}</inbox>"})
                self._append_injection_ack(messages, "Noted inbox messages.")

    async def _handle_tool_budget(
        self,
        messages: List[Dict],
        system: str,
        round_calls: List[Tuple[str, dict, str]],
        st: ToolBudgetState,
        terminal_submission_phase: bool,
    ) -> str:
        """工具轮次兜底三机制（纯轮询免计 / 同参死循环提醒 / 软硬阈值）。

        返回动作码：
        - ``"next"``：继续下一轮（需要追加的提醒已写入 messages）；
        - ``"enter_submission"``：已切到交卷阶段并写入提醒（调用方 continue）；
        - ``"done"``：已完成强制终答与收尾（调用方直接 return 清洗后历史）。
        """
        if not round_calls:
            return "next"

        pure_poll = _is_pure_poll_round(round_calls)
        reminder: Optional[str] = None
        if pure_poll:
            st.saw_pending_bg = True
            st.consecutive_poll_rounds += 1
        else:
            st.consecutive_poll_rounds = 0
            st.tool_rounds += 1
            # 硬阈值：计数轮达限 → 强制终答（或切交卷阶段）
            if (
                not terminal_submission_phase
                and self.config.force_answer_rounds
                and st.tool_rounds >= self.config.force_answer_rounds
            ):
                self.logger.warning(
                    f"[StreamingAgent] 工具轮数达硬阈值 {self.config.force_answer_rounds}，强制终答"
                )
                if self.config.required_terminal_tool:
                    messages.append({
                        "role": "user",
                        "content": self.config.terminal_tool_reminder or (
                            f'<required-submission tool="{self.config.required_terminal_tool}">\n'
                            "调查工具额度已用尽。禁止继续检索；请依据已有证据立即调用指定工具交卷，"
                            "证据不足写入结构化结果，不得用文字总结代替。\n"
                            "</required-submission>"
                        ),
                    })
                    return "enter_submission"
                await self._stream_llm_call(messages, system, suppress_tools=True)
                await self._finalize_round_compaction(messages, self._current_session_id)
                await self.emitter.emit_done(self._current_session_id, None)
                return "done"

            signature = _round_signature(round_calls)
            if _is_wait_round(round_calls):
                st.identical_rounds = 1
                st.last_round_signature = None
            elif signature == st.last_round_signature:
                st.identical_rounds += 1
            else:
                st.identical_rounds = 1
                st.last_round_signature = signature

            if st.identical_rounds >= _IDENTICAL_ROUNDS_LIMIT:
                self.logger.warning(
                    "[StreamingAgent] 连续 %d 轮同参工具调用，注入死循环提醒", st.identical_rounds,
                )
                reminder = (
                    "You have called the exact same tools with identical arguments "
                    f"{st.identical_rounds} times in a row with no progress. This is a loop: "
                    "do NOT repeat the identical call. Change your approach (different "
                    "tool, query, or parameters) or stop calling tools and give your best "
                    "final answer with what you have."
                )
            elif self.config.max_tool_rounds and st.tool_rounds > self.config.max_tool_rounds:
                reminder = (
                    self.config.tool_round_limit_reminder
                    or "You have made many tool calls without converging. Stop calling tools now "
                    "and give your best final answer based on what you have; if the information "
                    "was not found, say so honestly."
                )
                if st.saw_pending_bg:
                    reminder += (
                        " Note: a background task may still be running; waiting is NOT a failure — "
                        "do not claim it failed. But be aware: completion notifications are only "
                        "delivered while your turn is still running — ending the turn means nothing "
                        "will wake you up. If your answer depends on the task, keep polling "
                        "check_background in this turn instead of finishing now."
                    )
        if reminder:
            messages.append({"role": "user", "content": f"<system-reminder>\n{reminder}\n</system-reminder>"})
            self._append_injection_ack(messages, "Understood. I will stop calling tools and answer now.")
        return "next"
