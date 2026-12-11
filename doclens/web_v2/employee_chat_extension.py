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
        # 待接续派活（2026-12-11）：上个回合自然结束不停止派活，这里把仍在运行的
        # 清单注入历史，编排者结合用户这句话决定查进度 / 等待 / 汇报 / 停止。
        prefix.extend(self._pending_prefix(ctx.session_id))
        return TurnContribution(
            tools=employee_tools.tool_definitions(),
            parallel_safe_tools=frozenset({"get_assignment", "wait_assignment"}),
            history_prefix=prefix, active=True, stop_hook=lambda: self._stop(ctx.session_id),
        )

    def bind_handlers(self, ctx: TurnContext, handlers: dict) -> None:
        employee_tools.bind_handlers(handlers, ctx.session_id)

    @staticmethod
    def _stop(session_id: str) -> None:
        """用户主动停止主会话 → 级联停止其派活（保留的安全语义）。"""
        try:
            stopped = employee_service.stop_for_origin(session_id)
            if stopped:
                logger.info("cascade stopped employee assignments for %s: %s", session_id, stopped)
        except Exception as exc:  # noqa: BLE001
            logger.warning("cascade employee stop failed for %s: %s", session_id, exc)

    @staticmethod
    def _pending_prefix(session_id: str) -> list[dict]:
        """仍在运行的派活 → 注入给编排者的提示（用户回来问一句即可接上）。

        只列清单与接续方式，不替编排者做决定：派活是继续等、是停止、是先汇报
        中间产物，由它结合用户这句话判断。查询失败静默（不阻断回合）。
        """
        try:
            pending = employee_service.running_for_origin(session_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("pending assignments lookup failed for %s: %s", session_id, exc)
            return []
        if not pending:
            return []
        lines = ["<pending-assignments>", "本会话有仍在后台运行的派活（上个回合结束时未完成，未停止）："]
        for a in pending:
            lines.append(
                f"- assignment_id={a['assignment_id']} 员工={a.get('employee_name', '')} "
                f"request_id={a.get('request_id', '')} 状态={a['status']} 第 {a.get('iteration', 0)} 轮 "
                f"产物目录={a.get('artifact_dir', '')}"
            )
        lines.append(
            "用户这句话若是在问进度或要结果：先 get_assignment 查最新状态（已结束则核验交付并汇报；"
            "仍运行则按需 wait_assignment）。用户没有提到这些派活时，不要主动替他决定停止或重派。"
        )
        lines.append("</pending-assignments>")
        return [{"role": "user", "content": "\n".join(lines)}]

    async def finish(self, ctx: TurnContext, contribution: TurnContribution) -> list[dict]:
        """编排回合自然结束：**不停止**派活，只提示用户它们仍在后台运行。"""
        import asyncio
        try:
            pending = await asyncio.to_thread(employee_service.finish_origin, ctx.session_id)
            if not pending:
                return []
            names = "、".join(
                f"{a.get('employee_name', '')}（{a['assignment_id']}）" for a in pending
            )
            notice = (
                f"派活仍在后台运行，未被停止：{names}。"
                "稍后回来说一句「进度如何」或「结果出来了吗」即可接上；要停就说「停掉派活」。"
            )
            logger.info("%s: turn ended with %d assignment(s) still running: %s",
                        ctx.session_id, len(pending),
                        [a["assignment_id"] for a in pending])
            if ctx.store is not None:
                ctx.store.append_event(ctx.session_id, "orchestration_notice", {
                    "message": notice, "assignment_ids": [a["assignment_id"] for a in pending],
                    "stopped": False,
                })
            return [{"level": "info", "message": notice}]
        except Exception as exc:  # noqa: BLE001
            logger.warning("finish employee orchestration failed for %s: %s", ctx.session_id, exc)
            return []
