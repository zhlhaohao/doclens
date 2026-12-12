"""宿主会话回合扩展协议。

业务功能通过此协议向普通会话贡献工具与生命周期行为，避免 ``api/chat`` 逐项
import 具体业务。扩展只操作宿主模型，不进入 Planify；默认实现均为 no-op。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional


@dataclass
class ExtensionState:
    extension: "SessionTurnExtension"
    contribution: "TurnContribution"


@dataclass
class TurnContext:
    session_id: Optional[str]
    message: str
    slash_skill: Optional[str]
    history: list[dict]
    store: Any = None
    extension_states: list[ExtensionState] = field(default_factory=list)
    # 本会话进程内已加载技能名（回调，避免把 runtime 对象传进扩展）。
    # 自主 load_skill 后立即可见，早于 skill_context 落库（落库在下一轮回合末）——
    # 扩展激活不能只看持久上下文，否则自主加载路径要晚两轮才生效。
    loaded_skills: Callable[[], set[str]] = lambda: set()


@dataclass
class TurnContribution:
    tools: list[dict] = field(default_factory=list)
    parallel_safe_tools: frozenset[str] = frozenset()
    history_prefix: list[dict] = field(default_factory=list)
    # 请求级停止回调；由 chat.py 与既有中断 hook 生命周期统一登记/注销。
    stop_hook: Optional[Callable[[], None]] = None
    active: bool = False
    # 「本回合还有没有没干完的活」判定（给 runner 的退出护栏用）。多个扩展
    # 都提供时合并：任一返回非空即视为有未完成项（提示用 ; 连接）。
    pending_work_checks: list[Callable[[], str]] = field(default_factory=list)

    def pending_work_check(self) -> str:
        """合并后的判定：首个非空结果即返回（通常只有一个）。"""
        for check in self.pending_work_checks:
            hint = check()
            if hint:
                return hint
        return ""


class SessionTurnExtension:
    """通用扩展接口；宿主业务实现可按需覆写。"""

    def prepare(self, ctx: TurnContext) -> TurnContribution:
        return TurnContribution()

    def bind_handlers(self, ctx: TurnContext, handlers: dict[str, Callable]) -> None:
        return None

    async def finish(self, ctx: TurnContext, contribution: TurnContribution) -> list[dict]:
        """回合结束后的提示事件；不直接操作 SSE 队列或业务数据库。"""
        return []


class CompositeTurnExtension(SessionTurnExtension):
    def __init__(self, extensions: list[SessionTurnExtension]):
        self.extensions = extensions

    def prepare(self, ctx: TurnContext) -> TurnContribution:
        merged = TurnContribution()
        parallel_safe_tools = set()
        ctx.extension_states = []
        for extension in self.extensions:
            state = extension.prepare(ctx)
            ctx.extension_states.append(ExtensionState(extension, state))
            merged.tools.extend(state.tools)
            parallel_safe_tools.update(state.parallel_safe_tools)
            merged.history_prefix.extend(state.history_prefix)
            merged.active = merged.active or state.active
            if state.stop_hook is not None:
                previous = merged.stop_hook
                merged.stop_hook = (
                    state.stop_hook if previous is None
                    else lambda previous=previous, current=state.stop_hook: (previous(), current())
                )
        merged.parallel_safe_tools = frozenset(parallel_safe_tools)
        return merged

    def pending_work_check(self, ctx: TurnContext) -> Callable[[], str]:
        """合并各扩展的「未完成工作」判定；无扩展提供时返回恒空的判定。"""
        checks: list[Callable[[], str]] = []
        for extension in self.extensions:
            provider = getattr(extension, "pending_work_check", None)
            if provider is None:
                continue
            try:
                check = provider(ctx)
            except Exception:  # noqa: BLE001 — 判定器装配失败不影响回合
                continue
            if check is not None:
                checks.append(check)

        def _merged() -> str:
            for check in checks:
                try:
                    hint = check()
                except Exception:  # noqa: BLE001
                    continue
                if hint:
                    return hint
            return ""

        return _merged

    def bind_handlers(self, ctx: TurnContext, handlers: dict[str, Callable]) -> None:
        for item in ctx.extension_states:
            if item.contribution.active:
                item.extension.bind_handlers(ctx, handlers)

    async def finish(self, ctx: TurnContext, contribution: TurnContribution) -> list[dict]:
        events = []
        for item in ctx.extension_states:
            if item.contribution.active:
                events.extend(await item.extension.finish(ctx, item.contribution))
        return events


def build_turn_extensions() -> SessionTurnExtension:
    """宿主扩展注册点。具体业务只在此处登记，聊天主路径不知道业务名称。"""
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension
    return CompositeTurnExtension([EmployeeChatExtension()])
