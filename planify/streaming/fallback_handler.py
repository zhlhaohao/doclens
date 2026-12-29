"""兜底模型切换与未完成工作判定 Mixin（自 StreamingAgent 拆分）。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .runner_helpers import model_switch_message
from .types import FALLBACK_PHASE_FAILED, FALLBACK_PHASE_SEARCHING, FALLBACK_PHASE_SWITCHED


class FallbackSwitchMixin:
    """兜底模型切换通知与执行（ADR-0061）及宿主未完成工作护栏查询。"""

    def _eval_pending_work_check(self) -> str:
        """调宿主注入的「未完成工作」判定；自身异常按「无未完成」处理。

        宁可漏拦不可误拦：判定器出错时放行（退化为没有护栏），不能因为
        宿主的查询故障把回合钉死在循环里。
        """
        try:
            return str(self.pending_work_check() or "").strip()
        except Exception as e:  # noqa: BLE001
            self.logger.warning("[StreamingAgent] 未完成工作判定异常，按可结束处理: %s", e)
            return ""

    async def _try_fallback_switch(
        self,
        *,
        messages: List[Dict],
        reason: str,
        emitted: bool,
        error: Optional[BaseException],
    ) -> bool:
        """兜底切换的一步：问 resolver → 修补消息 → 换 provider → 告知。

        ADR-0061。返回 True = 已切到新模型、调用方应用新模型重发同一请求；
        False = 无可用候选（已发 failed 通知），调用方按原错误收场。

        中途切换（``emitted=True``）：本次调用已向用户流出部分内容，该半截
        assistant 消息尚未进 messages（成功路径才 append）——此处补进去，
        再追加 user 角色 ``<model-switch>`` 提示让新模型从头重答。未完成的
        工具调用（tool_use block 流出但未 complete）不在 assistant_content
        里（只有 content_block_stop 才 append），天然被丢弃。
        """
        assert self.fallback_resolver is not None
        # 「从谁切走」= 本轮当前所用模型：轮首为主模型可见名（宿主注入，
        # 与候选 label 同口径），切过一次后为上一跳候选的 label
        from_label = self._fallback_label or self.model

        # 告知：切换进行中（宿主进时间线「正在寻找可用兜底模型」）
        await self._emit_fallback_notice(
            detail="主模型不可用，正在寻找可用的兜底模型…",
            level="warning",
            phase=FALLBACK_PHASE_SEARCHING,
            fallback_from=from_label,
            reason=reason,
        )

        try:
            candidate = await self.fallback_resolver.resolve(
                current_model_id=self.model,
                tried=list(self._fallback_tried),
                reason=reason,
            )
        except Exception as e:  # noqa: BLE001 — 切换失败不得拖垮回合
            self.logger.warning("[StreamingAgent] 兜底解析器异常，按无候选处理: %s", e)
            candidate = None

        if candidate is None:
            # 无可用候选：宿主拿到 failed 通知 + 报告，自行组织错误文案
            report = getattr(self.fallback_resolver, "last_report", None)
            await self._emit_fallback_notice(
                detail="主模型与全部兜底模型均不可用",
                level="error",
                phase=FALLBACK_PHASE_FAILED,
                fallback_from=from_label,
                reason=reason,
                report=report,
            )
            return False

        # 中途切换：补半截 assistant + 追加重答提示
        if emitted:
            partial_text = self._take_partial_text()
            if partial_text:
                messages.append(
                    {"role": "assistant", "content": [{"type": "text", "text": partial_text}]}
                )
            messages.append({"role": "user", "content": model_switch_message()})

        # 执行切换
        self.provider = candidate.provider
        self.client = candidate.provider
        self.model = candidate.model_id
        self._fallback_label = candidate.label
        # 占位行展示名：候选自带 display_name（宿主可选，纯预设名）优先，
        # 否则退回候选 label（可能含 model id）
        self._model_display_label = (getattr(candidate, "display_name", None) or "").strip() or candidate.label
        self._fallback_tried.append(candidate.model_id)
        self.fallback_switches.append((from_label, candidate.label, reason))
        self.logger.warning(
            "[StreamingAgent] 兜底切换：%s → %s（原因：%s）",
            from_label, candidate.label, reason,
        )

        await self._emit_fallback_notice(
            detail=f"已切换到兜底模型 {candidate.label}",
            level="warning",
            phase=FALLBACK_PHASE_SWITCHED,
            fallback_from=from_label,
            fallback_to=candidate.label,
            reason=reason,
        )
        return True

    def _take_partial_text(self) -> str:
        """取走本次调用已流出的半截正文（中途切换修补用，取后清空）。

        由 _astream_once 在每个 text_delta 处写入；正常完成路径不消费
        （成功后 assistant_content 已含完整文本，半截缓存随之作废）。
        """
        text = getattr(self, "_streamed_text", "")
        self._streamed_text = ""
        return text

    async def _emit_fallback_notice(
        self,
        *,
        detail: str,
        level: str,
        phase: str,
        fallback_from: Optional[str],
        fallback_to: Optional[str] = None,
        reason: Optional[str] = None,
        report: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """发兜底切换通知；emitter 不支持新 kwargs 时退化为普通 notice。"""
        emit = getattr(self.emitter, "emit_notice", None)
        if emit is None:
            return
        try:
            await emit(
                detail,
                level,
                fallback_phase=phase,
                fallback_from=fallback_from,
                fallback_to=fallback_to,
                fallback_reason=reason,
                fallback_report=report,
            )
        except TypeError:
            # 旧宿主 emitter 的 emit_notice 不认 fallback_* kwargs
            try:
                await emit(detail, level)
            except Exception as e:  # noqa: BLE001
                self.logger.debug("[StreamingAgent] notice 发送失败: %s", e)
        except Exception as e:  # noqa: BLE001
            self.logger.debug("[StreamingAgent] notice 发送失败: %s", e)
