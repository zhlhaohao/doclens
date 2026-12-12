"""数字员工编排对普通主会话的扩展（ADR-0067）。

技能发现、工具贡献、来源归属、级联停止与回合清理都留在本业务模块；通用
聊天 API 只消费 TurnExtension，不识别员工或编排技能。
"""
from __future__ import annotations

import json
import logging
from typing import Callable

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

    def pending_work_check(self, ctx: TurnContext) -> Callable[[], str]:
        """「本回合还有没有没干完的活」——给 runner 的退出护栏用（2026-12-11）。

        规则由用户定：编排者**必须等所有派活有结局才能结束**，与论文编排一致。
        仍有运行中的派活 → 返回非空串（列出来剩什么 + 该调哪个工具），runner 拉回循环；
        没有运行中的 → 返回空，允许结束。

        这是**机制保证**，不靠提示词：技能文档写过「长任务可以结束回合」，
        模型照做了，用户得自己回来问「继续」——等待被转嫁给用户。

        工具名写在这里而不是 planify：框架不得出现宿主业务名（架构红线，
        tests/test_architecture.py 守护）。

        判定只看**本会话发起的**派活（``running_for_origin``），别的会话的不管。
        查询失败返回空（宁可漏拦，不可把回合钉死）。
        """
        session_id = ctx.session_id

        def _check() -> str:
            try:
                pending = employee_service.running_for_origin(session_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("pending work check failed for %s: %s", session_id, exc)
                return ""
            if not pending:
                return ""
            parts = [
                f"{a.get('employee_name', '')}（assignment_id={a['assignment_id']}，"
                f"第 {a.get('iteration', 0)} 轮）"
                for a in pending
            ]
            return (
                "仍在运行的派活：" + "、".join(parts)
                + "。继续用 wait_assignment（传上面的 assignment_id）等待，"
                "完成后用 get_assignment 取结局并核验。"
            )

        return _check

    async def finish(self, ctx: TurnContext, contribution: TurnContribution) -> list[dict]:
        """编排回合结束时的收尾：**不停止**派活，只告知它们仍在运行。

        注意（2026-12-11 晚）：正常情况下走不到「有派活在跑」这一步——
        ``pending_work_check`` 护栏会在模型想结束 时把它拉回循环。能带着运行中
        的派活走到这里的只有几条例外路径：``ask_user_question`` 的确定性终止、
        用户点停止、异常收场、模型坚持终答超过护栏上限。所以这里的提示只陈述
        事实，**不要引导用户「稍后回来问」**——等待是编排者的职责。
        """
        import asyncio
        try:
            pending = await asyncio.to_thread(employee_service.finish_origin, ctx.session_id)
            if not pending:
                return []
            names = "、".join(
                f"{a.get('employee_name', '')}（{a['assignment_id']}）" for a in pending
            )
            notice = f"本回合结束时仍有派活在运行（未被停止）：{names}。"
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
