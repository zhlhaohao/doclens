"""数字员工编排对普通主会话的扩展（ADR-0067）。

技能发现、工具贡献、来源归属、级联停止与回合清理都留在本业务模块；通用
聊天 API 只消费 TurnExtension，不识别员工或编排技能。
"""
from __future__ import annotations

import json
import logging

from doclens.web_v2 import employee_service, employee_tools
from doclens.web_v2.turn_extensions import SessionTurnExtension, TurnContext, TurnContribution

logger = logging.getLogger(__name__)


class EmployeeChatExtension(SessionTurnExtension):
    def prepare(self, ctx: TurnContext) -> TurnContribution:
        if not ctx.session_id:
            return TurnContribution()
        # 激活信号三选一（任一命中）：
        # 1. 本轮斜杠调用（不依赖历史）；
        # 2. 进程内已加载状态——自主 load_skill 后下一轮开头即可见，
        #    早于 skill_context 落库（技能体在下一轮 run_stream 开头才注入，
        #    回合末才持久化），否则自主加载路径要晚两轮才生效；
        # 3. 持久化 skill_context（覆盖进程重启后的恢复：进程内状态已清空）。
        active = (
            employee_service.orchestration_active(ctx.history, ctx.slash_skill or "")
            or employee_service.ORCHESTRATOR_SKILL in (ctx.loaded_skills() or set())
        )
        prefix = []
        if not active and ctx.store is not None:
            for item in ctx.store.get_events(ctx.session_id, "skill_context"):
                try:
                    payload = json.loads(item.payload)
                except (json.JSONDecodeError, TypeError):
                    continue
                if isinstance(payload, dict) and payload.get("name") == employee_service.ORCHESTRATOR_SKILL:
                    content = payload.get("content", "")
                    prefix.append({"role": "user", "content": content})
                    active = True
                    break
        if not active:
            return TurnContribution()
        return TurnContribution(
            tools=employee_tools.tool_definitions(),
            parallel_safe_tools=frozenset({"get_assignment", "wait_assignment"}),
            history_prefix=prefix, active=True, stop_hook=lambda: self._stop(ctx.session_id),
        )

    def bind_handlers(self, ctx: TurnContext, handlers: dict) -> None:
        employee_tools.bind_handlers(handlers, ctx.session_id)

    @staticmethod
    def _stop(session_id: str) -> None:
        try:
            stopped = employee_service.stop_for_origin(session_id)
            if stopped:
                logger.info("cascade stopped employee assignments for %s: %s", session_id, stopped)
        except Exception as exc:  # noqa: BLE001
            logger.warning("cascade employee stop failed for %s: %s", session_id, exc)

    async def finish(self, ctx: TurnContext, contribution: TurnContribution) -> list[dict]:
        import asyncio
        try:
            orphaned = await asyncio.to_thread(employee_service.finish_origin, ctx.session_id)
            if not orphaned:
                return []
            notice = "编排回合结束时仍有派活未完成，已停止：" + "、".join(orphaned)
            logger.warning("%s: %s", ctx.session_id, notice)
            if ctx.store is not None:
                ctx.store.append_event(ctx.session_id, "orchestration_notice", {
                    "message": notice, "assignment_ids": orphaned,
                })
            return [{"level": "warning", "message": notice}]
        except Exception as exc:  # noqa: BLE001
            logger.warning("finish employee orchestration failed for %s: %s", ctx.session_id, exc)
            return []
