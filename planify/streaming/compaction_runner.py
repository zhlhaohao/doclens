"""回合末自动压缩、消息清洗与请求负载日志 Mixin（自 StreamingAgent 拆分）。"""

from __future__ import annotations

import enum
import json
from pathlib import Path
from typing import Any, Dict, List

from .runner_helpers import fallback_trigger_reason


class RoundCompactionMixin:
    """回合末自动压缩（ADR-0056）、历史消息清洗与调试序列化。"""

    def _round_error_text(self, e: BaseException) -> str:
        """回合异常 → 用户可见文案：脱敏 + 兜底切换语境补充（ADR-0061）。

        - 额度耗尽且**未配置**兜底 → 追加「可在设置页配置兜底模型」引导；
        - 额度耗尽且兜底**全部失败** → resolver 已发 failed 通知（含各候选
          被拒原因），此处只追加一句汇总。
        """
        text = self._user_facing_error(e)
        if fallback_trigger_reason(e) != "quota":
            return text
        if self.fallback_resolver is None:
            return f"{text}（未配置兜底模型，可在设置页「模型」中配置）"
        if self.fallback_switches:
            return (
                f"{text}（已尝试兜底模型 {len(self.fallback_switches)} 个，"
                "均不可用）"
            )
        return f"{text}（兜底模型均不可用）"

    @staticmethod
    def _user_facing_error(e: BaseException) -> str:
        """异常 → 用户可见文案（上游瞬时故障走脱敏，其余原样）。"""
        from ..core.llm.retry_policy import user_facing_llm_error

        return user_facing_llm_error(e)

    async def _finalize_round_compaction(
        self, messages: List[Dict], session_id: str
    ) -> None:
        """回合末自动压缩（ADR-0056，2026-10-16）。

        终答流完、emit_done 之前执行——回合全程在完整上下文上跑
        （旧制：工具循环内超阈即压，后半程任务在摘要上下文上执行，
        工作质量受损）。触发 = usage-based 估算 > compact_threshold
        （窗口 ×0.8，与旧制同口径）。**循环内不再有任何 auto 压缩**
        （含紧急水位兜底——用户明确否决：超长轮撞窗口硬上限 →
        LLM 报错回合失败，重发时自然先压再跑）。

        通知协议（宿主转模态进度）：压缩开始/结束各发一条 notice，
        data 携带结构化字段 kind="compact" phase="start"|"done" +
        pre/post tokens——宿主可据此弹**不可关闭**的模态进度框；
        不识别 kind 的旧宿主退化为 toast（兼容）。中断出口
        （stopped / 异常）不压：上下文原样保住供重发。

        其余语义与旧循环内分支一致：就地替换历史 + runtime 同步 +
        usage 基线失效 + last_compaction 打标供宿主轮末落库 +
        重注入 head context / skill body + round_start_index 重置
        （摘要对不进 raw_messages 切片区间，落库不重复）。
        """
        baseline = self._usage_baseline
        estimated = self._estimate_tokens_with_usage(
            messages,
            baseline[0] if baseline else None,
            baseline[1] if baseline else None,
        )
        if estimated <= self.config.compact_threshold:
            return
        if not (self._aauto_compact and self.runtime):
            return
        self.logger.info(
            "[StreamingAgent] 回合末自动压缩：估算 %d > 阈值 %d",
            estimated, self.config.compact_threshold,
        )
        await self.emitter.emit_notice(
            "正在压缩会话上下文（摘要 + 逐字骨架），请稍候…",
            compact_phase="start", pre_tokens=estimated,
        )
        # 压缩 transcript 目录：宿主注入优先（doclens 注入
        # .cortex/transcripts，避免落盘触发 FileWatcher 回路）；
        # 未注入时退回 <workdir>/.transcripts/
        # （runtime.config.transcript_dir 是 .planify/transcript.json
        # 文件路径，语义不符，勿用）
        transcript_dir = (
            getattr(self.runtime.config, "compact_transcript_dir", None)
            or Path(self.runtime.config.workdir) / ".transcripts"
        )
        compacted = await self._aauto_compact(
            messages, self.provider, transcript_dir,
            tracer=self.tracer,
            summary_input_budget=self._summary_input_budget(
                self.config.context_window,
                self.config.max_tokens,
            ),
            # 大输出模型跟随 PLANIFY_MAX_TOKENS 放开摘要上限
            #（下限 10000 由 summary_output_cap 兜底）
            summary_max_tokens=self.config.max_tokens,
        )
        # 必须就地替换本地循环列表（调用方 history 引用同一列表）
        messages[:] = compacted
        self.runtime.replace_messages_in_place(compacted)
        # usage 基线随历史整体替换失效（其 request_len 指向的旧前缀
        # 已不存在）；下次 LLM 响应重新建立基线
        self._usage_baseline = None
        # 打标供宿主轮末持久化（压缩即事实：摘要落库一次冻结，
        # 回放侧从边界投影，不再每轮重压缩）
        self.last_compaction = {
            "messages": compacted,
            "pre_tokens": estimated,
        }
        # 压缩吃掉了头部 context 与已加载 skill body——立即重注入
        # （下轮开跑时 KB 指导在场）。
        self._inject_head_context(messages, session_id)
        self._inject_loaded_skill_bodies(messages, session_id)
        # 全部重注入完成后重置本轮起点：摘要对在起点之前，不会漏进
        # raw_messages（若在注入前重置，_inject_head_context 的头部
        # insert 会把摘要对推进切片区间，与 compacted 条目重复落库）
        self.round_start_index = len(messages)
        post_est = self._estimate_tokens(compacted)
        await self.emitter.emit_notice(
            f"上下文已从约 {estimated // 1000}K 压缩至 "
            f"{post_est // 1000}K tokens（早期对话由摘要替代，"
            "问答原文与编辑记录逐字保留）",
            compact_phase="done", pre_tokens=estimated, post_tokens=post_est,
        )

    async def _emit_notice_best_effort(self, detail: str, level: str = "info") -> None:
        """发一条中性通知；emitter 不支持/签名不符时静默跳过。

        用于「机制层面发生了值得告知的事，但不影响回合正确性」的场合
        （如插话汇报超时被跳过）——通知失败绝不能反过来拖垮回合。
        """
        emit = getattr(self.emitter, "emit_notice", None)
        if emit is None:
            return
        try:
            await emit(detail, level)
        except Exception as e:  # noqa: BLE001
            self.logger.debug("[StreamingAgent] notice 发送失败: %s", e)

    def _cleanup_messages(self, messages: List[Dict]) -> List[Dict]:
        """
        清理消息历史，只保留 user 和 assistant 消息，过滤 tool 链。

        规则：
        - user 消息：content 是字符串（系统注入的 skills/AGENTS.md）保留，列表（tool_result）跳过
        - assistant 消息：content 是字符串（纯文本回复）保留；
          列表为空（中断残留）跳过；列表中有 tool_use block 则跳过

        tool_use 检测必须同时兼容 dict（本 runner 自己 append 的形态）与
        Pydantic 模型（属性访问）——只查 getattr 会让 dict block 永远漏检，
        孤儿 tool_use（无配对 tool_result）进入下轮历史，触发 Anthropic 400。

        Args:
            messages: 完整消息历史

        Returns:
            清理后的消息历史
        """
        cleaned = []
        for msg in messages:
            role = msg.get("role")
            content = msg.get("content")

            if role == "user":
                # user 消息：content 是字符串（系统注入的 skills/AGENTS.md）保留
                if isinstance(content, str):
                    cleaned.append(msg)
                elif isinstance(content, list) and not any(
                    isinstance(b, dict) and b.get("type") == "tool_result"
                    for b in content
                ):
                    # 非工具结果的列表 content（带图用户消息，ADR-0034）保留
                    cleaned.append(msg)
                # tool_result 消息跳过
            elif role == "assistant":
                if isinstance(content, str):
                    # 纯文本回复保留
                    cleaned.append(msg)
                elif isinstance(content, list):
                    if not content:
                        # 中断残留的空 assistant（content=[]）：回放无意义，
                        # 且空 content 数组可能触发 API 400
                        continue
                    # 列表类型：检查是否包含 tool_use block
                    # 注意：block 可能是 dict（本 runner append 的）或 Pydantic 模型
                    has_tool_use = any(
                        (isinstance(block, dict) and block.get("type") == "tool_use")
                        or getattr(block, "type", None) == "tool_use"
                        for block in content
                    )
                    if not has_tool_use:
                        # 没有 tool_use 的 assistant 消息（纯文本/错误等）保留
                        cleaned.append(msg)
                    # 包含 tool_use 的 assistant 消息跳过

        return cleaned

    def _log_request_payload(self, messages: List[Dict], system: str) -> None:
        """
        记录完整的请求负载为合法 JSON（用于调试和分析）。

        确保：
        - JSON 格式合法，可被 json.loads() 解析
        - 内容完整，不截断
        - 包含完整 messages、system、tools 等字段
        """
        try:
            # 序列化前清理 messages，将 Pydantic 模型等转换为 dict
            serializable_messages = [self._make_serializable(msg) for msg in messages]
            payload = {
                "model": self.model,
                "max_tokens": self.config.max_tokens,
                "system": system,
                "messages": serializable_messages,
                "tools": self._make_serializable(self.tools),
            }
            # 使用 ensure_ascii=False 支持中文
            json_str = json.dumps(payload, ensure_ascii=False, indent=None)
            self.logger.debug(f"[StreamingAgent] 请求负载(JSON): {json_str}")
        except Exception as e:
            self.logger.warning(f"[StreamingAgent] 请求负载记录失败: {e}")

    def _make_serializable(self, obj: Any) -> Any:
        """
        将对象转换为 JSON 可序列化的格式。

        处理 Pydantic 模型、枚举、mappingproxy 等类型。
        """
        if isinstance(obj, dict):
            return {k: self._make_serializable(v) for k, v in obj.items()}
        elif isinstance(obj, (list, tuple)):
            return [self._make_serializable(item) for item in obj]
        elif hasattr(obj, "model_dump"):
            # Pydantic v2 模型
            return self._make_serializable(obj.model_dump())
        elif hasattr(obj, "dict"):
            # Pydantic v1 模型
            return self._make_serializable(obj.dict())
        elif isinstance(obj, type):
            # 类对象本身，转为字符串避免 mappingproxy 序列化问题
            return str(obj)
        elif hasattr(obj, "__dict__"):
            # 普通对象，转 dict（可能返回 mappingproxy，用 dict() 转换）
            return self._make_serializable(dict(obj.__dict__))
        elif isinstance(obj, enum.Enum):
            return obj.value
        else:
            return obj
