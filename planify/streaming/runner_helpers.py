"""流式运行器的模块级常量、纯函数与生成进度心跳（自 runner.py 外迁）。

含 head-context 标记、画图指引、工具轮次预算/退避/同参判定、重试与兜底触发
判定及 ProgressTicker。runner.py 从本模块 re-export 全部历史符号以保持导入路径。
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..managers.background_manager import RUNNING_PREFIX

logger = logging.getLogger(__name__)

CONTEXT_MARKER = "The following skills are available for use with the Skill tool"


# === 工具轮次预算（防死循环熔断）常量与纯函数（2026-09-18）===
# 轮询等待工具：返回 RUNNING_PREFIX 前缀 = 后台任务未完成（前缀是
# background_manager 导出的契约常量，输出文案其余部分可自由演化）。
# 等待 ≠ 检索不收敛，纯轮询轮不计入轮次预算——否则长构建期间正常
# 轮询会误触熔断，模型被「如实作答」提醒逼成「未找到/失败」的错误收场。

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
