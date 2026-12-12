"""宿主通用会话回合执行器。

统一 Web 主会话与后台会话的 StreamingAgent 装配、执行和事实持久化；不负责
具体产品的 SSE、参考资料策展、员工评分或派活生命周期。
"""
from __future__ import annotations

from typing import Optional

from planify.streaming.runner import StreamingAgent
from planify.streaming.types import StreamingConfig
from planify.streaming.waiter import get_global_waiter

from doclens.web_v2.round_finalizer import persist_round


def base_streaming_config(runtime, **overrides) -> StreamingConfig:
    """宿主共用窗口/token 基线；调用方只传自己的执行策略。"""
    values = {
        "compact_threshold": int(round(runtime.config.planify_context_window * 0.8)),
        "context_window": runtime.config.planify_context_window,
        "max_tokens": runtime.config.planify_max_tokens,
    }
    values.update(overrides)
    return StreamingConfig(**values)


async def run_conversation_turn(
    *, store, session_id: str, message: str, history: list[dict], runtime,
    provider, model: str, tools: list, handlers: dict, emitter,
    config: StreamingConfig, interrupt, system_extra: str = "",
    skills_loader=None, tracer=None, loaded_skill_marker: str = "",
    base_prompt: str = "default", todo_manager=None, bg_manager=None,
    bus=None, fallback_resolver=None, fallback_base_label: str = "",
    images: Optional[list] = None, pending_work_check=None,
):
    """执行并持久化一个回合，返回 ``(StreamingAgent, RoundOutcome)``。

    history 的末尾 user 弹出和 round_start 记录集中在这里，避免两条宿主
    路径在消息重放/持久化细节上漂移。
    """
    if history and history[-1].get("role") == "user":
        tail = history[-1].get("content")
        if isinstance(tail, str) and tail == message:
            history.pop()
        elif (
            isinstance(tail, list) and tail and isinstance(tail[-1], dict)
            and tail[-1].get("type") == "text" and tail[-1].get("text") == message
            and not images
        ):
            # 无图重发旧带图消息：旧行为保留旧条目，避免历史分叉。
            pass
        elif (
            isinstance(tail, list) and tail and isinstance(tail[-1], dict)
            and tail[-1].get("type") == "text" and tail[-1].get("text") == message
            and images
        ):
            history.pop()
    round_start = len(history)
    agent = StreamingAgent(
        client=provider, model=model, tools=tools, tool_handlers=handlers,
        emitter=emitter, config=config,
        waiter=get_global_waiter(), skills_loader=skills_loader,
        logger_instance=runtime.logger, runtime=runtime,
        interrupt_event=interrupt, system_prompt_extra=system_extra,
        tracer=tracer, base_prompt=base_prompt,
        todo_manager=todo_manager, bg_manager=bg_manager, bus=bus,
        fallback_resolver=fallback_resolver, fallback_base_label=fallback_base_label,
        pending_work_check=pending_work_check,
    )
    try:
        await agent.run_stream(history, message, session_id, images=images)
    finally:
        outcome = persist_round(
            store, session_id, history=history, message=message,
            agent=agent, emitter=emitter, round_start=round_start,
            loaded_skill_marker=loaded_skill_marker, interrupt_event=interrupt,
        )
    return agent, outcome
