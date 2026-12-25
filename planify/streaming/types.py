#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
流式类型定义

定义流式代理系统所需的核心类型：
- StreamEvent: 流式事件数据类
- EventEmitter: 事件发射器协议
- UserResponseWaiter: 用户响应等待器协议
- StreamingConfig: 流式配置
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

# 纯轮询退避默认值（P3 热轮询止血；StreamingConfig 字段默认引用此处）
POLL_BACKOFF_INITIAL_S = 5.0
POLL_BACKOFF_MAX_S = 30.0


class StreamEventType(Enum):
    """流式事件类型枚举"""

    TEXT = "text"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    ASK_USER = "ask_user"
    DONE = "done"
    ERROR = "error"
    HEARTBEAT = "heartbeat"
    USAGE = "usage"
    # 中性通知（框架内事实事件，宿主自行决定呈现方式——Web 端转 toast）
    NOTICE = "notice"
    # 思考流增量（模型内部推理文字，被动接收非对话事实，宿主流式展示用）
    THINKING = "thinking"
    # 生成进度心跳（长思考/长生成期间的存活信号，宿主流式占位展示用；
    # 携带累计估算 token 数与阶段，避免长静默看起来像卡死）
    PROGRESS = "progress"


@dataclass
class StreamEvent:
    """
    流式事件数据类

    统一表示所有类型的流式事件。
    """

    event_type: StreamEventType
    data: Dict[str, Any] = field(default_factory=dict)

    # 便捷属性
    @property
    def type(self) -> str:
        """获取事件类型字符串"""
        return self.event_type.value

    def to_sse_dict(self) -> Dict[str, Any]:
        """
        转换为 SSE 事件字典格式。

        Returns:
            包含 type 和所有数据的字典
        """
        result = {"type": self.type}
        result.update(self.data)
        return result


@runtime_checkable
class EventEmitter(Protocol):
    """
    事件发射器协议

    定义如何发射流式事件。实现此协议的类可以将事件
    发送到不同的目标（SSE、WebSocket、内存队列等）。

    便捷方法（emit_text / emit_tool_call 等）自带默认实现——统一包成
    StreamEvent 后调 ``self.emit``。显式继承本协议的实现类只需实现
    ``emit()`` 一个方法；有特殊逻辑的便捷方法（如 CLI/TUI 的
    emit_ask_questions）按需覆盖。
    """

    async def emit(self, event: StreamEvent) -> None:
        """
        发射一个流式事件。

        Args:
            event: 要发射的事件
        """
        ...

    async def emit_text(self, content: str, is_end: bool = False) -> None:
        """
        发射文本事件的便捷方法。

        Args:
            content: 文本内容
            is_end: 是否为最后一个文本块
        """
        await self.emit(
            StreamEvent(
                event_type=StreamEventType.TEXT,
                data={"content": content, "is_end": is_end},
            )
        )

    async def emit_tool_call(
        self,
        tool_use_id: str,
        name: str,
        input_data: Dict[str, Any],
        is_complete: bool = False,
    ) -> None:
        """
        发射工具调用事件的便捷方法。

        Args:
            tool_use_id: 工具调用 ID
            name: 工具名称
            input_data: 输入参数
            is_complete: 参数是否完整
        """
        await self.emit(
            StreamEvent(
                event_type=StreamEventType.TOOL_CALL,
                data={
                    "tool_use_id": tool_use_id,
                    "name": name,
                    "input": input_data,
                    "is_complete": is_complete,
                },
            )
        )

    async def emit_tool_result(
        self,
        tool_use_id: str,
        name: str,
        output: str,
        is_error: bool = False,
    ) -> None:
        """
        发射工具结果事件的便捷方法。

        Args:
            tool_use_id: 工具调用 ID
            name: 工具名称
            output: 输出结果
            is_error: 是否为错误
        """
        await self.emit(
            StreamEvent(
                event_type=StreamEventType.TOOL_RESULT,
                data={
                    "tool_use_id": tool_use_id,
                    "name": name,
                    "output": output,
                    "is_error": is_error,
                },
            )
        )

    async def emit_ask_user(
        self,
        request_id: str,
        question: str,
        input_type: str = "text",
        options: Optional[List[Dict[str, str]]] = None,
        default: Optional[str] = None,
    ) -> None:
        """
        发射用户输入请求事件的便捷方法（旧 ask_user / user_confirm 工具用）。

        Args:
            request_id: 请求 ID
            question: 问题内容
            input_type: 输入类型
            options: 选项列表
            default: 默认值
        """
        data: Dict[str, Any] = {
            "request_id": request_id,
            "question": question,
            "input_type": input_type,
        }
        if options is not None:
            data["options"] = options
        if default is not None:
            data["default"] = default
        await self.emit(StreamEvent(event_type=StreamEventType.ASK_USER, data=data))

    async def emit_ask_questions(
        self,
        request_id: str,
        questions: List[Dict[str, Any]],
    ) -> None:
        """
        发射结构化问答请求（ask_user_question 工具的一等协议）。

        questions 为校验后的结构化数组（question/header/multiSelect/options），
        直接以数据结构传递——不再经旧 emit_ask_user 通道塞 JSON 字符串。

        Args:
            request_id: 请求 ID
            questions: 结构化问题数组（1-2 问，每问 2-4 选项）
        """
        await self.emit(
            StreamEvent(
                event_type=StreamEventType.ASK_USER,
                data={
                    "request_id": request_id,
                    "questions": questions,
                    "input_type": "questions",
                },
            )
        )

    async def emit_done(
        self,
        session_id: str,
        summary: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> None:
        """
        发射完成事件。

        Args:
            session_id: 会话 ID
            summary: 执行摘要
            reason: 终止原因标记（如 "waiting_user"——对话式提问的回合
                终止，宿主可据此渲染「等待回复」状态；None = 正常完成）
        """
        data: Dict[str, Any] = {"session_id": session_id}
        if summary is not None:
            data["summary"] = summary
        if reason is not None:
            data["reason"] = reason
        await self.emit(StreamEvent(event_type=StreamEventType.DONE, data=data))

    async def emit_error(self, error: str, code: Optional[str] = None) -> None:
        """
        发射错误事件。

        Args:
            error: 错误信息
            code: 错误码
        """
        data: Dict[str, Any] = {"error": error}
        if code is not None:
            data["code"] = code
        await self.emit(StreamEvent(event_type=StreamEventType.ERROR, data=data))

    async def emit_usage(self, usage: Dict[str, int]) -> None:
        """
        发射 token 用量事件（2026-09-17：宿主用于展示上下文占用）。

        每次 LLM 调用完成后发射；同键字段单调不减，消费方整体覆盖即可——
        一轮工具链的最后一次事件即该轮上下文峰值占用。

        Args:
            usage: 归一化四字段（input_tokens / output_tokens /
                cache_creation_input_tokens / cache_read_input_tokens）
        """
        await self.emit(
            StreamEvent(event_type=StreamEventType.USAGE, data=dict(usage))
        )

    async def emit_thinking(self, delta: str) -> None:
        """
        发射思考流增量（模型内部推理文字，2026-10-05）。

        仅被动接收服务端主动推送的思考增量（OpenAI 兼容网关的
        reasoning_content / reasoning 字段；Anthropic 协议响应偶带
        thinking 块时透传）——不是对话事实，不进任何落库通道，
        宿主仅流式期间展示。

        Args:
            delta: 思考文字增量（累加语义，消费方自行拼接）
        """
        await self.emit(
            StreamEvent(event_type=StreamEventType.THINKING, data={"delta": delta})
        )

    async def emit_progress(
        self,
        tokens: int,
        elapsed_sec: float,
        phase: str = "generating",
        *,
        round_tokens: Optional[int] = None,
        round_elapsed_sec: Optional[float] = None,
        model: Optional[str] = None,
        model_label: Optional[str] = None,
        thinking_depth: Optional[str] = None,
    ) -> None:
        """发射生成进度心跳（长思考/长生成期间的存活信号）。

        动机（2026-12-07 事故）：一次调用生成了 7.7 万 token（几乎全是
        thinking），耗时十几分钟，而 thinking 增量在多数端点不透传（Anthropic
        协议 thinking 块仅偶发），正文又缓冲到 done 才推——用户界面十几分钟
        近乎静止，误判为系统挂起。本事件按时间节流发射，携带**累计估算**
        token 数，让宿主能显示「已生成 N tokens · M 秒」。

        不是对话事实，不进任何落库通道；宿主仅流式期间展示。

        Args:
            tokens: 本次调用已生成的累计估算 token 数（output_tokens 实测或
                增量估算，见 runner 的 _ProgressTicker）
            elapsed_sec: 本次调用已耗时（秒）
            phase: "generating"（生成中）/ "thinking"（推理中，仅当端点透传
                thinking 时区分；默认 generating）
            round_tokens: **整回合**累计估算 token 数（2026-12-08）——工具链
                多次调用之间不归零；缺省不携带（宿主回退到调用级 tokens）
            round_elapsed_sec: 整回合已耗时（秒），同上
            model: 本次调用实际使用的 model id（2026-12-23）——兜底切换会换
                模型，宿主占位行据此显示真实模型；缺省不携带（宿主回退到
                激活预设名）
            model_label: model 对应的用户可见名（预设名 / 兜底候选 label），
                宿主优先展示；缺省不携带（宿主退回 model）
            thinking_depth: 本次调用 Provider 的思考深度档位（2026-12-25：
                auto/off/low/medium/high），宿主据此在模型名后展示深度
        """
        data: Dict[str, Any] = {
            "tokens": int(tokens),
            "elapsed_sec": round(float(elapsed_sec), 1),
            "phase": phase,
        }
        if round_tokens is not None:
            data["round_tokens"] = int(round_tokens)
        if round_elapsed_sec is not None:
            data["round_elapsed_sec"] = round(float(round_elapsed_sec), 1)
        if model:
            data["model"] = str(model)
        if model_label:
            data["model_label"] = str(model_label)
        if thinking_depth:
            data["thinking_depth"] = str(thinking_depth)
        await self.emit(
            StreamEvent(event_type=StreamEventType.PROGRESS, data=data)
        )

    async def emit_notice(
        self,
        detail: str,
        level: str = "info",
        *,
        compact_phase: Optional[str] = None,
        pre_tokens: Optional[int] = None,
        post_tokens: Optional[int] = None,
        fallback_phase: Optional[str] = None,
        fallback_from: Optional[str] = None,
        fallback_to: Optional[str] = None,
        fallback_reason: Optional[str] = None,
        fallback_report: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """
        发射中性通知事件（框架内值得告知用户的事实，如上下文自动压缩）。

        语义中性的「发生了什么」——宿主决定呈现方式（Web 端转 toast、
        CLI 可忽略或打印一行）。不承载对话内容，不进任何落库通道。

        Args:
            detail: 通知正文（宿主 UI 语言，短句）
            level: 提示级别（"info" | "success" | "error"，默认 info）
            compact_phase: 压缩进度标识（"start" | "done"；ADR-0056 回合末
                压缩通知协议）——宿主据此弹不可关闭的模态进度框；
                不识别的旧宿主可忽略（退化为 toast）
            pre_tokens / post_tokens: 压缩前/后 token 估算（phase="done"
                时 post_tokens 在场）
            fallback_phase: 兜底切换进度标识（"searching" | "switched" |
                "failed"；ADR-0061）。宿主据此进时间线并落库；不识别的
                旧宿主退化为 toast
            fallback_from / fallback_to: 切换前后的用户可见模型名
            fallback_reason: 触发原因（"quota" | "transient"）
            fallback_report: phase="failed" 时各候选的被拒原因
                ``[{"label", "reason"}]``
        """
        data: Dict[str, Any] = {"detail": detail, "level": level}
        if compact_phase is not None:
            data["compact_phase"] = compact_phase
        if pre_tokens is not None:
            data["pre_tokens"] = pre_tokens
        if post_tokens is not None:
            data["post_tokens"] = post_tokens
        if fallback_phase is not None:
            data["fallback_phase"] = fallback_phase
            data["fallback_from"] = fallback_from
            data["fallback_to"] = fallback_to
            data["fallback_reason"] = fallback_reason
            data["fallback_report"] = fallback_report or []
        await self.emit(
            StreamEvent(
                event_type=StreamEventType.NOTICE,
                data=data,
            )
        )


@runtime_checkable
class UserResponseWaiter(Protocol):
    """
    用户响应等待器协议

    定义如何等待用户通过 Web 界面提交的响应。
    """

    async def wait_for_response(
        self,
        request_id: str,
        timeout: float = 300.0,
    ) -> Dict[str, Any]:
        """
        等待用户响应。

        Args:
            request_id: 请求 ID
            timeout: 超时时间（秒），默认 5 分钟

        Returns:
            用户响应数据

        Raises:
            TimeoutError: 等待超时
        """
        ...

    def submit_response(self, request_id: str, response: Dict[str, Any]) -> bool:
        """
        提交用户响应。

        Args:
            request_id: 请求 ID
            response: 响应数据

        Returns:
            是否成功提交（如果 request_id 不存在则返回 False）
        """
        ...


@dataclass
class StreamingConfig:
    """
    流式代理配置

    包含流式代理运行所需的所有配置参数。
    """

    # 模型配置
    model_id: str = "claude-sonnet-4-6"
    max_tokens: int = 8000

    # 上下文配置（阈值由 caller 传入 = model.context_window × 0.8；此处为硬编码兜底）
    compact_threshold: int = 160000
    # 上下文窗口声明（tokens）——摘要输入预算推导用（见 compact.
    # summary_input_budget）：声明时预算随窗口放大（200K → ~160K token），
    # None 时用保守兜底（对齐 128K 端点）
    context_window: Optional[int] = None

    # 超时配置
    user_response_timeout: float = 300.0  # 5 分钟
    tool_execution_timeout: float = 120.0  # 2 分钟

    # 心跳配置
    heartbeat_interval: float = 30.0  # 30 秒

    # 输出配置
    truncate_tool_output: int = 5000  # 工具输出截断长度

    # 工具轮次兜底（默认 None = 不限，保持框架中性；由宿主按场景注入）
    # 与 interrupt_event 完全独立：不 set event、不 break 循环，只引导/强制收尾
    max_tool_rounds: Optional[int] = None  # 软阈值：超过后每轮注入"停止工具、如实作答"提醒
    tool_round_limit_reminder: Optional[str] = None  # 提醒文案；None 用中性默认
    force_answer_rounds: Optional[int] = None  # 硬阈值：达到后以 tools=[] 强制终答
    # 强制终答时仍保留的工具名（如结构化「提交结果」类工具）：硬阈值的本意是
    # 「别再查了」，不是「禁止交卷」——保留名单内的工具让模型仍能按规定方式收尾。
    # None/空 = 全部置空（旧行为）。
    force_answer_keep_tools: Optional[tuple] = None

    # 并行安全的只读工具名（由宿主按工具语义注入；框架不认识具体业务工具）。
    # 一轮 ≥2 个命中调用时 gather 并发；None/空 = 不额外并发内置工具之外的能力。
    parallel_safe_tools: Optional[frozenset[str]] = None

    # 结构化交卷契约（默认 None = 普通对话）：指定后，文本/空响应不算回合结束。
    # 首次未提交时进入「仅该工具」的交卷阶段，最多纠正一次；收到工具调用即结束。
    # 这是框架机制而非提示词愿望，供需要结构化终值工具的回合使用。
    required_terminal_tool: Optional[str] = None
    terminal_tool_reminder: Optional[str] = None

    # 纯轮询退避（P3 热轮询止血）：连续纯轮询轮（全部 check_background 且
    # [running]）之间注入确定性等待——每轮轮询都是真实 LLM 往返，无等待时
    # 长任务期间空转烧 token。指数退避 initial→max；initial=0 = 关闭（测试注入）
    poll_backoff_initial_s: float = POLL_BACKOFF_INITIAL_S
    poll_backoff_max_s: float = POLL_BACKOFF_MAX_S

    # 插话汇报调用上限（秒，ADR-0048）：插话消费触发的 suppress_tools
    # 汇报是一次额外 LLM 往返，端点静默挂起时它会把原任务一起钉死
    # （2026-10-23 实测 11.6 分钟无输出，整轮对话停顿）。超时即放弃本次
    # 汇报、继续原任务；0 = 不限（不推荐，仅测试/特殊端点）。
    interject_report_timeout_s: float = 120.0

    # 注入消息后的合成回执（默认关闭）：后台结果 / 收件箱通知以 user 消息
    # 插入历史后，是否再补一条固定的 assistant "Noted ..." 回执。
    # 关闭（默认）：只留 user 通知，请求以 user 结尾——thinking 模式端点
    # （DeepSeek / GLM 等，响应带 thinking 块）拒绝以 assistant 结尾的请求
    # （prefill 需回传 thinking 块），会 400。
    # 开启：用于坚持 user/assistant 严格交替、不接受连续同角色消息的端点。
    injection_ack: bool = False


# ---------------------------------------------------------------------------
# 兜底模型切换（ADR-0061）：宿主注入的解析器协议
# ---------------------------------------------------------------------------

#: emit_notice 的 ``fallback_phase`` 取值：切换进行中 / 已切换 / 全部失败
FALLBACK_PHASE_SEARCHING = "searching"
FALLBACK_PHASE_SWITCHED = "switched"
FALLBACK_PHASE_FAILED = "failed"


@dataclass(frozen=True)
class FallbackCandidate:
    """一个兜底候选：resolver 交给 runner 的「换到谁」。

    provider: 已构造好的 LLMProvider 实例（runner 直接替换 self.provider）
    model_id: 候选模型 ID（替换 self.model）
    label: 用户可见名称（toast / 时间线用，如「GLM-5.3（账号2）」）
    """

    provider: Any
    model_id: str
    label: str


@runtime_checkable
class FallbackResolver(Protocol):
    """兜底模型解析器协议（宿主实现、框架调用）。

    框架只负责在切换触发点来问、执行切换、告知用户；**谁做候选、怎么
    排序、怎么预检**全在实现方（宿主的预设 / 额度接口 / 阈值不进框架）。

    调用契约：
    - 每次切换触发点调用一次 ``resolve``；返回下一个可用候选，或 None
      表示「没有可用兜底」（runner 按原错误收场并附带说明）。
    - **每候选每回合至多返回一次**由实现方保证（runner 只管用，不记
      已试过的候选——实现方拿到 ``tried`` 列表自行排除）。
    - ``reason`` = 触发原因（"quota" 额度耗尽 / "transient" 瞬时错误重试
      耗尽）；实现方可据此决定是否值得切换（如只在额度耗尽时切）。
    - 实现方抛异常 = 当作 None 处理（切换失败不得拖垮回合）。
    """

    async def resolve(
        self,
        *,
        current_model_id: str,
        tried: List[str],
        reason: str,
    ) -> Optional[FallbackCandidate]:
        ...


@dataclass
class ToolCallState:
    """
    工具调用状态

    用于跟踪增量工具调用参数的累积状态。
    """

    tool_use_id: str
    name: str
    input_json_chunks: List[str] = field(default_factory=list)

    def append_chunk(self, chunk: str) -> None:
        """追加 JSON 片段"""
        self.input_json_chunks.append(chunk)

    def get_complete_input(self) -> Dict[str, Any]:
        """获取完整的输入参数。

        Returns:
            解析后的参数字典。流式累积失败时返回 ``{"_parse_error": <raw>}``
            而非 ``{}``——后者会丢失调试信息，前者会让 handler 在收到未知
            kwarg 时明确报错（而不是默默接收 ``raw=...`` 然后语义错乱）。
        """
        import json

        full_json = "".join(self.input_json_chunks)
        if not full_json:
            return {}
        try:
            return json.loads(full_json)
        except json.JSONDecodeError:
            return {"_parse_error": full_json}
