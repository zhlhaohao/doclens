#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
流式代理运行器

基于 LLMProvider 流式接口的代理运行器，支持实时输出推理过程。
"""

from __future__ import annotations

import asyncio
import enum
import json
import logging
import threading
import time
import uuid
from contextlib import aclosing
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..core.llm.trace import LLMTracer
from ..core.llm.types import ToolUseBlock  # noqa: F401  (Tool 转换收敛到 tools.basic.to_tool_defs)
from ..core.logging_config import data_dirname
from ..prompts import BASE_PROMPT_VARIANTS
from ..tools.basic import to_tool_defs
from .emitter import EventEmitter, SSEEmitter
from .types import (
    FALLBACK_PHASE_FAILED,
    FALLBACK_PHASE_SEARCHING,
    FALLBACK_PHASE_SWITCHED,
    FallbackCandidate,
    FallbackResolver,
    StreamEvent,
    StreamEventType,
    StreamingConfig,
    ToolCallState,
)
from .waiter import GlobalResponseWaiter, get_global_waiter
from .interjection import interjection_ack_message, interjection_message
from ..skills.access_state import (
    get_current_session_id,
    reset_current_session_id,
    set_current_session_id,
)
from ..tools.guard import (
    ACTION_CONFIRM,
    GUARD_TIMEOUT_SECONDS,
    classify_tool_call,
    denied_message,
    make_guard_question,
    parse_grant_response,
    record_grant,
)
from ..tools.user_interaction import CHAT_ASK_RESULT_PREFIX

logger = logging.getLogger(__name__)


# head-context 注入消息的标记（公共常量：宿主落库/回放时靠它识别注入消息对）
CONTEXT_MARKER = "The following skills are available for use with the Skill tool"

# === 工具轮次预算（防死循环熔断）常量与纯函数（2026-09-18）===
# 轮询等待工具：返回 RUNNING_PREFIX 前缀 = 后台任务未完成（前缀是
# background_manager 导出的契约常量，输出文案其余部分可自由演化）。
# 等待 ≠ 检索不收敛，纯轮询轮不计入轮次预算——否则长构建期间正常
# 轮询会误触熔断，模型被「如实作答」提醒逼成「未找到/失败」的错误收场。
from ..managers.background_manager import RUNNING_PREFIX  # noqa: E402

_POLL_TOOL_NAME = "check_background"
# 连续同参调用轮数达到该值 → 真死循环形态，立即注入针对性提醒（不等软阈值）
_IDENTICAL_ROUNDS_LIMIT = 3

# 框架内建的通用文件读取工具。宿主业务工具（知识库检索、任务等待等）通过
# StreamingConfig.parallel_safe_tools 注入；主循环不得按具体业务工具名特判。
_PARALLEL_SAFE_TOOLS = frozenset({"read_file", "grep", "glob"})


def find_named_file(directory: Path, name: str):
    """在目录里按大小写不敏感定位文件名，返回路径或 None。

    精确大小写命中优先；否则取第一个 casefold 相同的常规文件。目录不存在
    /不可读返回 None。目的：Windows 下 NTFS 天然不区分大小写，Linux/APFS
    区分——不这样做同一份配置在 Linux 上会被静默忽略。
    """
    try:
        exact = directory / name
        if exact.is_file():
            return exact
        lowered = name.casefold()
        for child in directory.iterdir():
            if child.name.casefold() == lowered and child.is_file():
                return child
    except OSError:
        return None
    return None

# 画图指引（2026-12-07）：头部注入，紧跟临时文件指引。两条出图路线——
# 结构/关系图走 mermaid 围栏（宿主前端渲染成图，不落盘）；数据/统计图走
# 脚本出 PNG 到会话临时目录，回答里用相对路径引用（宿主前端内联显示）。
# 措辞中性：不假定具体宿主，不出现宿主名；图型白名单与 label 加引号是
# 前端容错的「防」层——mermaid 没有执行环境，报错只能在前端，源头少错
# 比事后送回模型修便宜得多。
DIAGRAM_GUIDANCE = (
    "<system-reminder>\n"
    "# Diagrams\n\n"
    "回答需要配图时，按下列情形**主动**配图，不必等用户要求：\n"
    "- 比较 3 个及以上方案的多个维度 → 对比表或分组柱状图\n"
    "- 描述有分支 / 并行 / 回路的流程 → ```mermaid flowchart\n"
    "- 描述 2 个以上角色之间的多次交互 → ```mermaid sequenceDiagram\n"
    "- 展示数值数据、趋势、占比、分布 → 写 python 脚本用 matplotlib 出图"
    "（数据点少于 5 个时优先用表格）\n"
    "- 解释有层次或分类的概念体系 → ```mermaid mindmap\n"
    "\n"
    "不画的情形：少于 3 个节点的线性流程；单纯列举；用户问的是简单事实。\n"
    "一张图配一段解释，不要只丢图不解释。\n"
    "\n"
    "具体写法按内容选路线：\n"
    "- 结构 / 流程 / 时序 / 依赖关系 → 用 ```mermaid 围栏直接写在回答里"
    "（前端会渲染成图）。只允许三种图型：flowchart、sequenceDiagram、mindmap。"
    "节点 id 用英文或数字，显示文字用中文；文字含括号、逗号、冒号、引号等"
    "特殊字符时**必须**用双引号包住，如 `A[\"检索 (FTS5)\"]`。不要写 `graph TD`，"
    "用 `flowchart TD`。\n"
    "- 数据 / 函数 / 统计图（折线、柱状、散点、饼、热力图等）→ 写 python 脚本"
    "到临时目录并用 matplotlib（`matplotlib.use(\"Agg\")`）出 PNG，保存在同一"
    "临时目录；中文需设 `plt.rcParams[\"font.sans-serif\"] = [\"Microsoft YaHei\", "
    "\"SimHei\"]` 防方块。回答里用 markdown 图片语法引用该 PNG 的**相对工作目录"
    "路径**（即上面的临时目录路径），前端会直接内联显示；不要用绝对路径。\n"
    "</system-reminder>"
)


def _poll_backoff_s(consecutive_polls: int, initial_s: float, max_s: float) -> float:
    """第 consecutive_polls 次连续纯轮询后的等待秒数（指数退避封顶 max_s）。

    initial_s=0 → 恒 0（关闭退避，测试注入）。
    """
    if consecutive_polls <= 0 or initial_s <= 0:
        return 0.0
    return min(initial_s * (2 ** (consecutive_polls - 1)), max_s)


def _is_pure_poll_round(calls: List[Tuple[str, dict, str]]) -> bool:
    """本轮是否为纯轮询等待：全部调用为 check_background 且均处 running 态。"""
    return bool(calls) and all(
        name == _POLL_TOOL_NAME and output.startswith(RUNNING_PREFIX)
        for name, _input, output in calls
    )


def _is_wait_round(calls: List[Tuple[str, dict, str]]) -> bool:
    """本轮是否为「等待轮」：shell 调用全部以 sleep 打头（可附带探测命令）。

    与 check_background 纯轮询同属合法等待，只是换了载体（bash sleep 等
    外部进程产出）。判据从宽：command 首个 token 是 sleep 即认定（LLM 写
    `sleep 60 && wc -l x` 的意图无歧义）；多工具轮只要混入任何非 sleep
    打头的 shell 调用即不算等待轮。
    """
    if not calls:
        return False
    for name, input_data, _output in calls:
        if name not in ("bash", "powershell"):
            return False
        cmd = str(input_data.get("command", "")).strip()
        first = cmd.split()[0] if cmd.split() else ""
        if first not in ("sleep", "timeout", "Start-Sleep", "ping"):
            return False
    return True


def _round_signature(calls: List[Tuple[str, dict, str]]) -> tuple:
    """轮次工具签名：(工具名, 规范化参数 JSON) 序列——同签名 = 同参重复调用。"""
    return tuple(
        (
            name,
            json.dumps(
                input_data, sort_keys=True, ensure_ascii=False, default=str
            ),
        )
        for name, input_data, _output in calls
    )


def is_retryable_llm_error(e: BaseException) -> bool:
    """LLM 调用是否值得退避重试（瞬时 429/网络抖动，2026-11-01 P2）。

    判定口径的唯一真相源在 :mod:`planify.core.llm.retry_policy`
    （主代理与子代理共用，2026-11-18）——本函数保留为历史入口的薄封装。
    """
    from ..core.llm.retry_policy import is_retryable_llm_error as _impl

    return _impl(e)


def fallback_trigger_reason(e: BaseException) -> Optional[str]:
    """异常是否触发兜底切换；返回触发原因码，不触发返回 None（ADR-0061）。

    - ``"quota"``：额度耗尽（套餐窗口上限 / 余额不足）——直接触发；
    - ``"transient"``：瞬时限流 / 网络 / 5xx——**重试耗尽后**才触发，
      调用方在退避循环放弃时才调用本函数，此时传来的即可重试异常；
    - ``None``：配置类错误（鉴权 / 模型不存在 / 参数 / 内容审查）——
      静默换模型会把配置问题藏起来，不切换。

    配置错误与瞬时错误的区分即 ``is_retryable_llm_error``（其口径里
    额度耗尽已归「不可重试」，故须先判额度再判瞬时）。
    """
    from ..core.llm.retry_policy import (
        is_quota_exhausted_llm_error as _quota,
        is_retryable_llm_error as _retryable,
    )

    try:
        if _quota(e):
            return "quota"
        if _retryable(e):
            return "transient"
    except Exception:  # noqa: BLE001 — 分类器异常不得阻断回合
        logger.debug("兜底触发判定失败，按不切换处理", exc_info=True)
    return None


#: 中途切换注入消息的包裹标签（与 user-interjection 注入惯例一致）
MODEL_SWITCH_TAG = "model-switch"


def model_switch_message() -> str:
    """中途切换时注入给新模型的 user 消息（ADR-0061 §5）。

    上一条 assistant 回复是半截（原模型额度耗尽中断），已原样进历史；
    本消息告知新模型从头完整重答。user 角色（非 assistant 结尾）——与
    interjection_ack 同因：thinking 模式端点拒绝以 assistant 结尾的请求。
    """
    return (
        f"<{MODEL_SWITCH_TAG}>\n"
        "上一条回复因模型切换而中断，内容不完整。请忽略那条半截回复，"
        "从头完整地重新回答用户最近的请求；如需继续调用工具，照常进行。\n"
        f"</{MODEL_SWITCH_TAG}>"
    )


def _refresh_or_insert_context(
    messages: List[Dict], marker: str, new_content: str
) -> None:
    """刷新 messages 开头的 skill-context 消息。

    在前 6 条里找带 marker 的 user 消息则原地替换（新建 dict，不改原对象）；
    否则 insert 到开头并补一条 assistant 'Noted.'。
    """
    for i, msg in enumerate(messages[:6]):
        content = msg.get("content")
        if (
            msg.get("role") == "user"
            and isinstance(content, str)
            and marker in content
        ):
            messages[i] = {**msg, "content": new_content}
            return
    messages.insert(0, {"role": "user", "content": new_content})
    messages.insert(1, {"role": "assistant", "content": "Noted."})


class ProgressTicker:
    """生成进度心跳（2026-12-07）：长生成期间按时间节流发 progress 事件。

    公共类（模块级非下划线）：测试与宿主可复用，见 CLAUDE.md 规则 2。

    事故背景：一次调用生成 7.7 万 token（几乎全是 thinking）耗时十几分钟，
    而多数端点不透传 thinking 增量、正文又缓冲到 done 才推——界面近乎静止，
    用户误判系统挂起并插话。本 ticker 让宿主能显示「已生成 N tokens · M 秒」。

    口径说明：
    - tokens 是**估算**（已收增量字符数 ÷4，ASCII 口径，与 estimate_tokens
      同量级），真实 output_tokens 调用结束才由 usage 给出——但足以传达
      「在动、动了多少」的存活信号；
    - **时间节流**（默认 3s）：只在「距上次发射 ≥ interval」时发，事件量与
      生成长度无关，长生成也不会刷爆 SSE；
    - emitter 无 emit_progress（旧宿主/鸭子类型）时静默跳过；
    - 首个事件不立即发（避免短调用白推一条）——只有累计到 interval 才发。
    - **回合累计**（2026-12-08）：``tokens`` / ``elapsed_sec`` 是**本次调用**
      口径（工具链每次重新调用都从 0 起），宿主占位行若直接显示会在工具
      轮之间「归零复位」。传入 ``round_chars_base`` / ``round_t0`` 可让事件
      额外携带 ``round_tokens`` / ``round_elapsed_sec``（本回合所有调用累计），
      宿主展示层用累计口径即不复位。
    - ``model``（2026-12-23）：本次调用实际 model id（构造时取 runner 当前
      ``self.model``，兜底切换后新 ticker 自然带新值）；宿主占位行据此显示
      真实调用模型而非激活预设名。None 不携带。
    - ``model_label``：对应的用户可见名（预设名，宿主注入；兜底切换后为候选
      label）。有则宿主优先展示它，缺省退回 model。
    - ``thinking_depth``：本次调用实际 Provider 的思考深度档位（取自
      ``self.provider.thinking_depth``，2026-12-25），宿主占位行据此显示
      「模型label（高思考/中思考/低思考/无思考/默认）」。None/空串不携带。
    """

    __slots__ = (
        "_emitter", "_interval", "_chars", "_t0", "_last", "_phase",
        "_round_chars_base", "_round_t0", "_model", "_model_label",
        "_thinking_depth",
    )

    def __init__(
        self,
        emitter: Any,
        interval: float = 3.0,
        round_chars_base: int = 0,
        round_t0: Optional[float] = None,
        model: Optional[str] = None,
        model_label: Optional[str] = None,
        thinking_depth: Optional[str] = None,
    ) -> None:
        self._emitter = emitter
        self._interval = interval
        self._chars = 0
        self._t0 = time.monotonic()
        self._last = self._t0
        self._phase = "generating"
        # 回合累计基线：调用方维护「此前所有调用已累计字符数」与「回合起点」
        self._round_chars_base = int(round_chars_base)
        self._round_t0 = self._t0 if round_t0 is None else float(round_t0)
        # 本次调用实际使用的 model id（2026-12-23）：兜底切换会改 self.model，
        # 每次调用新建 ticker 时取当前值——宿主占位行据此显示真实模型而非
        # 激活预设名。None 不携带（宿主回退 status.model_name）。
        self._model = model
        # 对应的用户可见名（预设名，宿主注入）：有则优先于裸 model id 展示。
        self._model_label = model_label
        # 本次调用实际 Provider 的思考深度档位：兜底切换后新 Provider 自带档位。
        self._thinking_depth = thinking_depth or None

    @property
    def chars(self) -> int:
        """本次调用已收累计字符数（调用方在调用结束后加到回合基线）。"""
        return self._chars

    async def feed(self, n_chars: int, phase: str = "generating") -> None:
        """累加增量字符数；达到节流间隔则发一次 progress。"""
        if n_chars <= 0:
            return
        self._chars += n_chars
        if phase != self._phase:
            self._phase = phase
        now = time.monotonic()
        if now - self._last < self._interval:
            return
        self._last = now
        emit = getattr(self._emitter, "emit_progress", None)
        if emit is None:
            return
        try:
            await emit(
                tokens=max(1, self._chars // 4),
                elapsed_sec=now - self._t0,
                phase=self._phase,
                round_tokens=max(1, (self._round_chars_base + self._chars) // 4),
                round_elapsed_sec=now - self._round_t0,
                model=self._model,
                model_label=self._model_label,
                thinking_depth=self._thinking_depth,
            )
        except Exception:  # noqa: BLE001
            # 进度心跳是纯展示层信号，绝不能因宿主实现问题中断主流程
            pass


class StreamingAgent:
    """
    流式代理类

    管理流式代理状态和执行循环。
    使用 provider.astream() 实现流式输出（归一化事件，async 客户端不阻塞事件循环）。
    """

    def __init__(
        self,
        client: Any,
        model: str,
        tools: List[Dict],
        tool_handlers: Dict[str, Any],
        emitter: EventEmitter,
        config: Optional[StreamingConfig] = None,
        waiter: Optional[GlobalResponseWaiter] = None,
        todo_manager: Optional[Any] = None,
        bg_manager: Optional[Any] = None,
        bus: Optional[Any] = None,
        skills_loader: Optional[Any] = None,
        logger_instance: Optional[logging.Logger] = None,
        runtime: Optional[Any] = None,
        interrupt_event: Optional[threading.Event] = None,
        system_prompt_extra: Optional[str] = None,
        tracer: Optional[LLMTracer] = None,
        fallback_resolver: Optional[FallbackResolver] = None,
        fallback_base_label: Optional[str] = None,
        model_display_label: Optional[str] = None,
        base_prompt: str = "default",
        scratch_dir: Optional[str] = None,
        pending_work_check: Optional[Callable[[], str]] = None,
    ):
        """
        初始化流式代理。

        Args:
            client: LLM Provider 实例（实际类型为 LLMProvider）
            model: 模型名称
            tools: 工具定义列表
            tool_handlers: 工具处理器字典
            emitter: 事件发射器
            config: 流式配置
            waiter: 用户响应等待器
            todo_manager: Todo 管理器
            bg_manager: 后台管理器
            bus: 消息总线
            skills_loader: 技能加载器
            logger_instance: 日志记录器
            runtime: AgentRuntime 实例
            system_prompt_extra: 宿主应用注入的额外 system prompt 段（可选，
                领域策略如知识库优先由宿主经此注入，planify 自身保持通用）
            tracer: LLM 追踪器（可选，按会话创建；None 即不落盘）
            fallback_resolver: 兜底模型解析器（可选，ADR-0061）。宿主注入的
                「主模型不可用时下一个该用谁」决策方；None = 不做兜底切换
                （CLI/TUI 等未接线宿主行为不变）
            fallback_base_label: 主模型的用户可见名（可选）。兜底切换通知里
                「从谁切走」的标签——与 resolver 给出的候选 label 同口径
                （宿主的预设名），宿主前端据此判定「激活预设是否已换」。
                None 时退回 model 字符串（机制层不知道宿主预设）。
            model_display_label: 主模型的**纯展示名**（可选，2026-12-23）——
                progress 事件 ``model_label`` 的轮首值，供宿主占位行显示
                「正在回答的模型」。与 fallback_base_label 分开：后者服务切换
                通知与「激活预设是否已换」比对，宿主可往里拼 model id；本字段
                只放用户起的名字。None 时事件退回候选 display_name / label / 裸 model id。
            base_prompt: 基础提示词变体（``prompts.BASE_PROMPT_VARIANTS``）。
                ``"default"`` = 现状；``"minimal"`` = 面向无人值守工作代理的
                精简变体（剔除任务管理/技能加载/向人提问引导；头部注入同步
                精简——不注技能清单与全局 AGENTS.md）。未知值回落 default。
            pending_work_check: 「本回合是否还有未完成的工作」判定回调（可选）。
                宿主注入的策略：返回**非空字符串** = 仍有未完成项，串即给模型的
                纠正提示（应说明还剩什么、该继续做什么）；返回空串 / None = 可以结束。
                runner 在模型产出纯文字终答时调用它——非空则把回合拉回循环
                （与 ``bg_manager`` 的退出护栏同构，见退出点）。None = 不检查
                （CLI/TUI 等未接线宿主行为不变）。
            scratch_dir: 临时文件目录（可选，相对工作目录的路径）。指定后
                头部注入的「临时文件」指引指向该目录而非默认的
                ``<数据目录>/tmp/<session_id>/``——供宿主把工作代理的临时
                文件约束在其可写范围内。None = 默认行为。
        """
        self.client = client
        # provider 是 client 的别名（LLMProvider 抽象接口），
        # 所有调用点已迁移到 provider.*。self.client 保留作为兼容字段。
        self.provider = client
        self.model = model
        # 兜底切换（ADR-0061）：resolver 由宿主注入；当前所用模型的用户
        # 可见名（toast / 时间线用），None 时退回 model_id
        self.fallback_resolver = fallback_resolver
        self.fallback_base_label = fallback_base_label
        self._fallback_label: Optional[str] = None
        # 占位行展示名（2026-12-23）：轮首 = 宿主注入的纯展示名，切换后 =
        # 候选 display_name（宿主可选提供）→ 候选 label。与 _fallback_label
        # 分开记账：后者是切换通知口径，宿主可能往里拼 model id。
        # *_init 保留初值供每轮 run_stream 开头复位（CLI/TUI 复用实例）
        self._model_display_label_init = (model_display_label or "").strip() or None
        self._model_display_label = self._model_display_label_init
        # 回合内切换记录：[(from_label, to_label, reason)]——宿主轮末读取
        # 落时间线（planify 不感知存储）
        self.fallback_switches: List[Tuple[str, str, str]] = []
        # 本回合已试过的候选 model_id（resolver 契约：每候选至多一次；
        # runner 负责记账并透传 tried，实现方据此排除）
        self._fallback_tried: List[str] = []
        # 本次调用已流出的正文（中途切换修补用，见 _take_partial_text）
        self._streamed_text: str = ""
        self.tools = tools
        self.tool_handlers = tool_handlers
        self.emitter = emitter
        self.config = config or StreamingConfig()
        self.waiter = waiter or get_global_waiter()
        self.todo_mgr = todo_manager
        self.bg_manager = bg_manager
        self.bus = bus
        self.skills = skills_loader
        self.logger = logger_instance or logger
        self.runtime = runtime
        self._interrupt_event = interrupt_event
        self._system_prompt_extra = system_prompt_extra
        # 基础提示词变体 / 宿主指定的临时目录（ADR-0064 中性扩展；默认不变）
        self.base_prompt = base_prompt if base_prompt in BASE_PROMPT_VARIANTS else "default"
        self.scratch_dir = scratch_dir        # LLM 追踪（调试/缓存命中率观测）：由调用方按会话创建，None 即不落盘
        self.tracer = tracer
        # 未完成工作判定（宿主策略注入）：纯文字终答时仍有未完成项 → 拉回循环
        self.pending_work_check = pending_work_check

        # 本轮消息起点下标（run_stream 内全部头部/尾部注入完成、追加 user
        # query 之后记录）：web 链路落库 raw_messages 时以此切片。
        # 不能用调用方在 run_stream 前捕获的 len(messages)——头部注入
        # （_refresh_or_insert_context 无 marker 时 insert 消息对）会把
        # 既有消息整体后移，旧下标切片会漏进上一轮末尾的消息（孤儿
        # tool_result → OpenAI 兼容后端 400）。
        self.round_start_index: Optional[int] = None

        # 压缩事件打标（宿主轮末读取持久化，planify 不感知存储）：
        # - last_compaction：本轮最后一次 auto compact 的结果，形状
        #   {"messages": [压缩后消息序列], "pre_tokens": 压缩前估算 token}；
        #   同轮多次压缩自然覆盖（前一次已被后一次摘要）。
        # - round_cleared_tool_use_ids：本轮 microcompact 实际清理的
        #   tool_use_id 累积（循环每转幂等，"[cleared]" 长度<100 不重复清理）。
        # 均在 run_stream 开头重置（CLI/TUI 复用实例时防串轮）。
        self.last_compaction: Optional[Dict[str, Any]] = None
        self.round_cleared_tool_use_ids: List[str] = []

        # 工具调用状态追踪
        self._tool_call_states: Dict[int, ToolCallState] = {}

        # 延迟导入压缩模块和提示词构建器（必需组件，导入失败应直接报错）
        from ..context import (
            estimate_tokens,
            estimate_tokens_with_usage,
            microcompact,
            auto_compact,
            aauto_compact,
        )
        from ..context.compact import MICROCOMPACT_GATE_RATIO, summary_input_budget
        from ..prompts import SystemPromptBuilder

        self._estimate_tokens = estimate_tokens
        self._estimate_tokens_with_usage = estimate_tokens_with_usage
        self._summary_input_budget = summary_input_budget
        self._microcompact = microcompact
        self._auto_compact = auto_compact
        # 事件循环上直跑必须用异步压缩（同步 chat 会阻塞整个 loop 数秒~数十秒）
        self._aauto_compact = aauto_compact
        self._microcompact_gate_ratio = MICROCOMPACT_GATE_RATIO
        self._prompt_builder = SystemPromptBuilder()

        # usage-based token 估算基线（借鉴 Claude Code 的
        # tokenCountWithEstimation——其注释标注为 autocompact 阈值判断的
        # canonical 口径）：(total_input, request_messages_len) = 最近一次
        # LLM 调用的实测总输入（input + cache_read + cache_creation，含
        # system prompt 与工具表，真实 tokenizer 计数）及该次请求的
        # messages 长度。此后新增消息按 ÷4 估增量——误差限增量部分而非
        # 全历史，且补上纯 ÷4 不含 system/工具表的盲区。
        # 失效条件：auto_compact 整体替换历史（见压缩分支）；suppress_tools
        # 的终答调用不更新（tools 置空会使 total_input 偏小）。
        self._usage_baseline: Optional[Tuple[int, int]] = None

        # 生成进度回合累计（2026-12-08）：ProgressTicker 按次调用，这里维护
        # 跨调用的累计字符数与回合起点，事件携带 round_tokens / round_elapsed_sec
        # 供宿主占位行显示；run() 每轮重置（CLI/TUI 复用实例时按轮隔离）。
        self._round_progress_chars = 0
        self._round_progress_t0 = time.monotonic()

    def get_system_prompt(self) -> str:
        """
        获取系统提示词。

        Returns:
            系统提示词字符串
        """
        workdir = "."
        if self.runtime:
            workdir = str(self.runtime.config.workdir)
        elif self.config:
            workdir = getattr(self.config, "workdir", ".")

        # logger.info("System prompt start generate:\n")

        prompt = self._prompt_builder.get(
            workdir,
            agent_type="streaming",
            extra_prompt=self._system_prompt_extra,
            variant=self.base_prompt,
        )
        # logger.info(f"System prompt:\n{prompt}")
        return prompt

    def _inject_head_context(self, messages: List[Dict], session_id: str) -> None:
        """重建/刷新头部 skill-context 消息对（可重入）。

        每轮 run_stream 开头调用；auto compact 把历史整体替换后也重新
        调用（压缩吃掉头部注入，本轮后续循环需要 KB 指导在场）。
        内容三部分（均稳定部分）：skills 描述清单 + 全局 AGENTS.md + 临时文件
        工作区指引——已加载 skill body 不放这里（见
        _inject_loaded_skill_bodies）。
        """
        context_parts: List[str] = []

        # 精简变体（无人值守工作代理）：不注 AGENTS.md（交互式对话助手的用户
        # 上下文）；技能清单仍注入——技能按需加载，清单是代理感知可用技能的
        # 唯一渠道（清单内容由宿主的 skills_loader 决定，宿主可按白名单过滤）。
        minimal = self.base_prompt == "minimal"

        # 1. skills descriptions（稳定：仅安装/卸载技能时变化；含技能根目录事实，
        #    恒非空——空清单也注入目录，防对话安装时装错地方）
        if self.skills:
            desc_text = self.skills.descriptions()
            if desc_text:
                context_parts.append(
                    "<system-reminder>\n"
                    "The following skills are available for use with the Skill tool:\n\n"
                    f"{desc_text}\n"
                    "</system-reminder>"
                )

        # 2. 全局 AGENTS.md 内容（精简变体跳过：无人值守代理不需要用户级对话上下文）
        # 只读家目录 ~/.{数据目录}/AGENTS.md（跨知识库通用的用户级指导）；
        # 不读 {workdir}/.{数据目录}/ 下的同名文件——知识库级指导走宿主注入的
        # CLAUDE.md/AGENTS.md（见 doclens.agent_prompt.kb_root_guidance）。
        agents_md_content = ""
        if minimal:
            pass
        elif self.runtime and self.runtime.config.assets_dir:
            # 框架 legacy REPL 装配（RuntimeManager）显式指定 assets 目录时，
            # 只读该目录下的 AGENTS.md（doclens 官方装配根不传 assets_dir，不走此支）
            agents_md_path = find_named_file(self.runtime.config.assets_dir, "AGENTS.md")
            if agents_md_path is not None:
                agents_md_content = agents_md_path.read_text(encoding="utf-8")
        else:
            global_agents_md = find_named_file(Path.home() / data_dirname(), "AGENTS.md")
            if global_agents_md is not None:
                agents_md_content = global_agents_md.read_text(encoding="utf-8")

        if agents_md_content:
            context_parts.append(
                "<system-reminder>\n"
                "As you answer the user's questions, you can use the following context:\n"
                f"{agents_md_content}\n"
                "</system-reminder>"
            )

        # 3. 临时文件工作区指引（仅 prompt 软引导，工具层不做硬重定向）：
        # 临时脚本写到 <数据目录>/tmp/<session_id>/（或宿主指定的 scratch_dir），
        # 该目录由宿主应用负责从索引/监控中排除并定期清理。
        if session_id:
            context_parts.append(self._scratch_files_guidance(session_id))
            # 画图指引（2026-12-07）：交互式对话默认变体才注；minimal（无人值守
            # 工作代理）有自己的出图规则，不叠加。
            if not minimal:
                context_parts.append(DIAGRAM_GUIDANCE)

        if context_parts:
            combined = "\n\n".join(context_parts)
            if CONTEXT_MARKER not in combined:
                # 保证 marker 存在：否则 _refresh_or_insert_context 找不到旧消息，
                # 会每轮重复 insert 导致历史无限增长
                combined = f"{CONTEXT_MARKER}:\n\n(no skills)\n\n" + combined
            _refresh_or_insert_context(messages, CONTEXT_MARKER, combined)

    def _scratch_files_guidance(self, session_id: str) -> str:
        """临时文件指引段（仅 prompt 软引导，工具层不做硬重定向）。

        宿主指定 ``scratch_dir`` 时指向该目录（供工作代理把临时文件约束在
        可写范围内）；否则用默认的 ``<数据目录>/tmp/<session_id>/``。
        """
        if self.scratch_dir:
            tmp_rel = f"{self.scratch_dir}/{session_id}"
        else:
            tmp_rel = f"{data_dirname()}/tmp/{session_id}"
        return (
            "<system-reminder>\n"
            "# Temporary Files\n\n"
            f"为完成任务而临时生成并运行的代码/脚本文件，必须写入 `{tmp_rel}/` 目录"
            "（相对工作目录，不存在时用 write_file 直接写入即可，父目录会自动创建），"
            "并在该目录内运行；禁止把临时脚本写到知识库根目录或其他文档目录；"
            "运行产生的中间输出（日志、临时数据等）也放在该目录。\n"
            "只有用户明确要求保存的成果文件（文档、报告等）才可写入知识库的正常位置。\n"
            "</system-reminder>"
        )

    def _inject_loaded_skill_bodies(self, messages: List[Dict], session_id: str) -> None:
        """已加载 skill body → 尾部消息对注入（可重入）。

        每轮 run_stream 开头调用；auto compact 替换历史后也重新调用
        （压缩吃掉已注入的 skill body）。按 <loaded-skill name="...">
        marker 去重：web 层每轮从 DB 重建历史（不含注入消息），故每轮
        重注；若调用方复用返回的历史（含注入消息），marker 已在则跳过。
        """
        if self.skills and session_id and self.runtime:
            skill_state = getattr(self.runtime, "skill_access_state", None)
            if skill_state is not None:
                for name in sorted(skill_state.loaded_names(session_id)):
                    skill_marker = f'<loaded-skill name="{name}">'
                    already = any(
                        m.get("role") == "user"
                        and isinstance(m.get("content"), str)
                        and skill_marker in m["content"]
                        for m in messages
                    )
                    if already:
                        continue
                    body = self.skills.load(name)
                    if body and not body.startswith("Error:"):
                        messages.append({
                            "role": "user",
                            "content": (
                                "<system-reminder>\n"
                                f"{skill_marker}\n{body}\n</loaded-skill>\n"
                                "</system-reminder>"
                            ),
                        })
                        messages.append({"role": "assistant", "content": "Noted."})

    def _append_injection_ack(self, messages: List[Dict], text: str) -> None:
        """注入 user 通知后补合成 assistant 回执（仅 config.injection_ack 开启）。

        默认关闭（见 StreamingConfig.injection_ack）：合成回执会让请求以
        assistant 结尾，thinking 模式端点（DeepSeek / GLM 等）按 prefill 处理
        并要求回传该轮 thinking 块，而本框架有意丢弃 thinking 块 → 400。
        关闭时历史中可能出现连续 user 消息，Messages API 合并同角色消息，
        语义等价。
        """
        if self.config.injection_ack:
            messages.append({"role": "assistant", "content": text})

    async def run_stream(
        self,
        messages: List[Dict],
        user_message: str,
        session_id: str,
        images: Optional[List[Dict]] = None,
    ) -> List[Dict]:
        """
        流式运行代理循环。

        Args:
            messages: 消息历史列表。**注意：就地 mutate**（追加注入消息 /
                user query / assistant 响应 / tool_result），调用方若要保留
                入参原样需自行拷贝。
            user_message: 用户输入消息
            session_id: 会话 ID
            images: 本轮对话图片（可选，ADR-0034）。每项 ``{"data": base64,
                "media_type": str}``；有图时本轮 user 消息构造为 Anthropic
                块数组 ``[image×N, text]``（OpenAI-compat 由 provider 翻译），
                无图时保持纯字符串（既有路径零变化）。

        Returns:
            清理后的消息历史（只保留 user/assistant 文本消息，过滤 tool 链）。
            两种消费语义：
            - CLI/TUI 路径以返回值为下一轮输入（doclens run_query / planify cli.py）；
            - Web 路径（doclens chat.py）**丢弃返回值**——历史真相在宿主 SQLite，
              每轮从 DB 重建（tool_trace + message_ai_raw 成对回放）。
        """
        # 设置当前 session_id（供工具门禁/load_skill 标记使用）
        ctx_token = set_current_session_id(session_id)

        # 本轮压缩打标重置：last_compaction / 清理 id 累积按轮隔离
        # （chat.py 每请求新建实例天然隔离；CLI/TUI 复用 agent 时防串轮）
        self.last_compaction = None
        self.round_cleared_tool_use_ids = []
        # 生成进度回合累计（2026-12-08）：占位行显示的 token 数 / 秒表按
        # **整回合**累计，工具链多次调用之间不归零（调用级 tokens 仍单算）。
        self._round_progress_chars = 0
        self._round_progress_t0 = time.monotonic()
        # 兜底切换记账按轮隔离（CLI/TUI 复用实例时防串轮）。_fallback_label
        # 回到轮首主模型：宿主注入了可见名就用它（与候选 label 同口径），
        # 否则清空——上轮切到的兜底不得被当成本轮「从谁切走」
        self.fallback_switches = []
        self._fallback_tried = []
        base_label = (self.fallback_base_label or "").strip()
        self._fallback_label = base_label or None
        # 展示名回到轮首主模型（上轮切到的兜底不得沿用到本轮占位行）
        self._model_display_label = self._model_display_label_init

        # 每轮重建 skill-context（头部稳定部分 + 尾部已加载 skill body，
        # 两个注入方法均可重入——压缩管道替换历史后同样调用，见压缩分支）
        self._inject_head_context(messages, session_id)
        self._inject_loaded_skill_bodies(messages, session_id)

        # 添加用户 query（纯文本，不含 skills/AGENTS.md）。带图时构造为
        # Anthropic 块数组（image block 原生 / OpenAI-compat 由 provider 翻译）
        if images:
            blocks: List[Dict] = [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": img.get("media_type", "application/octet-stream"), "data": img.get("data", "")},
                }
                for img in images
                if isinstance(img, dict) and img.get("data")
            ]
            blocks.append({"type": "text", "text": user_message})
            messages.append({"role": "user", "content": blocks})
        else:
            messages.append({"role": "user", "content": user_message})
        # 全部注入（头部 context / 尾部 skill body）已完成，此后追加的才是
        # 本轮消息；记录起点供宿主落库切片（见 __init__ 注释）。
        self.round_start_index = len(messages) - 1

        system = self.get_system_prompt()
        loop_count = 0
        # 工具轮次预算状态（防死循环熔断，见循环内三机制注释）——纯轮内
        # 状态收为局部变量（作用域即隔离，CLI/TUI 复用实例天然不串轮）
        tool_rounds = 0  # 计数轮（纯轮询轮不计入）
        last_round_signature: Optional[tuple] = None
        identical_rounds = 0
        saw_pending_bg = False
        consecutive_poll_rounds = 0  # 连续纯轮询轮数（退避计算；非纯轮询清零）
        bg_turn_guard_corrections = 0  # 退出护栏纠正次数（限次防乒乓，见退出点）
        pending_work_corrections = 0   # 未完成工作护栏纠正次数（同上）
        # 结构化交卷：None=调查阶段；True=仅 required_terminal_tool 的交卷阶段。
        terminal_submission_phase = False
        terminal_submission_corrections = 0
        terminal_submission_recovered = False
        self.terminal_submission_status: Optional[str] = None
        full_text_output = ""

        try:
            while True:
                loop_count += 1
                self.logger.info(f"[StreamingAgent] 开始循环 #{loop_count}")

                # === 纯轮询退避（P3）===
                # 上一轮是纯轮询（全部 check_background 且 [running]）时，在
                # 下一轮 LLM 调用前等待：热轮询每轮都是真实 LLM 往返，长任务
                # 期间空转烧 token。等待可被中断（用户「停止」立即生效）；
                # 非纯轮询轮（有实质工具调用）不等待；config 置 0 关闭。
                if consecutive_poll_rounds > 0:
                    delay = _poll_backoff_s(
                        consecutive_poll_rounds,
                        self.config.poll_backoff_initial_s,
                        self.config.poll_backoff_max_s,
                    )
                    if delay > 0:
                        self.logger.info(
                            "[StreamingAgent] 纯轮询第 %d 轮，退避 %.0fs"
                            "（防热轮询空转）",
                            consecutive_poll_rounds, delay,
                        )
                        # 唤醒源（可在等待中提前结束，均只探测不消费）：
                        # - 中断（用户「停止」）
                        # - 插话槽位（ADR-0048：旁路询问应即刻处理）
                        # - 后台完成通知（后台任务跑完不该再干等退避秒数）
                        # 无任何唤醒源（CLI/TUI 无 bg manager、无会话槽位）时
                        # 保持整段单次等待，行为与旧路径一致。
                        from .interjection import (
                            get_interjection_slot,
                            has_interjection_slot,
                        )

                        _slot = (
                            get_interjection_slot(session_id)
                            if session_id and has_interjection_slot(session_id)
                            else None
                        )
                        if _slot is None and self.bg_manager is None:
                            if self._interrupt_event is not None:
                                # threading.Event.wait() 是同步阻塞调用，禁止在
                                # 参数位求值传给 wait_for——参数先于调用求值，事
                                # 件循环线程在 wait_for 生效前就被无限期阻塞
                                # （2026-10-10 GUI 全无响应 + 轮次不落库根因）。
                                # 丢进线程池并自带 timeout：interrupt 置位立即返回
                                # True（走下方中断检查点退出）；到时返回 False；
                                # 线程最多挂 delay 秒自行回收，不泄漏。
                                await asyncio.get_running_loop().run_in_executor(
                                    None, self._interrupt_event.wait, delay
                                )
                            else:
                                await asyncio.sleep(delay)
                        else:
                            remaining = delay
                            while remaining > 0:
                                wait_s = min(1.0, remaining)
                                remaining -= wait_s
                                if self._interrupt_event is not None:
                                    await asyncio.get_running_loop().run_in_executor(
                                        None, self._interrupt_event.wait, wait_s
                                    )
                                else:
                                    await asyncio.sleep(wait_s)
                                if _slot is not None and _slot.has_pending():
                                    self.logger.info(
                                        "[StreamingAgent] 退避被插话提前唤醒"
                                    )
                                    break
                                if (
                                    self.bg_manager is not None
                                    and self.bg_manager.has_pending_notifications()
                                ):
                                    self.logger.info(
                                        "[StreamingAgent] 退避被后台完成通知提前唤醒"
                                    )
                                    break

                # === 中断检查点（循环顶）===
                # 流式检查点（_stream_llm_call 内）覆盖不到「工具执行被
                # 中断 hook 击杀」的场景：shell 进程树被杀后工具立即返回，
                # 若不在此退出，会再发起一轮 LLM 调用（烧 token 后才断）。
                if self._interrupt_event and self._interrupt_event.is_set():
                    self.logger.info("[StreamingAgent] 工具执行后检测到中断，结束回合")
                    await self.emitter.emit_done(
                        session_id, None, reason="stopped"
                    )
                    return self._cleanup_messages(messages)

                # === 插话检查点（ADR-0048，宿主术语「插话 Interjection」）===
                # 生成中途的旁路询问：宿主经 HTTP 端点写入会话级单槽位，此处
                # （下一次 LLM 调用前）消费——注入模板消息 → suppress_tools
                # 调用产出纯文字汇报 → 循环继续原任务（回合不结束）。
                # 设计要点：
                # - 槽位**只查不建**（has→take）：宿主端点 submit 时才登记；
                #   此处惰性创建会让退避等待误入分段路径（CLI/TUI 行为漂移）；
                # - 不打断在飞步骤：注入点只在循环顶（本处），当前工具/流
                #   跑完自然送达；
                # - suppress_tools（工具表置空）使「只做文字汇报、不调工具」
                #   成为机制保证，不赌模型听话；汇报是真实 assistant 消息，
                #   随 raw_messages 自然落库回放（宿主回放层零改动）；
                # - 轮次预算不计插话轮（用户旁路 ≠ 任务收敛信号，计入会加速
                #   熔断惩罚插话）；同参签名天然不参与（无工具调用）；
                # - 不补合成 ack：汇报本身就是模型真实回复（user(插话) →
                #   assistant(汇报) 自然配对）；且 assistant 结尾会触发
                #   thinking 模式端点 prefill 400（DeepSeek 事故）。
                # - 汇报送达后追加 user 确认（interjection_ack_message）：
                #   汇报是真实 assistant 响应、已 append 进 messages，若
                #   直接 continue，下一请求以 assistant 结尾——thinking
                #   模式端点（DeepSeek）按 prefill 处理要求回传 thinking
                #   块 → 400（2026-11-06 循环 #15 事故）。无条件追加，
                #   无开关（补 user 无风险，与 injection_ack 的方向相反）。
                # - 汇报文本以 suppress_tools 调用的流式 text 事件正常推送
                #   （CLI/TUI 直接可见）；宿主 ChatEventEmitter 在此分支
                #   改道 interject_report 通道（不进正文 text_parts，防污染
                #   策展文本——详见宿主 _chat_emitter.py）。
                if session_id:
                    from .interjection import has_interjection_slot

                    if has_interjection_slot(session_id):
                        from .interjection import get_interjection_slot

                        _interject_text = get_interjection_slot(session_id).take()
                        if _interject_text:
                            self.logger.info(
                                "[StreamingAgent] 消费插话（suppress_tools 汇报）"
                            )
                            report_switch = getattr(
                                self.emitter, "begin_interjection", None
                            )
                            if report_switch is not None:
                                await report_switch(_interject_text)
                            messages.append(
                                {
                                    "role": "user",
                                    "content": interjection_message(_interject_text),
                                }
                            )
                            # 汇报调用：工具表置空 → 模型物理上无法调工具；
                            # stop_reason 不可能是 tool_use，直接 continue 回
                            # 循环顶（压缩管道 / bg / inbox / 正常 LLM 调用照旧）
                            #
                            # 墙钟上限（2026-10-23 事故）：汇报是额外一次 LLM
                            # 往返，端点静默挂起时会把原任务一起钉死（实测
                            # 200 OK 后 11.6 分钟零输出，整轮对话停顿）。超时
                            # 即放弃本次汇报、继续原任务——汇报是旁路信息，
                            # 不值得为它牺牲主任务。0 = 不限（测试/特殊端点）。
                            _report_timeout = getattr(
                                self.config, "interject_report_timeout_s", 120.0
                            )
                            try:
                                if _report_timeout and _report_timeout > 0:
                                    await asyncio.wait_for(
                                        self._stream_llm_call(
                                            messages, system, suppress_tools=True
                                        ),
                                        timeout=_report_timeout,
                                    )
                                else:
                                    await self._stream_llm_call(
                                        messages, system, suppress_tools=True
                                    )
                            except (asyncio.TimeoutError, TimeoutError):
                                self.logger.warning(
                                    "[StreamingAgent] 插话汇报超过 %.0fs 未完成，"
                                    "放弃本次汇报并继续原任务",
                                    _report_timeout,
                                )
                                await self._emit_notice_best_effort(
                                    f"插话汇报超过 {_report_timeout:.0f}s 未返回，"
                                    "已跳过（原任务继续）",
                                    level="error",
                                )
                            else:
                                # 汇报成功送达：追加 user 确认，把下轮请求
                                # 尾部从 assistant(汇报) 翻回 user——否则
                                # thinking 模式端点（DeepSeek）按 prefill
                                # 处理 → 400（见 interjection_ack_message）
                                messages.append(
                                    {
                                        "role": "user",
                                        "content": interjection_ack_message(),
                                    }
                                )
                            report_end = getattr(
                                self.emitter, "end_interjection", None
                            )
                            if report_end is not None:
                                await report_end()
                            continue

                # === 压缩管道（microcompact only；auto compact 已搬到回合末，
                # ADR-0056——压缩不打断任务，回合全程在完整上下文上执行）===
                # token 估算（usage-based：实测基线 + 增量 ÷4）算一次两用——
                # microcompact 门控与（回合末的）compact 阈值同源
                baseline = self._usage_baseline
                estimated = self._estimate_tokens_with_usage(
                    messages,
                    baseline[0] if baseline else None,
                    baseline[1] if baseline else None,
                )
                # 缓存友好：清理推迟到逼近 compact 阈值（默认 80%）才触发，
                # 避免历史中段单点突变打废整体前缀缓存（国产端点双倍代价）
                cleared = self._microcompact(
                    messages,
                    min_estimated_tokens=int(
                        self.config.compact_threshold * self._microcompact_gate_ratio
                    ),
                    estimated_tokens=estimated,
                )
                if cleared:
                    self.round_cleared_tool_use_ids.extend(cleared)

                # === 后台通知 ===
                if self.bg_manager:
                    notifs = self.bg_manager.drain()
                    if notifs:
                        txt = "\n".join(
                            f"[bg:{n['task_id']}] {n['status']}: {n['result']}"
                            for n in notifs
                        )
                        messages.append(
                            {
                                "role": "user",
                                "content": f"<background-results>\n{txt}\n</background-results>",
                            }
                        )
                        self._append_injection_ack(
                            messages, "Noted background results."
                        )

                # === 收件箱检查 ===
                if self.bus:
                    inbox = self.bus.read_inbox("lead")
                    if inbox:
                        messages.append(
                            {
                                "role": "user",
                                "content": f"<inbox>{json.dumps(inbox, indent=2)}</inbox>",
                            }
                        )
                        self._append_injection_ack(
                            messages, "Noted inbox messages."
                        )

                # === LLM 流式调用 ===
                if terminal_submission_phase:
                    # 交卷阶段物理移除调查工具，仅留结构化提交工具。
                    stop_reason = await self._stream_llm_call(
                        messages, system, suppress_tools=True,
                        force_answer_keep_tools=(self.config.required_terminal_tool,),
                    )
                else:
                    stop_reason = await self._stream_llm_call(messages, system)

                required_tool = self.config.required_terminal_tool
                if required_tool:
                    terminal_called = bool(messages and messages[-1].get("role") == "assistant") and any(
                        isinstance(block, dict)
                        and block.get("type") == "tool_use"
                        and block.get("name") == required_tool
                        for block in (messages[-1].get("content") or [])
                    )
                    if terminal_called:
                        # 只执行交卷工具；提交即结束，禁止再检索或追加文字总结。
                        # 参数合法性由 handler/schema 校验；非法提交不写入 catcher，
                        # 宿主随后给出一次独立交卷机会，不解析自然语言分数。
                        await self._execute_tools(messages)
                        self.terminal_submission_status = (
                            "recovered" if terminal_submission_recovered else "submitted"
                        )
                        await self._finalize_round_compaction(messages, session_id)
                        await self.emitter.emit_done(session_id, reason="submitted")
                        return self._cleanup_messages(messages)
                    if stop_reason != "tool_use":
                        if not terminal_submission_phase:
                            terminal_submission_phase = True
                            terminal_submission_corrections = 0
                            terminal_submission_recovered = True
                            self.logger.warning(
                                "[StreamingAgent] 未调用 %s，进入独立交卷阶段", required_tool,
                            )
                        elif terminal_submission_corrections < 1:
                            terminal_submission_corrections += 1
                        else:
                            self.logger.error(
                                "[StreamingAgent] 独立交卷阶段仍未调用 %s，按协议失败结束",
                                required_tool,
                            )
                            self.terminal_submission_status = "failed"
                            await self._finalize_round_compaction(messages, session_id)
                            await self.emitter.emit_done(session_id, reason="submission_failed")
                            return self._cleanup_messages(messages)
                        messages.append({
                            "role": "user",
                            "content": self.config.terminal_tool_reminder or (
                                f"<required-submission tool=\"{required_tool}\">\n"
                                "调查阶段已结束，禁止继续检索或用文字总结代替提交。"
                                "请仅依据已经获得的证据，立即调用指定工具提交结构化结果。"
                                "证据不足应写入结果的问题/检查项，不得因此拒绝提交。\n"
                                "</required-submission>"
                            ),
                        })
                        continue

                # 检查停止原因
                if stop_reason != "tool_use":
                    # === 回合退出护栏（2026-10-24「假通知」事故）===
                    # 模型产出纯文字终答时若仍有后台任务在跑，完成通知的
                    # 「自动送达」承诺只在回合存续时成立（循环顶 drain +
                    # 退避提前唤醒都是循环内机制）——结束回合后队列无人
                    # 消费，通知躺到用户下一条消息。模型可能据此推断
                    # 「先终答、等通知叫醒我」，机械护栏把回合拉回循环。
                    # 限次纠正：模型仍坚持终答（可能确实不再需要结果）
                    # 则放行，不与模型意志无限乒乓。
                    if (
                        self.bg_manager is not None
                        and self.bg_manager.has_running_tasks()
                        and bg_turn_guard_corrections < 1
                    ):
                        bg_turn_guard_corrections += 1
                        self.logger.warning(
                            "[StreamingAgent] 退出护栏：后台任务仍在跑，"
                            "纯文字终答被拉回循环（第 %d 次纠正）",
                            bg_turn_guard_corrections,
                        )
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "<background-guard>\n"
                                    "A background task is still running, but "
                                    "ending your turn now means NO completion "
                                    "notification will ever reach you — results "
                                    "sit unseen until the user's next message. "
                                    "If your task depends on the background "
                                    "result, continue polling with "
                                    "check_background in this turn (backoff is "
                                    "automatic). Only finish now if you truly "
                                    "no longer need the result — in that case "
                                    "say so explicitly in your answer.\n"
                                    "</background-guard>"
                                ),
                            }
                        )
                        continue
                    # === 未完成工作退出护栏（2026-12-11）===
                    # 宿主注入的 pending_work_check 判定「还有活没干完」（如派活
                    # 仍在运行）。与后台任务护栏同构：模型纯文字终答时若仍有
                    # 未完成项，拉回循环并告知还剩什么。
                    # **不限次**：这是用户要求的硬规则（编排者必须等所有派活
                    # 有结局才能结束），不是提示——放行一次就等于没有护栏。
                    # 脱困路径由宿主提供：用户明确说不要等了时，check 返回空。
                    if self.pending_work_check is not None and pending_work_corrections < 50:
                        pending_hint = self._eval_pending_work_check()
                        if pending_hint:
                            pending_work_corrections += 1
                            self.logger.warning(
                                "[StreamingAgent] 未完成工作护栏：%s（第 %d 次拉回）",
                                pending_hint, pending_work_corrections,
                            )
                            messages.append(
                                {
                                    "role": "user",
                                    "content": (
                                        "<pending-work-guard>\n"
                                        "本回合发起的工作尚未全部完成，现在结束等于"
                                        "把等待转嫁给用户。请继续等待并核验结果，"
                                        "不要输出最终回答。\n"
                                        f"未完成项：{pending_hint}\n"
                                        "按未完成项的说明继续调用对应的等待 / 查询工具，"
                                        "直到拿到完成状态。\n"
                                        "</pending-work-guard>"
                                    ),
                                }
                            )
                            continue
                    # === 回合末自动压缩（ADR-0056）===
                    # 终答已流完、emit_done 之前：超阈上下文在此压缩——
                    # 回合全程在完整上下文上执行（压缩不再打断任务），
                    # 压缩期间宿主可经 notice 通道弹模态进度（不可关）。
                    await self._finalize_round_compaction(
                        messages, session_id
                    )
                    # 发射完成事件
                    summary = full_text_output[:500] if full_text_output else None
                    await self.emitter.emit_done(session_id, summary)
                    self.logger.info(
                        f"[StreamingAgent] 循环结束: stop_reason={stop_reason}"
                    )
                    return self._cleanup_messages(messages)

                # === 工具执行 ===
                round_calls = await self._execute_tools(messages)

                # === 对话式提问降级（ADR-0033，PLANIFY_ASK_MODE=chat）===
                # ask_user_question 在 chat 模式不阻塞等待：问题已由 handler
                # 经正文通道送达（emit_text），工具结果带哨兵前缀——本回合
                # 到此确定性终止，答案 = 用户的下一条消息（自然续接，无
                # pending 状态机）。tool_use/tool_result 已按序入 messages，
                # 回放/续轮配对完整；guard 确认等其余 waiter 用途不受影响。
                if round_calls and any(
                    output.startswith(CHAT_ASK_RESULT_PREFIX)
                    for _name, _input, output in round_calls
                ):
                    self.logger.info(
                        "[StreamingAgent] 对话式提问送达，回合终止"
                        "（等待用户下一条消息）"
                    )
                    await self._finalize_round_compaction(
                        messages, session_id
                    )
                    await self.emitter.emit_done(
                        session_id, reason="waiting_user"
                    )
                    return self._cleanup_messages(messages)

                # === 工具轮次兜底（防死循环熔断；宿主经 StreamingConfig 注入阈值）===
                # 与 interrupt_event 完全独立：不 set event、不 break。三机制：
                # 1) 纯轮询不计入预算：本轮全部调用为 check_background 且均处
                #    [running] 态——等待后台任务 ≠ 检索不收敛（长构建期间正常
                #    轮询不得误触熔断）；仅记 saw_pending_bg 供软阈值文案分化；
                # 2) 同参死循环早警：连续 3 轮工具签名完全相同（真死循环形态
                #    ——同工具同参数反复调用）→ 立即注入针对性提醒，不等软阈值；
                # 3) 软/硬阈值照旧：软阈值每轮注入收尾提醒（文案感知「后台仍在
                #    跑」，防模型把等待误报成失败）；硬阈值以 tools=[] 强制终答。
                if round_calls:
                    pure_poll = _is_pure_poll_round(round_calls)
                    reminder: Optional[str] = None
                    if pure_poll:
                        saw_pending_bg = True
                        consecutive_poll_rounds += 1
                    else:
                        consecutive_poll_rounds = 0
                        tool_rounds += 1
                        # 硬阈值：强制终答（计数轮达限；轮询不消耗预算）
                        if (
                            not terminal_submission_phase
                            and self.config.force_answer_rounds
                            and tool_rounds >= self.config.force_answer_rounds
                        ):
                            self.logger.warning(
                                f"[StreamingAgent] 工具轮数达硬阈值 "
                                f"{self.config.force_answer_rounds}，强制终答"
                            )
                            if self.config.required_terminal_tool:
                                # 调查额度耗尽 ≠ 禁止交卷：切到仅提交工具的独立阶段。
                                terminal_submission_phase = True
                                terminal_submission_corrections = 0
                                messages.append({
                                    "role": "user",
                                    "content": self.config.terminal_tool_reminder or (
                                        f"<required-submission tool=\"{self.config.required_terminal_tool}\">\n"
                                        "调查工具额度已用尽。禁止继续检索；请依据已有证据立即调用指定工具交卷，"
                                        "证据不足写入结构化结果，不得用文字总结代替。\n"
                                        "</required-submission>"
                                    ),
                                })
                                continue
                            await self._stream_llm_call(
                                messages, system, suppress_tools=True
                            )
                            await self._finalize_round_compaction(
                                messages, session_id
                            )
                            summary = (
                                full_text_output[:500] if full_text_output else None
                            )
                            await self.emitter.emit_done(session_id, summary)
                            return self._cleanup_messages(messages)
                        # 同参签名追踪（纯轮询轮/等待轮不参与——等待合法，
                        # 见上；bash sleep 长等待同此，2026-11-01 P4）
                        signature = _round_signature(round_calls)
                        if _is_wait_round(round_calls):
                            identical_rounds = 1
                            last_round_signature = None
                        elif signature == last_round_signature:
                            identical_rounds += 1
                        else:
                            identical_rounds = 1
                            last_round_signature = signature
                        if identical_rounds >= _IDENTICAL_ROUNDS_LIMIT:
                            self.logger.warning(
                                "[StreamingAgent] 连续 %d 轮同参工具调用，"
                                "注入死循环提醒",
                                identical_rounds,
                            )
                            reminder = (
                                "You have called the exact same tools with "
                                "identical arguments "
                                f"{identical_rounds} times in a row with "
                                "no progress. This is a loop: do NOT repeat the "
                                "identical call. Change your approach (different "
                                "tool, query, or parameters) or stop calling "
                                "tools and give your best final answer with what "
                                "you have."
                            )
                        elif (
                            self.config.max_tool_rounds
                            and tool_rounds > self.config.max_tool_rounds
                        ):
                            reminder = (
                                self.config.tool_round_limit_reminder
                                or "You have made many tool calls without converging. "
                                "Stop calling tools now and give your best final answer "
                                "based on what you have; if the information was not found, "
                                "say so honestly."
                            )
                            if saw_pending_bg:
                                # 本轮曾轮询后台任务：等待未完成 ≠ 失败——
                                # 防模型被「如实作答」逼成「构建出错」式误报。
                                # 同时言明通知的回合限定（2026-10-24 事故）：
                                # 文案若留「稍后可查」的开放承诺，模型会选
                                # 「先终答等唤醒」——那是假通知路径。
                                reminder += (
                                    " Note: a background task may still be "
                                    "running; waiting is NOT a failure — do not "
                                    "claim it failed. But be aware: completion "
                                    "notifications are only delivered while your "
                                    "turn is still running — ending the turn "
                                    "means nothing will wake you up. If your "
                                    "answer depends on the task, keep polling "
                                    "check_background in this turn instead of "
                                    "finishing now."
                                )
                    if reminder:
                        # 追加在消息尾部，不破坏前缀缓存（与 bg/inbox 注入同理）
                        messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "<system-reminder>\n"
                                    f"{reminder}\n"
                                    "</system-reminder>"
                                ),
                            }
                        )
                        # 合成回执走 injection_ack 开关（默认关）：硬编码追加会让
                        # 请求以 assistant 结尾，thinking 模式端点（DeepSeek 等）
                        # 按 prefill 处理并要求回传 thinking 块 → 400（与 bg/inbox
                        # 注入同因，见 _append_injection_ack 文档）。
                        self._append_injection_ack(
                            messages,
                            "Understood. I will stop calling tools and answer now.",
                        )

        except Exception as e:
            self.logger.exception(f"[StreamingAgent] 运行异常: {e}")
            # 上游瞬时故障脱敏（2026-11-18）：技术细节只进上面的日志，
            # 用户可见文案换成可读句子——原文（英文占位符 + 网关码 +
            # 业务码）透传到转录气泡用户无法理解（MiniMax 官方客户端
            # issue #420 同款）。详见 core/llm/upstream_errors.py。
            await self.emitter.emit_error(
                self._round_error_text(e), code="AGENT_ERROR"
            )
            return self._cleanup_messages(messages)
        finally:
            reset_current_session_id(ctx_token)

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

    async def _astream_once(
        self,
        *,
        messages: List[Dict],
        system: str,
        tool_defs: list,
        assistant_content: List[Any],
        block_text_parts: Dict[int, List[str]],
        block_tool_states: Dict[int, ToolCallState],
        call_usage: Dict[str, int],
    ) -> Tuple[str, str]:
        """单次流式调用（_stream_llm_call 的流循环体，2026-11-01 拆出）。

        拆出动机：外层对瞬时 429/5xx 做退避重试（首字节前安全窗口），
        本方法保持单次语义——事件消费、发射与收集逻辑不变。收集器由
        调用方传入（重试时外层 clear 后重用同一批容器）。

        Returns:
            (stop_reason, current_text)：本次调用的停止原因与累计正文。
        """
        cur_stop_reason = "end_turn"
        cur_text = ""
        self._streamed_text = ""
        # 生成进度心跳（2026-12-07）：长思考/长生成期间按时间节流发 progress，
        # 避免「十几分钟无任何事件 → 用户误判系统挂起」。估算 token 数 =
        # 已收 text/thinking/tool 参数增量长度 ÷4（ASCII 口径，与 estimate_tokens
        # 同量级）；真实 output_tokens 在调用结束才由 usage 给出。
        # 回合累计基线（2026-12-08）：带上此前调用累计字符数与回合起点，事件
        # 额外携带 round_tokens / round_elapsed_sec，宿主展示不复位。
        # 可见名：切过兜底 = 候选 display_name（纯预设名）/ label；未切 = 宿主
        # 注入的 model_display_label；都无则 None，事件只带裸 model id。
        progress_ticker = ProgressTicker(
            self.emitter,
            interval=3.0,
            round_chars_base=self._round_progress_chars,
            round_t0=self._round_progress_t0,
            model=self.model,
            model_label=self._model_display_label,
            thinking_depth=getattr(self.provider, "thinking_depth", None),
        )
        # 调用结束把本次字符数并入回合基线（2026-12-08）：下次调用的 ticker
        # 在此基础上累计，事件里的 round_tokens 不在工具轮之间归零。finally：
        # 中断 / 半途失败也计入用户已看到的部分——纯展示信号，不计代价。
        try:
            async with aclosing(
                self.provider.astream(
                    messages=messages,
                    system=system,
                    tools=tool_defs,
                    max_tokens=self.config.max_tokens,
                    tracer=self.tracer,
                )
            ) as stream:
                async for event in stream:
                    # 检查中断
                    if self._interrupt_event and self._interrupt_event.is_set():
                        self.logger.info("[StreamingAgent] 流式调用被中断")
                        break

                    event_type = event.type

                    if event.usage:
                        for k, v in event.usage.items():
                            if v and v > call_usage.get(k, 0):
                                call_usage[k] = v

                    if event_type == "content_block_start":
                        index = event.block_index
                        if index is None:
                            continue
                        block_type = event.block_type
                        if block_type == "text":
                            block_text_parts.setdefault(index, [])
                        elif block_type == "tool_use":
                            # 工具调用开始
                            self._tool_call_states[index] = ToolCallState(
                                tool_use_id=event.tool_use_id or "",
                                name=event.tool_name or "",
                            )
                            block_tool_states[index] = self._tool_call_states[index]
                            # 发射工具调用开始事件（直接 await：emit 是轻操作且天然保序）
                            await self.emitter.emit_tool_call(
                                tool_use_id=event.tool_use_id or "",
                                name=event.tool_name or "",
                                input_data={},
                                is_complete=False,
                            )

                    elif event_type == "content_block_delta":
                        index = event.block_index
                        if index is None:
                            continue
                        if event.text_delta:
                            text = event.text_delta
                            cur_text += text
                            self._streamed_text += text
                            block_text_parts.setdefault(index, []).append(text)
                            # 发射文本事件
                            await self.emitter.emit_text(text, is_end=False)
                            await progress_ticker.feed(len(text))
                        elif event.thinking_delta:
                            # 思考流增量（2026-10-05）：getattr 防御鸭子类型 emitter
                            # （旧宿主未实现 emit_thinking 时静默跳过，协议默认
                            # 实现只惠及显式继承 EventEmitter 的实现类）
                            emit_thinking = getattr(self.emitter, "emit_thinking", None)
                            if emit_thinking is not None:
                                await emit_thinking(event.thinking_delta)
                            await progress_ticker.feed(len(event.thinking_delta), phase="thinking")
                        elif event.input_json_delta:
                            # 工具参数增量
                            if index in self._tool_call_states:
                                state = self._tool_call_states[index]
                                state.append_chunk(event.input_json_delta)
                            await progress_ticker.feed(len(event.input_json_delta))

                    elif event_type == "content_block_stop":
                        index = event.block_index
                        if index is None:
                            continue
                        if index in block_tool_states:
                            # 工具调用完成
                            state = block_tool_states[index]
                            complete_input = state.get_complete_input()

                            # 发射工具调用完成事件
                            await self.emitter.emit_tool_call(
                                tool_use_id=state.tool_use_id,
                                name=state.name,
                                input_data=complete_input,
                                is_complete=True,
                            )
                            assistant_content.append({
                                "type": "tool_use",
                                "id": state.tool_use_id,
                                "name": state.name,
                                "input": complete_input,
                            })
                        elif index in block_text_parts:
                            # 文本块完成
                            text = "".join(block_text_parts[index])
                            if text:
                                assistant_content.append({
                                    "type": "text",
                                    "text": text,
                                })

                    elif event_type == "message_delta":
                        # 消息级别更新
                        if event.stop_reason:
                            cur_stop_reason = event.stop_reason

                    elif event_type == "message_stop":
                        # 消息结束
                        break
        finally:
            self._round_progress_chars += progress_ticker.chars
        return cur_stop_reason, cur_text

    async def _stream_llm_call(
        self,
        messages: List[Dict],
        system: str,
        suppress_tools: bool = False,
        force_answer_keep_tools: Optional[tuple] = None,
    ) -> str:
        """
        执行流式 LLM 调用。

        使用 LLMProvider.astream() 归一化事件接口（async 迭代）。

        Args:
            messages: 消息历史
            system: 系统提示词
            suppress_tools: True 时置空工具定义（强制文本作答，硬阈值终答用）

        Returns:
            停止原因
        """
        # 重置工具调用状态
        self._tool_call_states.clear()

        # 用于收集完整响应
        assistant_content: List[Any] = []
        current_text = ""
        stop_reason = "end_turn"

        # 累积每个 block 的状态（按 block_index）
        block_text_parts: Dict[int, List[str]] = {}
        block_tool_states: Dict[int, ToolCallState] = {}
        # token 用量（缓存命中率观测）：message_start 带输入/缓存字段，
        # message_delta 带 output_tokens；同键取最大（字段单调不减，避免
        # message_delta 的 0 值覆盖 message_start 的缓存计数）
        call_usage: Dict[str, int] = {}

        self.logger.debug(f"[StreamingAgent] 开始流式调用, 消息数: {len(messages)}")

        # 记录完整的请求内容（确保 JSON 合法且完整）
        self._log_request_payload(messages, system)

        # 把工具定义转换为 Tool dataclass（suppress_tools 时置空强制文本作答）；
        # 描述占位符（如超时秒数）在转换时现值替换（热生效）。
        # suppress_tools 时仍可按 force_answer_keep_tools 保留「提交结果」类工具。
        if suppress_tools:
            keep = set(
                self.config.force_answer_keep_tools or ()
                if force_answer_keep_tools is None else force_answer_keep_tools
            )
            kept = [t for t in self.tools if t.get("name") in keep] if keep else []
            tool_defs = to_tool_defs(kept)
        else:
            tool_defs = to_tool_defs(self.tools)

        # 本次请求的输入 messages 长度（usage 基线锚点）：astream 拿到的
        # 输入就是此刻的 messages 全量，usage 的 input 类字段精确覆盖它
        request_len = len(messages)

        # 模型级外循环（ADR-0061 兜底切换）：每次切换到新模型重新进入；
        # 未注入 resolver 时最多只跑一轮，行为与旧版完全一致。
        while True:
            # 瞬时 429/5xx 退避重试（2026-11-01 P2）：SDK 内建 2 次重试耗尽后
            # 整轮对话报废（debug_20261027.log：tools=68 的长任务在循环 #66
            # 撞 "engine is currently overloaded"，68 轮成果全丢）。与子代理
            # _chat_with_retry 同构：仅重试 retryable 异常（429/网络），指数
            # 退避，最多 _RETRY_MAX_ATTEMPTS 次。
            # 安全边界：**仅在未发射任何字节时重试**——emit_text 已把增量推给
            # 用户，重试会造成正文重复；一旦有发射（或已收到任何事件），维持
            # 原语义上抛。首字节前静默期正是 429 的发生位置（请求被网关拒绝，
            # 尚无流事件），重试覆盖面与事故形态吻合。
            max_attempts = 4
            base_delay = 3.0
            switch_reason: Optional[str] = None
            last_error: Optional[BaseException] = None
            # 「未识别错误」最后机会（2026-12-07）：既不可重试、也不在已知
            # 不可重试清单的上游错误（如 GLM 偶发 400 api_error）额外给
            # 一次机会。与瞬时退避互斥：重试计数与上限各算各的。
            from ..core.llm.retry_policy import is_unclassified_llm_error
            unclassified_attempted = False
            for attempt in range(1, max_attempts + 1):
                try:
                    stop_reason, current_text = await self._astream_once(
                        messages=messages,
                        system=system,
                        tool_defs=tool_defs,
                        assistant_content=assistant_content,
                        block_text_parts=block_text_parts,
                        block_tool_states=block_tool_states,
                        call_usage=call_usage,
                    )
                    break
                except Exception as e:
                    emitted = bool(current_text or assistant_content)
                    retryable = is_retryable_llm_error(e)
                    if (
                        not retryable
                        and not unclassified_attempted
                        and not emitted
                        and not (self._interrupt_event and self._interrupt_event.is_set())
                        and is_unclassified_llm_error(e)
                    ):
                        unclassified_attempted = True
                        self.logger.warning(
                            "[StreamingAgent] LLM 调用未识别错误（%s），最后机会重试 1 次: %s",
                            type(e).__name__, e,
                        )
                        assistant_content.clear()
                        block_text_parts.clear()
                        block_tool_states.clear()
                        self._tool_call_states.clear()
                        await asyncio.sleep(base_delay)
                        continue

                    if (
                        retryable
                        and attempt < max_attempts
                        and not emitted
                        and not (self._interrupt_event and self._interrupt_event.is_set())
                    ):
                        delay = min(base_delay * (2 ** (attempt - 1)), 30.0)
                        self.logger.warning(
                            "[StreamingAgent] LLM 调用可重试失败（%s），"
                            "%.1fs 后重试（attempt=%d/%d）: %s",
                            type(e).__name__, delay, attempt, max_attempts, e,
                        )
                        # 重试前清空半途状态（call_usage 的 dict 在外层持引用，
                        # 由成功轮覆盖；此处只清块级收集器）
                        assistant_content.clear()
                        block_text_parts.clear()
                        block_tool_states.clear()
                        self._tool_call_states.clear()
                        await asyncio.sleep(delay)
                        continue

                    # 放弃重试：判定是否值得兜底切换（ADR-0061）
                    interrupted = bool(
                        self._interrupt_event and self._interrupt_event.is_set()
                    )
                    reason = None if interrupted else fallback_trigger_reason(e)
                    if reason and self.fallback_resolver is not None:
                        switch_reason = reason
                        last_error = e
                        break
                    if retryable:
                        self.logger.error(
                            "[StreamingAgent] LLM 调用重试耗尽/不可安全重试"
                            "（attempt=%d/%d, 已发射字节=%s）: %s",
                            attempt, max_attempts, bool(emitted), e,
                        )
                    self.logger.exception(f"[StreamingAgent] LLM 调用异常: {e}")
                    raise

            if switch_reason is None:
                break  # 成功 break 出重试循环，或已 raise

            # === 兜底切换：问 resolver 要下一个候选 ===
            switched = await self._try_fallback_switch(
                messages=messages,
                reason=switch_reason,
                emitted=bool(current_text or assistant_content),
                error=last_error,
            )
            if not switched:
                # 无可用候选：按原错误收场（resolver 已发 failed 通知）
                self.logger.exception(
                    f"[StreamingAgent] 兜底切换无可用候选，按原错误收场: {last_error}"
                )
                raise last_error  # type: ignore[misc]

            # 切换成功：清空本次半途状态，用新模型重发同一请求
            assistant_content.clear()
            block_text_parts.clear()
            block_tool_states.clear()
            self._tool_call_states.clear()
            current_text = ""
            call_usage.clear()
            request_len = len(messages)  # 中途切换可能追加了两条消息
            continue

        # suppress_tools 下模型违规返回 tool_use（2026-11-02 实测 Kimi 端
        # bug：tools=[] 时仍下发 tool_use block，id 形如 "check_background:1119"，
        # stop_reason=tool_use）——就地剥除。tools=[] 时这些 block 物理上不可能
        # 被执行；留着会 append 到 messages 末尾成孤儿 tool_use（无配对
        # tool_result），插话分支 continue 跳过 _execute_tools 后，下一轮
        # 请求带孤儿 tool_use → 网关 400 整轮报废。
        if suppress_tools and not tool_defs and assistant_content:
            dropped = sum(
                1 for b in assistant_content
                if isinstance(b, dict) and b.get("type") == "tool_use"
            )
            if dropped:
                self.logger.warning(
                    "[StreamingAgent] suppress_tools 下模型违规返回 %d 个 "
                    "tool_use block，已剥除（Kimi 等端点 tools=[] 仍下发 "
                    "tool_calls 的协议偏差兜底）",
                    dropped,
                )
                # 就地过滤（不 rebind）：本列表与 _astream_once 共享引用，
                # 重绑定会让将来"再次写入"的修改路径漏改
                assistant_content[:] = [
                    b for b in assistant_content
                    if not (isinstance(b, dict) and b.get("type") == "tool_use")
                ]
                # stop_reason 同步改写：调用方（插话 continue / 硬阈值终答）
                # 均不消费 tool_use，留着会让后续分支按「需执行工具」误判
                if stop_reason == "tool_use":
                    stop_reason = "end_turn"

        # 添加助手响应到消息历史
        messages.append({"role": "assistant", "content": assistant_content})

        # token 用量日志：前缀缓存命中率观测（cache_read / 总输入）
        if call_usage:
            cache_read = call_usage.get("cache_read_input_tokens", 0)
            total_in = (
                call_usage.get("input_tokens", 0)
                + cache_read
                + call_usage.get("cache_creation_input_tokens", 0)
            )
            hit_pct = cache_read * 100 // total_in if total_in else 0
            self.logger.info(
                f"[StreamingAgent] usage: input={call_usage.get('input_tokens', 0)} "
                f"cache_read={cache_read} "
                f"cache_creation={call_usage.get('cache_creation_input_tokens', 0)} "
                f"output={call_usage.get('output_tokens', 0)} "
                f"(前缀命中率 {hit_pct}%)"
            )
            # usage-based 压缩估算基线（见 __init__ 注释）：实测总输入覆盖
            # 本次请求全部输入（含 system prompt 与工具表），后续新增消息
            # 只需 ÷4 估增量。suppress_tools 的终答调用不更新——tools 置空
            # 会使 total_in 偏小，污染正常调用的基线
            if not suppress_tools and total_in > 0:
                self._usage_baseline = (total_in, request_len)
            # 透传给宿主（2026-09-17：GUI 会话信息弹窗展示上下文占用）；
            # 一轮工具链多次调用各发一次，最后一次即该轮峰值占用
            await self.emitter.emit_usage(call_usage)

        # 发射文本结束事件（如果有文本）
        if current_text:
            await self.emitter.emit_text("", is_end=True)

        self.logger.info(f"[StreamingAgent] LLM 调用完成: stop_reason={stop_reason}")
        return stop_reason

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

    async def _execute_tools(
        self, messages: List[Dict]
    ) -> Optional[List[Tuple[str, dict, str]]]:
        """
        执行待处理的工具调用。

        Args:
            messages: 消息历史

        Returns:
            本轮调用明细 [(工具名, input, 输出文本), ...]——供主循环做
            轮次预算判定（纯轮询识别 / 同参签名）；无工具调用时 None。
        """
        # 获取最后一条助手消息中的工具调用
        if not messages or messages[-1].get("role") != "assistant":
            return None

        assistant_content = messages[-1].get("content", [])
        results = []
        round_calls: List[Tuple[str, dict, str]] = []
        used_todo = False

        # 先解析本轮全部工具调用（保持块顺序）
        pending: List[tuple] = []  # (tool_use_id, name, input_data)
        for block in assistant_content:
            if not isinstance(block, dict):
                # 可能是 Pydantic 模型或其他类型
                if hasattr(block, "type") and block.type == "tool_use":
                    pending.append((
                        block.id, block.name,
                        block.input if hasattr(block, "input") else {},
                    ))
                continue
            elif block.get("type") != "tool_use":
                continue
            else:
                pending.append((
                    block.get("id", ""),
                    block.get("name", ""),
                    block.get("input", {}),
                ))

        async def _run_handler(name: str, input_data: dict):
            handler = self.tool_handlers.get(name)
            if not handler:
                return f"Unknown tool: {name}"
            try:
                # 检查是否是异步处理器
                if asyncio.iscoroutinefunction(handler):
                    return await handler(**input_data)
                # 同步处理器在线程池中执行
                # 使用 asyncio.to_thread 以传播 contextvars.ContextVar
                # （门禁依赖 get_current_session_id()，默认 ThreadPoolExecutor
                # 不会跨线程复制上下文，会导致门禁静默失效）
                return await asyncio.to_thread(handler, **input_data)
            except KeyError as e:
                # 参数缺失（模型少参/参数名漂移，2026-11-01 P2）：
                # KeyError 的 str() 只有裸键名（"Error: 'path'"），模型无从
                # 自愈。转成可行动提示（哪个参数、现有键清单）。
                missing = e.args[0] if e.args else "?"
                self.logger.warning(
                    "[StreamingAgent] 工具 %s 缺参数 %s（实得键: %s）",
                    name, missing, sorted(input_data.keys()),
                )
                return (
                    f"Error: 参数缺失——工具 {name} 需要参数 "
                    f"{missing!r}（本次调用只提供了 {sorted(input_data.keys())}）。"
                    "请按工具 schema 补全参数后重试。"
                )
            except Exception as e:
                self.logger.exception(f"[StreamingAgent] 工具执行异常: {name}")
                return f"Error: {e}"

        # ---- 外部访问门禁（ADR-0021）：confirm 判定走交互确认 ----
        # deny/allow/未授权-无渠道等场景由各 handler 内的判定兜底（注册层
        # 包装），此处只负责「有渠道时把 confirm 变成用户决策」。

        def _guard_workdir() -> Path:
            if self.runtime:
                return Path(self.runtime.config.workdir)
            if self.config:
                return Path(getattr(self.config, "workdir", "."))
            return Path(".")

        async def _guard_confirm(verdict) -> bool:
            """经 emitter/waiter 弹门禁确认；通过则记账。

            无 emit_ask_questions 渠道、超时、中断、未选允许——一律
            False（fail-closed，与子代理无渠道行为对齐）。
            """
            emit_questions = getattr(self.emitter, "emit_ask_questions", None)
            if emit_questions is None or self.waiter is None:
                self.logger.warning(
                    "[StreamingAgent] 门禁确认无交互渠道（emitter 未实现 "
                    "emit_ask_questions），fail-closed 拒绝: %s", verdict.tool
                )
                return False
            request_id = f"guard_{uuid.uuid4().hex[:8]}"
            sid = get_current_session_id()
            await self.waiter.create_request(request_id, session_id=sid)
            await emit_questions(
                request_id=request_id, questions=[make_guard_question(verdict)]
            )
            self.logger.info(
                "[StreamingAgent] 门禁确认等待用户响应: %s (%s, %s)",
                request_id, verdict.tool, verdict.mode,
            )
            try:
                response = await self.waiter.wait_for_response(
                    request_id, timeout=GUARD_TIMEOUT_SECONDS
                )
            except TimeoutError:
                self.logger.warning("[StreamingAgent] 门禁确认超时: %s", request_id)
                return False
            except Exception as e:  # noqa: BLE001
                self.logger.exception("[StreamingAgent] 门禁确认异常: %s", e)
                return False
            if response.get("interrupted"):
                self.logger.info("[StreamingAgent] 门禁确认被中断: %s", request_id)
                return False
            if parse_grant_response(response):
                record_grant(sid, list(verdict.targets), verdict.mode)
                self.logger.info(
                    "[StreamingAgent] 门禁确认通过: %s -> %s",
                    request_id, [str(t) for t in verdict.targets],
                )
                return True
            self.logger.info("[StreamingAgent] 门禁确认被拒绝: %s", request_id)
            return False

        async def _run_guarded(name: str, input_data: dict):
            workdir = _guard_workdir()
            verdict = classify_tool_call(name, input_data, workdir)
            if verdict.action == ACTION_CONFIRM:
                if not await _guard_confirm(verdict):
                    return denied_message(verdict)
            return await _run_handler(name, input_data)

        # task（子代理）并发：一轮消息中 ≥2 个 task 调用时 gather 并发执行
        # （summarize-files 等技能按文件并发派子代理）；其余工具保持顺序执行
        # （TodoWrite / ask_user_question 等依赖顺序与阻塞语义）。
        precomputed: Dict[str, Any] = {}
        task_calls = [p for p in pending if p[1] == "task"]
        if len(task_calls) >= 2:
            self.logger.info(f"[StreamingAgent] 并发执行 {len(task_calls)} 个 task 子代理")
            outputs = await asyncio.gather(
                *[_run_handler(name, inp) for _tid, name, inp in task_calls]
            )
            for (tid, _name, _inp), out in zip(task_calls, outputs):
                precomputed[tid] = out

        # 只读检索工具并发（2026-10-27）：一轮 ≥2 个只读检索调用时 gather。
        # 安全性：全部无副作用（KB 读 / 文件读 / glob），无顺序依赖；KB 侧
        # SQLite 读-读在 RLock 粗锁下天然串行化（AP-3），并发不会产生交错
        # 事务；纯 CPU 段（scoring）在 to_thread 线程池重叠执行，GIL 间隙
        # + I/O 等待重叠即收益来源。写工具 / 交互工具 / bash 一律不进此集。
        parallel_safe_tools = _PARALLEL_SAFE_TOOLS | (self.config.parallel_safe_tools or frozenset())
        read_only_calls = [
            p for p in pending
            if p[1] in parallel_safe_tools and p[0] not in precomputed
        ]
        if len(read_only_calls) >= 2:
            self.logger.info(
                f"[StreamingAgent] 并发执行 {len(read_only_calls)} 个只读检索调用"
            )
            outputs = await asyncio.gather(
                *[_run_handler(name, inp) for _tid, name, inp in read_only_calls]
            )
            for (tid, _name, _inp), out in zip(read_only_calls, outputs):
                precomputed[tid] = out

        for tool_use_id, name, input_data in pending:
            # task 已在上方 gather 并发完成（precomputed）——此处只补发结果
            # 事件，不再打「执行工具」日志（否则并发完成后又逐条串行打日志，
            # 误导排查：2026-10-03 实测 21 个 task 并发收齐后连打 21 行）。
            if tool_use_id not in precomputed:
                self.logger.info(f"[StreamingAgent] 执行工具: {name}")

            if tool_use_id in precomputed:
                output = precomputed[tool_use_id]
            else:
                output = await _run_guarded(name, input_data)

            # 不截断：LLM 上下文与前端 SSE 都需要工具的完整输出
            output_str = str(output)

            round_calls.append((name, input_data, output_str))

            # 发射工具结果事件
            is_error = output_str.startswith("Error:")
            await self.emitter.emit_tool_result(
                tool_use_id=tool_use_id,
                name=name,
                output=output_str,
                is_error=is_error,
            )

            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": output_str,
                    # is_error 与 web 端 DB 回放块（sessions_store.get_chat_history）
                    # 同形同序：跨轮请求逐字节一致，prompt 前缀缓存不被回放差异打断
                    "is_error": is_error,
                }
            )

            if name == "TodoWrite":
                used_todo = True

        # === Todo 提醒 ===
        if self.todo_mgr:
            # 这里简化处理，不追踪 rounds_without_todo
            pass

        # 添加工具结果到消息历史
        if results:
            messages.append({"role": "user", "content": results})
        return round_calls or None
