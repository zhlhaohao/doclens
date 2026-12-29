"""数字员工模型与单回合执行层：provider/预设解析、跟随主会话、额度兜底、单回合落库。

（自 employee_runner 拆分）
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from doclens.web_v2.fallback_resolver import QuotaFallbackResolver

logger = logging.getLogger(__name__)

def make_provider(preset: dict, thinking_depth: str):
    from planify.core.llm import create_provider

    return create_provider({
        "protocol": preset.get("protocol") or "",
        "base_url": preset.get("base_url") or "",
        "model_id": preset.get("model_id") or "",
        "api_key": preset.get("api_key") or "",
        "thinking_depth": thinking_depth or "auto",
    })


def preset_or_none(preset_id: Optional[str]) -> Optional[dict]:
    if not preset_id:
        return None
    from doclens.web_v2 import presets_store

    try:
        return presets_store.get_preset_raw(preset_id) or None
    except Exception:  # noqa: BLE001
        return None


def active_preset() -> Optional[dict]:
    """主会话当前生效的模型预设（员工 ``model_preset_id`` 为空时跟随它）。

    解析顺序：
    1. ``CORTEX_ACTIVE_LLM_PRESET`` 物化的是**预设名**，按名在全部 LLM 预设里反查；
    2. 按名查不到（预设被改名 / 删除）→ 用 runtime 的实际连接配置合成一个临时预设，
       保证技能仍能派活——跟随语义是「用主会话正在用的模型」，不是「找得到同名预设」。

    返回的预设结构与 ``presets_store.get_preset_raw`` 同形（id / name / model_id /
    base_url / protocol / api_key），可直接喂 :func:`_make_provider` 与兜底解析器。
    """
    from doclens.web_v2 import presets_store

    name = ""
    try:
        from doclens.web_v2.deps import get_config

        name = str(getattr(get_config(), "active_llm_preset", "") or "").strip()
    except Exception:  # noqa: BLE001 — deps 未初始化（测试 / 早期启动）
        name = ""
    if name:
        try:
            for p in presets_store.list_presets("llm"):
                if str(p.get("name") or "").strip().lower() == name.lower():
                    raw = presets_store.get_preset_raw(p["id"])
                    if raw:
                        return raw
        except Exception as e:  # noqa: BLE001
            logger.warning("按名解析主会话预设失败（%s）: %s", name, e)
    try:
        from doclens.web_v2.deps import get_agent

        rc = get_agent().runtime.config
        model_id = getattr(rc, "model_id", "") or ""
        if not model_id:
            return None
        return {
            "id": "", "kind": "llm", "name": name or "主会话模型",
            "model_id": model_id,
            "base_url": getattr(rc, "base_url", "") or "",
            "protocol": getattr(rc, "protocol", "") or "",
            "api_key": getattr(rc, "api_key", "") or "",
        }
    except Exception as e:  # noqa: BLE001
        logger.warning("按 runtime 配置合成主会话预设失败: %s", e)
        return None


def work_preset_for(cfg: dict) -> tuple[Optional[dict], bool]:
    """员工的工作预设与实际来源。

    返回 ``(preset, follows_main)``。``model_preset_id`` 为空 = **跟随主会话**
    当前激活的模型（2026-12-11 用户决策）——员工不必各自绑定预设，主会话换模型时
    员工一并跟随。非空则仍按 id 解析，查不到返回 ``(None, False)``（配置错误）。
    """
    pid = str(cfg.get("model_preset_id") or "").strip()
    if not pid:
        return active_preset(), True
    return preset_or_none(pid), False


class EmployeeFallback(QuotaFallbackResolver):
    """员工侧的兜底解析器：额外记住「切换到了哪个预设」。

    base 类只返回 ``FallbackCandidate``（provider / model_id / label），
    但员工下一个回合要用**新预设的 base_url / api_key** 重建解析器
    （否则每回合都从额度已耗尽的旧模型重新撞一次）。``_make_provider``
    是 base 类指定的候选构造点，在这里顺手记下 entry.preset。
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.chosen_provider: Any = None
        self.chosen_preset: Optional[dict] = None
        self.chosen_label: str = ""

    def _make_provider(self, entry) -> Any:  # type: ignore[override]
        provider = super()._make_provider(entry)
        if provider is not None:
            self.chosen_provider = provider
            self.chosen_preset = entry.preset
            self.chosen_label = entry.label
        return provider


def employee_fallback(preset: Optional[dict], depth: str) -> tuple[Any, str]:
    """按员工预设构造兜底解析器；未配置兜底清单时返回 ``(None, "")``。

    阈值与主会话同源（``fallback_window_used_pct`` / ``fallback_balance_min``）；
    ``current_preset_name`` 用预设名——base 类按名反查 id 后跳过当前预设与
    同账号候选（额度按 key 计，同 key 换模型照样被拒）。
    """
    if not preset:
        return None, ""
    from doclens.web_v2.deps import get_config
    from doclens.web_v2.fallback_resolver import preset_label

    try:
        cfg = get_config()
        resolver = EmployeeFallback(
            current_model_id=preset.get("model_id") or "",
            current_base_url=preset.get("base_url") or "",
            # 员工工作回合按文本处理；带图派活不在当前范围内
            require_vision=False,
            window_pct=getattr(cfg, "fallback_window_used_pct", 80),
            balance_min=getattr(cfg, "fallback_balance_min", 10.0),
            thinking_depth=depth or "auto",
            current_preset_name=preset.get("name") or "",
        )
    except Exception as e:  # noqa: BLE001 — 兜底构造失败不得阻断派活
        logger.warning("员工兜底解析器构造失败，按无兜底继续: %s", e)
        return None, ""
    if not resolver.enabled:
        return None, ""
    return resolver, preset_label(preset)

async def run_turn(store, session_id: str, message: str, *, runtime, workdir: Path, provider,
                    model: str, tools: list, handlers: dict, skills_loader, system_extra: str,
                    interrupt, tracer, max_tool_rounds: int,
                    keep_tools_on_force: tuple = (), required_terminal_tool: str = "",
                    terminal_tool_reminder: str = "",
                    fallback_resolver=None, fallback_base_label: str = "") -> Any:
    """跑一个回合（工作或评审通用）并落库。返回 (RoundOutcome, emitter)。

    ``fallback_resolver``（ADR-0061）：额度耗尽 / 瞬时故障时由 runner 自动换模型
    重发同一请求。员工此前没接——真机（2026-12-11）GLM 5 小时额度用尽后员工派活
    直接 ``review_failed``，而主会话同时段自动切换后照常作答。
    """
    from doclens.web_v2.api._chat_emitter import ChatEventEmitter
    from doclens.web_v2.conversation_turn import base_streaming_config, run_conversation_turn

    emitter = ChatEventEmitter(queue=None, context_window=runtime.config.planify_context_window)
    # 派活 emitter 登记（2026-12-04）：挂进 chat_runner._emitters，恢复态
    # 前端经 GET /api/chat/trace 才能取到本回合的 tool_calls 快照与思考流
    # 尾部——此前未登记，派活会话页只有静态「后台继续生成」占位。
    from doclens.web_v2 import chat_runner as _cr
    _cr.attach_emitter(session_id, emitter)
    try:
        kw = {}
        if max_tool_rounds:
            kw["force_answer_rounds"] = max_tool_rounds
            if keep_tools_on_force:
                kw["force_answer_keep_tools"] = tuple(keep_tools_on_force)
        history = store.get_chat_history(session_id)
        _, outcome = await run_conversation_turn(
            store=store, session_id=session_id, message=message, history=history,
            runtime=runtime, provider=provider, model=model, tools=tools,
            handlers=handlers, emitter=emitter,
            config=base_streaming_config(
                runtime, required_terminal_tool=required_terminal_tool or None,
                terminal_tool_reminder=terminal_tool_reminder or None, **kw,
            ),
            interrupt=interrupt, system_extra=system_extra, skills_loader=skills_loader,
            tracer=tracer, loaded_skill_marker=loaded_skill_marker(), base_prompt="minimal",
            fallback_resolver=fallback_resolver,
            fallback_base_label=fallback_base_label or model,
        )
    finally:
        _cr.detach_emitter(session_id, emitter)
    return outcome, emitter


def loaded_skill_marker() -> str:
    from doclens.web_v2.api._chat_markers import LOADED_SKILL_MARKER

    return LOADED_SKILL_MARKER

def pick_review_provider(cfg: dict, depth: str, provider, model, work_preset: Optional[dict] = None):
    """评审模型清单按序尝试（空清单 = 工作模型）。返回 (provider, model, preset)。"""
    rp, rm, rp_preset = provider, model, work_preset
    for pid in cfg.get("review_model_presets") or []:
        p = preset_or_none(pid)
        if p is not None:
            try:
                rp = make_provider(p, depth)
                rm = p.get("model_id") or ""
                rp_preset = p
                break
            except Exception as e:  # noqa: BLE001
                logger.warning("review preset %s unusable: %s", pid, e)
    return rp, rm, rp_preset
