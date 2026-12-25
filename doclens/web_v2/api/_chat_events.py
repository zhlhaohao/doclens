"""Chat SSE 内部队列事件的单一真相源。

生产侧（``_chat_emitter.ChatEventEmitter`` / ``chat.py._run_and_finalize``）
与消费侧（``chat.py.event_stream`` 的 if/elif 链）共享本模块的 TypedDict
定义与构造函数——字段名只在此定义一次，加事件类型改一处。

队列事件全集（另加 None 哨兵终止）：
token / tool_call / tool_result / ask / toast / compact / error / usage / done

线格式（SSE data JSON）与队列事件同构，chat.py 透传字段不做改名。
"""
from typing import Any, Dict, List, NotRequired, Optional, TypedDict, Union


class TokenEvent(TypedDict):
    type: str  # "token"
    text: str


class ToolCallEvent(TypedDict):
    type: str  # "tool_call"
    tool_use_id: str
    name: str
    input: Dict[str, Any]
    is_complete: bool


class ToolResultEvent(TypedDict):
    type: str  # "tool_result"
    tool_use_id: str
    name: str
    output: str
    is_error: bool
    duration_ms: Optional[int]


class AskEvent(TypedDict):
    type: str  # "ask"
    request_id: str
    # 结构化 questions 数组（ask_user_question 校验后形态），直传不再 JSON 字符串化
    questions: List[Dict[str, Any]]


class ToastEvent(TypedDict):
    type: str  # "toast"
    level: str  # "error" | "info" | "success"
    detail: str


class CompactEvent(TypedDict, total=False):
    """回合末自动压缩进度（ADR-0056）——前端转不可关闭模态进度框。"""
    type: str  # "compact"
    phase: str  # "start" | "done"
    detail: str
    pre_tokens: int
    post_tokens: int


class ThinkingEvent(TypedDict):
    """思考流增量（2026-10-05）：模型内部推理文字的实时推送——仅被动
    接收（reasoning_content / thinking 块），不落库不积累，前端流式
    期间双行滑窗展示，正文首 token 到达即撤。"""
    type: str  # "thinking"
    delta: str


class ErrorEvent(TypedDict):
    type: str  # "error"
    detail: str


class UsageEvent(TypedDict):
    """token 用量（2026-09-17）：每次 LLM 调用后发，最后一条即该轮上下文
    峰值占用；前端会话信息弹窗据此展示 input/context_window 占比。"""
    type: str  # "usage"
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    context_window: int


class UserSeqEvent(TypedDict):
    """锚点即时绑定（ADR-0027 补口）：本轮 message_user 落库后推送其 seq
    ——前端把 seq 绑到本地流式 user 消息，回合完成即出「回退到这里」
    （否则要等刷新经 buildChatTimeline 才有锚点）。"""
    type: str  # "user_seq"
    seq: int


class DoneEvent(TypedDict):
    """带原因的收尾事件（2026-10-01，ADR-0033 对话式提问）：仅终止原因
    存在时由 emitter 推送（reason="waiting_user" = 回合因提问等待用户
    下一条消息而终止）；正常完成不推，终端 done 仍由 chat.py 兜底。"""
    type: str  # "done"
    reason: str  # 终止原因标记


class InterjectAckEvent(TypedDict):
    """插话送达确认（ADR-0048）：检查点消费插话时发——前端建插话卡
    （含用户原话），「插话」按钮转已送达态。"""
    type: str  # "interject_ack"
    question: str
    tool_use_id: str


class InterjectReportEvent(TypedDict):
    """插话汇报全文（ADR-0048）：suppress_tools 调用产出后一次性推送
    （非逐 token——旁路短文不再造流式状态机）；text 不进正文
    text_parts（防污染策展文本）。"""
    type: str  # "interject_report"
    tool_use_id: str
    text: str


class CacheMissEvent(TypedDict):
    """本轮首次 LLM 调用判定「前缀缓存已失效」（仅当轮 SSE，不落库）。

    判定源 = 厂家返回的 usage：本轮首次调用的 cache_read 占比极低，
    且上一轮末尾总输入足够大（缓存本该命中）。排除「我们自己改了前缀」
    的场景（压缩 / 回退 / 技能体注入或改写），那类 miss 与厂家 TTL 无关。
    reason 目前恒为 "expired"（曾按 cache 字段全零推断 no_cache_field，
    GLM 实测误判后移除；字段保留供前端文案分支）。"""
    type: str  # "cache_miss"
    hit_ratio: float  # 本轮首次调用的 cache_read ÷ 总输入
    cache_read: int
    total_input: int
    baseline_input: int  # 上一轮末尾总输入（判定基线）
    reason: str  # "expired"（"no_cache_field" 已废弃，不再产生）


class ProgressEvent(TypedDict):
    """生成进度心跳（2026-12-07）：长思考/长生成期间的存活信号，仅当轮 SSE。

    事故背景：一次调用生成 7.7 万 token（几乎全是 thinking）耗时十几分钟，
    而多数端点不透传 thinking 增量、正文又缓冲到 done 才推——界面近乎静止，
    用户误判系统挂起并插话。本事件按时间节流（runner 默认 3s）发射。

    tokens 是**估算**（已收增量字符数 ÷4），真实 output_tokens 调用结束才由
    usage 给出——但足以传达「在动、动了多少」。

    round_tokens / round_elapsed_sec（2026-12-08）：**整回合**累计口径——
    tokens / elapsed_sec 是调用级（工具链每次调用归零），宿主占位行用累计
    口径显示才不会在工具轮之间复位。缺省不携带（旧 runner / 子代理）。
    model（2026-12-23）：本次调用实际 model id——兜底切换（ADR-0061）后与
    激活预设名不同，占位行优先显示它；缺省不携带（前端回退 status.model_name）。
    model_label：model 对应的用户可见名（预设名 / 兜底候选 label），前端
    优先展示；缺省不携带（前端退回 model）。"""
    type: str  # "progress"
    tokens: int
    elapsed_sec: float
    phase: str  # "generating" | "thinking"
    round_tokens: NotRequired[int]
    round_elapsed_sec: NotRequired[float]
    model: NotRequired[str]
    model_label: NotRequired[str]
    thinking_depth: NotRequired[str]


class FallbackEvent(TypedDict, total=False):
    """兜底模型切换进度（ADR-0061）：phase = searching（进时间线「正在
    寻找」）/ switched（已切换，含 from→to）/ failed（全部不可用，含各
    候选被拒原因报告）。switched/failed 同时经 tool_calls 合成条目落库。"""
    type: str  # "fallback"
    phase: str  # "searching" | "switched" | "failed"
    detail: str
    from_model: Optional[str]
    to_model: Optional[str]
    reason: Optional[str]  # "quota" | "transient"
    report: List[Dict[str, str]]  # [{"label", "reason"}]（failed 时）


ChatQueueEvent = Union[
    TokenEvent, ToolCallEvent, ToolResultEvent, AskEvent, ToastEvent, ErrorEvent,
    UsageEvent, DoneEvent, ThinkingEvent, InterjectAckEvent, InterjectReportEvent,
    UserSeqEvent, FallbackEvent, CacheMissEvent, ProgressEvent,
]

#: 消费侧已知的全部事件类型（未知类型应记 warning，不得静默丢弃）
KNOWN_EVENT_TYPES = frozenset(
    {"token", "tool_call", "tool_result", "ask", "toast", "compact", "error", "usage",
     "done", "thinking", "interject_ack", "interject_report", "user_seq", "fallback",
     "cache_miss", "progress"}
)


def token_event(text: str) -> TokenEvent:
    return {"type": "token", "text": text}


def fallback_event(
    phase: str,
    detail: str = "",
    *,
    from_model: Optional[str] = None,
    to_model: Optional[str] = None,
    reason: Optional[str] = None,
    report: Optional[List[Dict[str, str]]] = None,
) -> FallbackEvent:
    """兜底切换进度（ADR-0061）：phase 同 planify FALLBACK_PHASE_*。"""
    ev: FallbackEvent = {
        "type": "fallback", "phase": phase, "detail": detail,
        "from_model": from_model, "to_model": to_model, "reason": reason,
        "report": report or [],
    }
    return ev


def tool_call_event(
    tool_use_id: str, name: str, input_data: Dict[str, Any], is_complete: bool = True
) -> ToolCallEvent:
    return {
        "type": "tool_call",
        "tool_use_id": tool_use_id,
        "name": name,
        "input": input_data,
        "is_complete": is_complete,
    }


def tool_result_event(
    tool_use_id: str,
    name: str,
    output: str,
    is_error: bool = False,
    duration_ms: Optional[int] = None,
) -> ToolResultEvent:
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "name": name,
        "output": output,
        "is_error": is_error,
        "duration_ms": duration_ms,
    }


def ask_event(request_id: str, questions: List[Dict[str, Any]]) -> AskEvent:
    return {"type": "ask", "request_id": request_id, "questions": questions}


def toast_event(level: str, detail: str) -> ToastEvent:
    return {"type": "toast", "level": level, "detail": detail}


def compact_event(
    phase: str,
    detail: str = "",
    pre_tokens: Optional[int] = None,
    post_tokens: Optional[int] = None,
) -> CompactEvent:
    """回合末自动压缩进度（ADR-0056）：phase="start" | "done"。

    前端据此弹不可关闭的模态进度框（start → running spinner；
    done → 压缩结果 + 用户点「完成」关闭）。"""
    ev: CompactEvent = {"type": "compact", "phase": phase, "detail": detail}
    if pre_tokens is not None:
        ev["pre_tokens"] = pre_tokens
    if post_tokens is not None:
        ev["post_tokens"] = post_tokens
    return ev


def thinking_event(delta: str) -> ThinkingEvent:
    return {"type": "thinking", "delta": delta}


def user_seq_event(seq: int) -> UserSeqEvent:
    """本轮 message_user 落库 seq（回退锚点即时绑定，ADR-0027 补口）。"""
    return {"type": "user_seq", "seq": seq}


def cache_miss_event(
    hit_ratio: float,
    cache_read: int,
    total_input: int,
    baseline_input: int,
    reason: str = "expired",
) -> CacheMissEvent:
    """前缀缓存失效标记（仅当轮 SSE，不落库——刷新/切会话后消失）。"""
    return {
        "type": "cache_miss",
        "hit_ratio": round(float(hit_ratio), 4),
        "cache_read": int(cache_read),
        "total_input": int(total_input),
        "baseline_input": int(baseline_input),
        "reason": reason,
    }


def progress_event(
    tokens: int,
    elapsed_sec: float,
    phase: str = "generating",
    *,
    round_tokens: int | None = None,
    round_elapsed_sec: float | None = None,
    model: str | None = None,
    model_label: str | None = None,
    thinking_depth: str | None = None,
) -> ProgressEvent:
    """生成进度心跳（仅当轮 SSE，不落库——长生成期间给界面存活信号）。

    round_* 为整回合累计口径，有则透传；无则不出键（前端回退调用级字段）。
    model / model_label 同理：有则透传（前端占位行优先 model_label，再 model），
    无则不出键。thinking_depth（2026-12-25）：本次调用 Provider 的思考深度档位，
    前端在模型 label 后拼「（高思考/中思考/低思考/无思考/默认）」，无则不出键。"""
    ev: ProgressEvent = {
        "type": "progress",
        "tokens": int(tokens),
        "elapsed_sec": round(float(elapsed_sec), 1),
        "phase": phase,
    }
    if round_tokens is not None:
        ev["round_tokens"] = int(round_tokens)
    if round_elapsed_sec is not None:
        ev["round_elapsed_sec"] = round(float(round_elapsed_sec), 1)
    if model:
        ev["model"] = str(model)
    if model_label:
        ev["model_label"] = str(model_label)
    if thinking_depth:
        ev["thinking_depth"] = str(thinking_depth)
    return ev


def done_event(reason: str) -> DoneEvent:
    return {"type": "done", "reason": reason}


def interject_ack_event(question: str, tool_use_id: str) -> InterjectAckEvent:
    """插话送达确认（ADR-0048）：question 回显供前端建卡。"""
    return {
        "type": "interject_ack",
        "question": question,
        "tool_use_id": tool_use_id,
    }


def interject_report_event(tool_use_id: str, text: str) -> InterjectReportEvent:
    """插话汇报全文（ADR-0048）：一次性推送。"""
    return {"type": "interject_report", "tool_use_id": tool_use_id, "text": text}


def error_event(detail: str) -> ErrorEvent:
    return {"type": "error", "detail": detail}


def usage_event(usage: Dict[str, Any], context_window: int) -> UsageEvent:
    """usage 四字段（runner 透传）+ 宿主侧补充的 context_window。"""
    return {
        "type": "usage",
        "input_tokens": int(usage.get("input_tokens", 0)),
        "output_tokens": int(usage.get("output_tokens", 0)),
        "cache_creation_input_tokens": int(usage.get("cache_creation_input_tokens", 0)),
        "cache_read_input_tokens": int(usage.get("cache_read_input_tokens", 0)),
        "context_window": int(context_window),
    }
