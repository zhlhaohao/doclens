"""任务明示要求的 LLM 语义解析（`parse_requirements` 的语义层）。

为什么需要它
------------
正则解析自然语言有**表述空间无穷**的固有缺陷——本模块上线前的 10 处修复全是
「把描述性文本误当要求」：

| 误解析 | 实际语义 |
|---|---|
| `日志第 4 节` → 至少 4 个节 | 位置引用 |
| `§2.7` / `2.7 节` → 至少 7 个节 | 小节编号 |
| `plotting_plan 共 13 张图` → 至少 13 张 | 陈述既有计划 |
| `正文估算约 5.0 万字符` → 不少于 50000 字 | 篇幅估算 |
| `Section 1字不改` → 不少于 1 字 | 英文标识符 |
| `引用库规模以 20–30 篇` → 检索至少 30 份 | 区间上界 |

每一处都要单独写排除规则，且永远修不完。**语义理解正是 LLM 擅长的**。

分工
----
- **解析**（本模块）：把 task 文本变成结构化 `{kind, tier, min, max, quote}`——
  语义理解交给 LLM，输出必须**逐字引用原文片段**（可审计）。
- **度量**（`employee_requirements.measure`）：数字数、数文件、统计工具调用——
  **必须确定性代码**。ADR-0072 的前提是「评审员没有独立核实手段」（检索量只能
  听宿主的），度量层不可交给 LLM。

快路径 + 兜底
-------------
`parse_requirements_llm` 先跑正则（零成本、确定性）；**只在正则命中可疑语境或
零命中**时才调 LLM 复核。可疑语境 = 本模块的 `_needs_llm_review` 判据：
序数前缀、章节符号、英文标识符紧邻、陈述性前缀（`共/已有/计划`）、区间、
前置弹性词（`约/估算`）等——正是历史 bug 的分布。

这样常见情况（`不少于 5000 字`）零成本且行为不变，边缘情况不再误判。

失败降级
--------
LLM 不可用（无 provider、超时、返回非法 JSON）时**返回 None**，调用方回退到
纯正则结果——LLM 是增强不是依赖，绝不让派活因为解析失败而挂掉。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Optional

from doclens.web_v2.employee_requirements import (
    FLEX_TOLERANCE,
    Requirement,
    parse_requirements,
)

logger = logging.getLogger(__name__)

#: LLM 解析的 system prompt。
SYSTEM_PROMPT = """你是任务要求解析器。从任务文本中提取**可确定性度量的明示要求**。

只提取四类：
- length：字数（chars = 汉字数，words = 英文词数）
- sections：章节数
- sources：互联网检索量（arxiv = 论文下载数，web = 网页抓取数，any = 合计）
- figures：图表数（images）

tier 三档：
- strict：硬要求。含「不少于/至少/必须/以上」或裸数字（裸数字即下限）。
  区间（如「3000-5000 字」）也算 strict，min/max 都要填。
- flex：估算或弹性。「约/大约/左右/估算/预计」——给 ±10% 容差。
- vague：模糊要求（「内容要充实」「写详细点」）——只保留 quote，不度量。

**关键判别**（正则最容易错的地方，你必须做对）：
1. 位置引用不是要求：「日志第 4 节」「§2.7」「2.7 节」「第 3 章」「section 4」
2. 陈述性数量不是要求：「plotting_plan 共 13 张图」「已有 6 张图」「计划 5 个章节」
3. 估算陈述不是硬下限：「正文估算约 5.0 万字符」→ flex，不是「不少于 50000 字」
4. 区间上界不是下限：「引用库规模以 20–30 篇为准」→ 不提取（是范围描述）
5. 英文标识符紧邻的数字不是数量：「Section 1字不改」「Figure 2词」
6. 序数/编号不是数量：「第 2 节」「3rd section」
7. 「下载 5 张图片」是资料检索（sources），不是图表要求（figures）

quote 字段**必须逐字复制任务文本里的对应片段**（含前后各 2-4 字），用于审计。
不确定时**不提取**——漏提优于误提（误提会封顶返工且员工无法满足）。

输出严格 JSON，不要任何解释：
{"requirements":[{"kind":"length|sections|sources|figures","tier":"strict|flex|vague",
"min":整数或null,"max":整数或null,"unit":"chars|words|arxiv|web|any|images|headings",
"quote":"原文片段"}]}

没有可度量要求时输出 {"requirements":[]}。"""


#: 可疑语境判据——命中任一即交给 LLM 复核。分布来自历史 10 处 bug。
#: 陈述性前缀允许中间插入「分/为/是/有/共」等虚词（`计划分 6 个章节` /
#: `已有 20 篇` / `一共是 5 张图`），故用 `[^。；;,\n]{0,4}?` 桥接。
_SUSPICIOUS = (
    # 序数与编号
    r"(?:第|其|本|该|上|下|前|后|每|各)\s*\d",
    r"[§#]\s*\d",
    r"\d+\.\d+\s*(?:节|章|部分|小节)",
    r"(?:section|chapter|part|figure|table)\s*\d",
    # 陈述性前缀（允许中间插入虚词）
    r"(?:共|共含|合计|总共|一共|已有|现有|计划|原定|预计|估算|大约|大概|约)"
    r"[^。；;,\n]{0,4}?\d",
    # 区间
    r"\d+\s*[-–—~至到]\s*\d+\s*(?:字|词|篇|份|个|张|章|节)",
    # 英文标识符紧邻
    r"[A-Za-z_][A-Za-z0-9_.]*\s*\d+\s*[字词]",
    # 后置弹性/上限
    r"\d+\s*(?:字|词|篇|张|章|节)\s*(?:左右|上下|以内|以下|之间)",
)


def needs_llm_review(task: str, regex_result: list[Requirement]) -> bool:
    """正则结果是否需要 LLM 复核。

    三条触发：
    1. 文本含可疑语境（无论正则是否命中）——历史 bug 的分布；
    2. 正则零命中但文本里有「数字 + 单位」组合（可能漏提）；
    3. 文本含**中文数字 + 量词**（`_normalize_cn_numerals` 只转紧跟单位词的，
       `少于五千` / `有三张` 这类口语表述转不了，正则必漏）——实测漏提案例。
    """
    if not task:
        return False
    if any(re.search(p, task, re.I) for p in _SUSPICIOUS):
        return True
    if not regex_result and re.search(r"\d+\s*(?:字|词|篇|份|个|条|张|幅|章|节|部分)", task):
        return True
    # 中文数字 + 量词（口语表述）：正则归一化覆盖不到，交 LLM
    if re.search(r"[零〇一二两三四五六七八九十百千万亿]+\s*(?:字|词|篇|份|个|条|张|幅|章|节|部分)", task):
        return True
    # 数字后无单位词的口语省略（「少于五千」「得有三张」）
    if re.search(r"(?:不少于|不低于|至少|别少于|少于|得有|要有|来)\s*"
                 r"[零〇一二两三四五六七八九十百千万亿]+", task):
        return True
    return False


def _validate(raw: Any) -> Optional[list[Requirement]]:
    """LLM 输出 → Requirement 列表；非法结构返回 None（调用方降级）。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw, dict):
        return None
    items = raw.get("requirements")
    if not isinstance(items, list):
        return None

    out: list[Requirement] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        kind = str(it.get("kind") or "")
        tier = str(it.get("tier") or "")
        if kind not in ("length", "sections", "sources", "figures"):
            continue
        if tier not in ("strict", "flex", "vague"):
            continue
        quote = str(it.get("quote") or "").strip()
        if not quote:
            continue   # 无 quote 不可审计，丢弃
        try:
            lo = int(it["min"]) if it.get("min") is not None else None
            hi = int(it["max"]) if it.get("max") is not None else None
        except (TypeError, ValueError):
            lo = hi = None
        if tier != "vague" and lo is None and hi is None:
            continue   # 可度量要求必须至少有一个边界
        unit = str(it.get("unit") or "")
        if kind == "length" and unit not in ("chars", "words"):
            unit = "chars"
        elif kind == "sections":
            unit = "headings"
        elif kind == "figures":
            unit = "images"
        elif kind == "sources" and unit not in ("arxiv", "web", "any"):
            unit = "any"
        if tier == "flex" and lo is not None and hi is None:
            d = max(1, int(lo * FLEX_TOLERANCE))
            lo, hi = max(0, lo - d), lo + d
        out.append(Requirement(kind=kind, tier=tier, min=lo, max=hi, unit=unit,
                               label=_label(kind, tier, lo, hi, unit), quote=quote))
    return out


def _label(kind: str, tier: str, lo: Optional[int], hi: Optional[int], unit: str) -> str:
    """人读标签（评审指令 / 评审卡用）。"""
    if tier == "vague":
        return "模糊要求"
    unit_cn = {"chars": "字", "words": "词", "headings": "个章节",
               "images": "张图", "arxiv": "篇论文", "web": "个网页", "any": "份互联网资料"}.get(unit, "")
    if tier == "flex":
        return f"约 {lo}–{hi} {unit_cn}" if lo is not None and hi is not None else f"约 {unit_cn}"
    if lo is not None and hi is not None:
        return f"{lo}–{hi} {unit_cn}"
    if lo is not None:
        return f"不少于 {lo} {unit_cn}"
    if hi is not None:
        return f"不超过 {hi} {unit_cn}"
    return unit_cn


def parse_requirements_llm(
    task: str,
    *,
    call_llm: Optional[Callable[[str, str], Any]] = None,
    force: bool = False,
) -> Optional[list[Requirement]]:
    """正则快路径 + LLM 语义复核。

    返回 ``None`` 表示 LLM 未介入（走纯正则）或不可用（调用方回退正则结果）。

    Args:
        task: 任务原话。
        call_llm: ``(system, user) -> str | dict``。宿主注入（不直接依赖 planify，
            保持本模块可单测）。为 None 时直接返回 None（纯正则）。
        force: 跳过可疑语境判据，强制走 LLM（测试用）。
    """
    if not task or call_llm is None:
        return None
    regex_result = parse_requirements(task)
    if not force and not needs_llm_review(task, regex_result):
        return None   # 快路径：正则结果可信，零 LLM 成本

    try:
        raw = call_llm(SYSTEM_PROMPT, task)
    except Exception as e:  # noqa: BLE001
        logger.warning("要求解析 LLM 调用失败，回退正则：%s", e)
        return None

    parsed = _validate(raw)
    if parsed is None:
        logger.warning("要求解析 LLM 返回非法结构，回退正则")
        return None
    logger.info("要求解析：正则 %d 项 → LLM %d 项", len(regex_result), len(parsed))
    return parsed
