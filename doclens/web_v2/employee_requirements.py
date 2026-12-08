"""任务明示要求的解析与度量（ADR-0072）。

用户派活时常在任务原话里写「不少于 3000 字」「至少 5 个章节」「下载 5 篇
论文」。这类要求客观、可数，由宿主确定性度量并写进评审指令；是否达标、
扣多少分仍由评审员判断，宿主只对**明确要求**做封顶兜底。

四档解析（见 ``parse_requirements``）：

- **明确**（strict）：不少于 / 至少 / 必须 / 区间 / 不超过，及不带限定词的
  数字——「3000 字」即下限（用户没写「不超过」就是没有上限）。完整度量 +
  封顶兜底。
- **弹性**（flex）：左右 / 约 / 大约。度量但只报事实（容差 ±10%）。
- **模糊**（vague）：内容要充实。不度量，原话转述给评审员。
- **泛称**（「检索 5 篇」未指明论文或网页）：**合计度量，执行力度等同明确要求**
  （2026-12-05 真机修订：首轮验收里泛称「至少检索 10 篇」实测 6，三轮评审都放过了——
  评审员没有独立核实手段，检索量只能听宿主的，不封顶不可靠）。

**只在先做后评下适用**（先评后做完全不做）：既有对象本来就有字数和章节，
预检时达标不代表员工做了事；「新增了多少字」在非 git 目录无法有意义地度量。

度量读文件但不改它们。treesearch 解析器是 async、同步驱动用 ``asyncio.run``，
故 ``measure()`` **不能在事件循环线程内调用**——调用方须经 ``asyncio.to_thread``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 弹性要求的容差（「3000 字左右」→ 2700–3300）；常量，不做成配置
FLEX_TOLERANCE = 0.10

#: 不计入字数与章节的产物目录子目录（临时文件、下载的论文工作副本）
EXCLUDED_SUBDIRS: frozenset[str] = frozenset({"tmp", "论文"})

#: 可直接按文本读的扩展名
TEXT_EXTS: frozenset[str] = frozenset({".md", ".markdown", ".txt", ".rst"})

#: 走 treesearch 解析器取纯文本的扩展名（其余扩展名不可计数）
PARSER_EXTS: frozenset[str] = frozenset({".docx", ".pdf", ".html", ".htm", ".pptx"})

#: 计入「互联网检索量」的工具（按来源去重）。搜索调用不算——只拿到摘要，
#: 没有取到正文；本地读取与知识库搜索一律不算。
ARXIV_DOWNLOAD_TOOLS: frozenset[str] = frozenset({
    "mcp__arxiv__download", "mcp__arxiv__download_pdf", "mcp__arxiv__download_many",
})
#: arXiv 核实工具（2026-12-08）：核实候选论文真实性也是「取到资料」，计入检索量。
#: 与 S2 核实同口径，但 arXiv 免 key 无配额问题——未认证 S2 常 429。
ARXIV_VERIFY_TOOLS: frozenset[str] = frozenset({"mcp__arxiv__verify"})
WEB_FETCH_TOOLS: frozenset[str] = frozenset({
    "mcp__anysearch__extract", "webfetch",
})

MEASURABLE_TIERS = frozenset({"strict", "flex", "generic"})

#: 图片文件扩展名（图表要求按「产物目录里的图片文件 + 正文内嵌引用」计）
IMAGE_EXTS: frozenset[str] = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp",
})

#: 图表要求的对象词（「至少 5 张图」「不少于 3 个图表」「配 2 张配图」）
FIGURE_WORDS = r"(?:图表|配图|插图|图片|组图|图)"

#: 图表产出不在工具调用记录里（绘图脚本经 shell 运行，工具名无法区分画图与其他
#: 命令），按**产物目录里的图片文件 + 正文内嵌引用**度量。


@dataclass
class Requirement:
    """一条从任务原文解析出的明示要求。"""

    kind: str          # length | sections | sources | figures
    tier: str          # strict | flex | vague | generic
    min: Optional[int] = None
    max: Optional[int] = None
    unit: str = ""     # length: chars | words；sources: arxiv | web | any；figures: images
    label: str = ""    # 人读标签（评审指令 / 评审卡用）
    quote: str = ""    # 任务原文片段


@dataclass
class Measures:
    """一次评审前对任务明示要求的度量结果。"""

    requirements: list[Requirement] = field(default_factory=list)
    #: 字数：{cjk, words, files: [{path, cjk, words} | {path, skipped}]}
    length: Optional[dict] = None
    #: 章节：{levels: {"H1": n, ...}, headings: [[level, title, has_body]], ok: bool | None}
    sections: Optional[dict] = None
    #: 检索量：{arxiv, web, total, items: [{kind, ref}]}
    sources: Optional[dict] = None
    #: 图表：{files: n, embedded: n, total: n, items: [{path, embedded}]}
    figures: Optional[dict] = None
    #: 明确要求里未达标项的标签（非空 → 封顶兜底）
    unmet: list[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        """有任一可度量要求才介入；vague 与空不介入。"""
        return any(r.tier in MEASURABLE_TIERS for r in self.requirements)

    def to_payload(self) -> dict:
        return {
            "requirements": [
                {"kind": r.kind, "tier": r.tier, "min": r.min, "max": r.max,
                 "unit": r.unit, "label": r.label, "quote": r.quote}
                for r in self.requirements
            ],
            "length": self.length, "sections": self.sections, "sources": self.sources,
            "figures": self.figures, "unmet": list(self.unmet),
        }

    @classmethod
    def from_payload(cls, data: Optional[dict]) -> "Measures":
        if not isinstance(data, dict):
            return cls()
        reqs = []
        for r in data.get("requirements") or []:
            if not isinstance(r, dict):
                continue
            try:
                lo = int(r["min"]) if r.get("min") is not None else None
                hi = int(r["max"]) if r.get("max") is not None else None
            except (TypeError, ValueError):
                lo = hi = None
            reqs.append(Requirement(
                kind=str(r.get("kind", "")), tier=str(r.get("tier", "")),
                min=lo, max=hi, unit=str(r.get("unit", "")),
                label=str(r.get("label", "")), quote=str(r.get("quote", "")),
            ))
        return cls(requirements=reqs, length=data.get("length") or None,
                   sections=data.get("sections") or None, sources=data.get("sources") or None,
                   figures=data.get("figures") or None,
                   unmet=[str(x) for x in data.get("unmet") or []])


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

_NUM = r"(\d+(?:\.\d+)?)"
_K = r"(万|千|k|w)?"
_FLEX_AFTER = r"\s*(?:左右|上下|大约|大概|约|差不多|前后)"


def _scale(num: str, k: Optional[str]) -> int:
    n = float(num)
    if k in ("万", "w"):
        return int(n * 10_000)
    if k in ("千", "k"):
        return int(n * 1_000)
    return int(n)


def _length_label(lo: Optional[int], hi: Optional[int], unit: str) -> str:
    u = "词" if unit == "words" else "字"
    if lo is not None and hi is not None:
        return f"{lo}–{hi} {u}"
    if hi is not None:
        return f"不超过 {hi} {u}"
    return f"不少于 {lo} {u}"


class _Spans:
    """已消费的字符区间：避免同一处数字被多条规则重复解析。"""

    def __init__(self) -> None:
        self.spans: list[tuple[int, int]] = []

    def free(self, a: int, b: int) -> bool:
        return all(b <= s or a >= e for s, e in self.spans)

    def take(self, a: int, b: int) -> None:
        self.spans.append((a, b))


# ---------------------------------------------------------------------------
# 中文数字 → 阿拉伯数字（预处理）
# ---------------------------------------------------------------------------

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000}
_CN_BIG = {"万": 10_000, "亿": 100_000_000}
#: 紧跟这些单位词的中文数字才转换（避免把「一句话」「三思」里的字当数字）。
#: ``(?<![\d.])``：「2 万字」里的「万」是量级词（阿拉伯数字后），由 ``_K`` 处理，
#: 不归一化——否则「2 万字」会变成「2 10000字」被重复解析。
_CN_AFTER = r"(?=字|词|章节|节|篇|份|个|条|页|张|家|[-–~至到])"
_RE_CN_NUM = re.compile(r"(?<![\d.])[零〇一二两三四五六七八九十百千万亿]+" + _CN_AFTER)


def _cn_to_int(s: str) -> Optional[int]:
    """中文数字串 → 整数。支持「一万二」「两万五」这类口语省略尾单位。
    不合法（如「万」单独出现、「十十」）返回 None。"""
    if not any(ch in _CN_DIGIT or ch == "十" for ch in s):
        return None
    total = 0           # 已结算的大数（万/亿）累计
    section = 0         # 当前万以内段
    num = 0             # 当前累积的个位数
    for ch in s:
        if ch in _CN_DIGIT:
            num = _CN_DIGIT[ch]
        elif ch in _CN_UNIT:
            u = _CN_UNIT[ch]
            if num == 0 and section == 0:
                num = 1                                  # 「十万」= 十 个万
            section += num * u
            num = 0
        elif ch in _CN_BIG:
            b = _CN_BIG[ch]
            if num == 0 and section == 0 and total == 0:
                return None                              # 「万」开头不合法
            if b == 10_000:
                total += (section + num) * b
            else:
                total = (total + section + num) * b
            section = num = 0
        else:
            return None
    # 「一万二」：total=10000, num=2 → 12000（口语省略「千」）
    if total >= 10_000 and num and section == 0:
        return total + num * 1000
    return total + section + num


def _normalize_cn_numerals(text: str) -> str:
    """把紧跟单位词的中文数字替换为阿拉伯数字（「一万字」→「10000字」）。

    后续所有正则在替换后的文本上跑；``quote`` 也取自替换后文本——显示
    「不少于 10000 字」而原文是「不少于一万字」，语义等价，省掉位置映射。
    """
    return _RE_CN_NUM.sub(lambda m: str(_cn_to_int(m.group(0)) or m.group(0)), text)


def parse_requirements(task: str) -> list[Requirement]:
    """从任务原文解析字数 / 章节 / 互联网检索量要求。

    只收带数字的表述（阿拉伯或中文数字）；「内容要充实」这类模糊要求收为
    vague 档（原话转述）。同一对象词出现多次时全部保留（不合并）——
    评审员看到的是任务原貌。
    """
    out: list[Requirement] = []
    if not task:
        return out
    used = _Spans()
    task = _normalize_cn_numerals(task)

    # ---- 字数：区间 → 只上限 → 下限/裸数字/弹性 → 英文词数 ----
    for m in re.finditer(rf"{_NUM}\s*{_K}?\s*[字词]?\s*[-–~至到]\s*{_NUM}\s*{_K}?\s*([字词])", task):
        used.take(*m.span())
        n1, n2 = _scale(m.group(1), m.group(2)), _scale(m.group(3), m.group(4))
        unit = "words" if m.group(5) == "词" else "chars"
        out.append(Requirement("length", "strict", n1, n2, unit, _length_label(n1, n2, unit), m.group(0)))
    # 上限词：前置（不超过/最多/控制在/限于）+ 后置（以内/以下/之内/内）。
    # 「6 张以内」「5000 字以下」是上限，不补会被当**下限**处理（2026-12-08 真机：
    # task 写「plotting_plan 的图数量控制在 6 张以内」被解析成「至少 6 张图」）。
    for m in re.finditer(rf"(?:不超过|不多于|最多|不得超过|不能超过|不高于|限于|控制在)\s*{_NUM}\s*{_K}?\s*([字词])", task):
        if used.free(*m.span()):
            used.take(*m.span())
            n = _scale(m.group(1), m.group(2))
            unit = "words" if m.group(3) == "词" else "chars"
            out.append(Requirement("length", "strict", None, n, unit, _length_label(None, n, unit), m.group(0)))
    for m in re.finditer(rf"{_NUM}\s*{_K}?\s*([字词])\s*(?:以内|以下|之内|之内不超过)", task):
        if used.free(*m.span()):
            used.take(*m.span())
            n = _scale(m.group(1), m.group(2))
            unit = "words" if m.group(3) == "词" else "chars"
            out.append(Requirement("length", "strict", None, n, unit, _length_label(None, n, unit), m.group(0)))
    for m in re.finditer(rf"{_NUM}\s*{_K}?\s*([字词])(?!数|条|典|幕|母)", task):
        if not used.free(*m.span()):
            continue
        # 英文标识符紧邻的数字不是字数：「Section 1字不改」里的「1字」是编号
        # （2026-12-08 真机：被解析成「不少于 1 字」→ 判未达标）。数字前紧跟
        # 英文单词/下划线/点号（标识符语境）时跳过。
        if re.search(r"[A-Za-z_][A-Za-z0-9_.]*\s*$", task[max(0, m.start() - 16):m.start()]):
            continue
        used.take(*m.span())
        n = _scale(m.group(1), m.group(2))
        unit = "words" if m.group(3) == "词" else "chars"
        a, b = m.start(), m.end()
        before = task[max(0, a - 6):a]
        # 弹性词在**数字之前**也算弹性：「约 3000 字」「大约 5.0 万字符」是估算陈述，
        # 不是硬下限（2026-12-08 真机：主会话 task 写「正文估算约 5.0 万字符」被解析成
        # 「不少于 50000 字」→ 论文执笔人三轮原始分 90→92→97 全被封顶到 84，耗尽）。
        # 英文词数规则已有此检查，字数规则此前漏了。
        flex = re.match(_FLEX_AFTER, task[b:]) is not None or re.search(
            r"(?:大约|大概|约|差不多|预计|估算)\s*$", before) is not None
        if flex:
            d = int(n * FLEX_TOLERANCE)
            lo, hi, tier = max(0, n - d), n + d, "flex"
        elif re.search(r"(?:不少于|不低于|至少|起码|必须达到|必须|以上|超过|高于)\s*$", before):
            lo, hi, tier = n, None, "strict"
        else:
            lo, hi, tier = n, None, "strict"       # 裸数字 = 下限（ADR-0072 §3）
        quote = task[max(0, a - 5):min(len(task), b + 3)].strip()
        out.append(Requirement("length", tier, lo, hi, unit, _length_label(lo, hi, unit), quote))
    for m in re.finditer(r"(\d+)\s*(words?|词)", task, re.I):
        if not used.free(*m.span()):
            continue
        # 英文标识符紧邻的数字不是词数：「Figure 2词说明」里的「2词」是编号
        # （与字数规则同口径，见上方 `_NUM...([字词])` 的标识符排除）。
        if re.search(r"[A-Za-z_][A-Za-z0-9_.]*\s*$", task[max(0, m.start() - 16):m.start()]):
            continue
        used.take(*m.span())
        n = int(m.group(1))
        before = task[max(0, m.start() - 4):m.start()]
        flex = re.match(_FLEX_AFTER, task[m.end():]) or re.search(r"(?:大约|大概|约|差不多)\s*$", before)
        if flex:
            d = int(n * FLEX_TOLERANCE)
            out.append(Requirement("length", "flex", max(0, n - d), n + d, "words", f"约 {n} words", m.group(0)))
        else:
            out.append(Requirement("length", "strict", n, None, "words", f"不少于 {n} words", m.group(0)))

    # ---- 章节 ----
    # 排除序数引用：「日志第 4 节的 6 条假设」里的「第 4 节」是**位置引用**不是数量
    # 要求（2026-12-08 真机：task 里无任何章节数要求，却被解析出「至少 4 个节」，
    # 宿主度量把分数封顶、员工无法满足）。负向后行排除「第/其/本/该/上/下/前/后」等
    # 序数前缀与英文序数（section 4 / 4th section）。
    for m in re.finditer(r"(\d+)\s*(?:个|大)?\s*(章节|小节|大节|部分|章|节)(?!点)", task):
        if not used.free(*m.span()):
            continue
        a, b = m.span()
        before = task[max(0, a - 4):a]
        after = task[b:b + 6]
        if re.search(r"(?:第|其|本|该|上|下|前|后|每|各)\s*$", before) or re.match(
                r"\s*(?:节|章|部分|小节|的|里|中|内)", after):
            continue
        # 章节符号/小节编号引用：「§2.7」「§1.1」「2.7 节」不是数量要求
        # （2026-12-08 真机）。`(\d+)` 会从 `2.7` 里取到 `7`，故数字前紧跟
        # 小数点/§/# 时跳过——小节号是「章.节」两级编号，不是数量。
        if re.search(r"[§#]\s*$", before) or re.search(r"\.\s*$", before):
            continue
        if re.search(r"(?:section|chapter|part)\s*$", before, re.I) or re.match(
                r"\s*(?:st|nd|rd|th)\b", after, re.I):
            continue
        # 产物描述不是数量要求：「写 Introduction 与 Related Work 两节」「已填两节」
        # （中文数字归一化成 `2节`，2026-12-08 真机被解析成「至少 2 个节」）。
        # 判据：**无量词**（个/章/部分/小节）且数字前是描述性语境——紧贴英文标识符、
        # 括号/顿号，或前文是「写/填/含/包含/保证/覆盖/产出」等动词。
        if not m.group(0).strip().startswith((m.group(1) + "个", m.group(1) + "大")):
            has_quantifier = bool(re.match(rf"{re.escape(m.group(1))}\s*(?:个|大)\s*", m.group(0)))
            if not has_quantifier and (
                re.search(r"[A-Za-z_)）】\]]\s*$", before)
                or re.search(r"(?:写|填|含|包含|保证|覆盖|产出|生成|续写|补)\s*$", before)
            ):
                continue
        used.take(*m.span())
        n = int(m.group(1))
        what = "章节" if m.group(2) in ("章节", "章", "部分", "大节") else m.group(2)
        out.append(Requirement("sections", "strict", n, None, "headings", f"至少 {n} 个{what}", m.group(0)))

    # ---- 图表：「至少 5 张图」「不少于 3 个图表」。先于检索量解析——「下载 5 张图」
    # 否则会被检索量的泛称分支吃掉（图表不是互联网资料）。
    for m in re.finditer(rf"(\d+)\s*(?:张|幅|组|个)\s*({FIGURE_WORDS})(?!书馆|层|纸|盘|库)", task):
        if not used.free(*m.span()):
            continue
        before = task[max(0, m.start() - 6):m.start()]
        # 「下载 5 张图片」「收集 3 张图」是资料检索，不是图表要求——留给检索量规则
        if re.search(r"(?:下载|收集|抓取|检索|找来|搜寻)\s*$", before):
            continue
        # 陈述性数量不是要求：「plotting_plan 共 13 张图」是描述既有计划，
        # 不是「至少 13 张」（2026-12-08 真机：被判未达标 → 配图员工无法满足）。
        if re.search(r"(?:共|共含|合计|总共|一共|已有|现有|计划|原定)\s*$", before):
            continue
        used.take(*m.span())
        n = int(m.group(1))
        what = m.group(0)[m.group(0).index(m.group(1)) + len(m.group(1)):].strip()   # 含量词，如「张图」「个图表」
        a, b = m.start(), m.end()
        flex = re.match(_FLEX_AFTER, task[b:]) or re.search(r"(?:大约|大概|约|差不多)\s*$", before)
        if flex:
            d = max(1, int(n * FLEX_TOLERANCE))
            out.append(Requirement("figures", "flex", max(0, n - d), n + d, "images",
                                   f"约 {n} {what}", m.group(0)))
        elif re.match(r"\s*(?:以内|以下|之内)", task[b:]) or re.search(
                r"(?:不超过|不多于|最多|不得超过|不能超过|不高于|限于|控制在)\s*$", before):
            # 上限：「图数量控制在 6 张以内」不是「至少 6 张」（2026-12-08 真机）
            out.append(Requirement("figures", "strict", None, n, "images",
                                   f"不超过 {n} {what}", m.group(0)))
        else:
            out.append(Requirement("figures", "strict", n, None, "images",
                                   f"至少 {n} {what}", m.group(0)))

    # 「6 张以内」「3 幅以下」——量词后**没有**图字，原正则要求量词后必须跟
    # FIGURE_WORDS 故漏掉。上下文有「图/配图/图表」字样时按图数上限处理。
    for m in re.finditer(r"(\d+)\s*(?:张|幅|组)\s*(?:以内|以下|之内)", task):
        if not used.free(*m.span()):
            continue
        before = task[max(0, m.start() - 12):m.start()]
        if not re.search(r"(?:图|表)", before):
            continue
        used.take(*m.span())
        n = int(m.group(1))
        out.append(Requirement("figures", "strict", None, n, "images",
                               f"不超过 {n} 张图", m.group(0)))

    # ---- 互联网检索量：对象词明确 → 只数对应来源；泛称 → 合计。
    # 两者都是 strict（2026-12-05 真机修订）：首轮验收里泛称「至少检索 10 篇」
    # 实测 6，三轮评审都放过了——评审员没有独立核实手段，看到「来源表 18 条」
    # 就认为够了。检索量与字数不同：字数评审员自己能看，检索量只能听宿主的，
    # 「不得判为达标」的声明对它尤其必要。
    for m in re.finditer(
        r"(?:检索|下载|参考|引用|找|收集|阅读|读|查|浏览|抓取|看)[^。；;,\n]{0,12}?"
        rf"(\d+)\s*(?:篇|份|个|条|家|张|幅)\s*(论文|文献|网页|网站|链接|页面|资料|来源|文章|报告|博客|新闻|图片|图)?",
        task,
    ):
        if not used.free(*m.span()):
            continue
        # 区间不是要求：「引用库规模以 20–30 篇为准」里的「30 篇」是范围上界，
        # 不是「至少 30 篇」（2026-12-08 真机：被解析成检索 30 份 → 封顶 4 轮耗尽）。
        # **用数字组的 span**——整个匹配的 span 含前缀动词（从「引用」起），
        # 取它的 before 会是空字符串，检查必然漏判。
        a, b = m.span(1)
        before = task[max(0, a - 12):a]
        after = task[b:b + 10]
        if re.search(r"[-–—~至到]\s*$", before):
            continue
        if re.search(r"(?:规模|数量|范围|控制在|限制在)\s*$", before) and re.match(
                r"\s*(?:为准|左右|之间|以内|以下|上下)", after):
            continue
        used.take(*m.span())
        n, what = int(m.group(1)), (m.group(2) or "")
        if what in ("论文", "文献"):
            out.append(Requirement("sources", "strict", n, None, "arxiv", f"下载至少 {n} 篇{what}", m.group(0)))
        elif what in ("网页", "网站", "链接", "页面", "博客", "新闻"):
            out.append(Requirement("sources", "strict", n, None, "web", f"抓取至少 {n} 个{what}", m.group(0)))
        else:
            out.append(Requirement("sources", "strict", n, None, "any", f"检索至少 {n} 份互联网资料", m.group(0)))

    # ---- 模糊：只收未被数字规则吃掉的片段 ----
    for m in re.finditer(r"(内容要充实|写得详细(?:一点)?|详细一点|篇幅(?:要)?够|多找些资料|多检索|多下载|尽量多)", task):
        if used.free(*m.span()):
            out.append(Requirement("length", "vague", label=m.group(0), quote=m.group(0)))

    return out


# ---------------------------------------------------------------------------
# 度量：文件收集
# ---------------------------------------------------------------------------


def collect_files(artifact_dir: Path, workdir: Path, declared: Optional[list[str]]) -> list[Path]:
    """计数对象：优先员工申报的交付文件；未申报则取产物目录下全部文件
    （排除 ``tmp/`` 与 ``论文/``）。目录递归；不存在的申报路径忽略。"""
    files: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        try:
            rp = p.resolve()
        except OSError:
            return
        if rp in seen or not rp.exists():
            return
        if rp.is_dir():
            for q in sorted(rp.rglob("*")):
                if q.is_file() and not any(part in EXCLUDED_SUBDIRS for part in q.relative_to(rp).parts):
                    _add(q)
            return
        if not any(part in EXCLUDED_SUBDIRS for part in rp.parts):
            seen.add(rp)
            files.append(rp)

    root = Path(artifact_root(artifact_dir, workdir))
    for raw in declared or []:
        p = Path(str(raw))
        _add(p if p.is_absolute() else root / p)
    if not files:
        for q in sorted(Path(artifact_dir).rglob("*")):
            if q.is_file():
                rel_parts = q.relative_to(artifact_dir).parts
                if len(rel_parts) > 1 and rel_parts[0] in EXCLUDED_SUBDIRS:
                    continue
                _add(q)
    return files


def artifact_root(artifact_dir: Path, workdir: Path) -> Path:
    """申报路径的解析基准：申报是相对**知识库工作目录**的（与
    ``validate_delivery_declaration`` 同口径），不是相对产物目录。"""
    return Path(workdir)


# ---------------------------------------------------------------------------
# 度量：图表
# ---------------------------------------------------------------------------

#: Markdown 图片引用：``![alt](path)``；也认 HTML ``<img src="...">``
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)]*[\"'])?\s*\)")
_HTML_IMAGE = re.compile(r"""<img[^>]+src\s*=\s*["']([^"']+)["']""", re.I)


def count_figures(files: list[Path], artifact_dir: Path, workdir: Path) -> dict:
    """图表度量：产物目录里的图片文件数 + 正文里内嵌（指向图片的）引用数。

    一张图既落盘又被正文引用只算一次（按规范化相对路径去重）。正文引用了
    产物目录外的图片（知识库既有图片）也算——任务要的是「报告里有图」，
    不是「员工画了图」；但引用不存在的路径不算（悬空引用不是图）。
    """
    try:
        art_abs = artifact_dir.resolve()
    except OSError:
        art_abs = artifact_dir
    wd_abs = workdir.resolve()

    seen: set[str] = set()
    items: list[dict] = []

    def _key(p: Path) -> Optional[str]:
        try:
            rp = p.resolve()
        except OSError:
            return None
        try:
            return rp.relative_to(wd_abs).as_posix()
        except ValueError:
            return rp.as_posix()

    def _norm_ref(ref: str, base_dir: Path) -> Optional[Path]:
        ref = ref.strip().split("#", 1)[0].split("?", 1)[0]
        if not ref or re.match(r"^[a-z][a-z0-9+.-]*:", ref, re.I):
            return None
        ref = ref.replace("\\", "/")
        p = Path(ref)
        if p.is_absolute() or re.match(r"^[a-z]:/", ref, re.I):
            return p                                   # 绝对路径 / Windows 盘符路径
        # Markdown 相对路径相对 .md 所在目录；员工也可能写相对知识库根的路径
        cand = base_dir / p
        return cand if cand.exists() else wd_abs / p

    for p in sorted(files, key=lambda x: x.as_posix().lower()):
        if p.suffix.lower() not in IMAGE_EXTS:
            continue
        k = _key(p)
        if k and k not in seen:
            seen.add(k)
            items.append({"path": k, "embedded": False, "in_artifact": True})

    embedded_only = 0
    for p in files:
        if p.suffix.lower() not in TEXT_EXTS:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        refs = _MD_IMAGE.findall(text) + _HTML_IMAGE.findall(text)
        for ref in refs:
            target = _norm_ref(ref, p.parent)
            if target is None:
                continue
            k = _key(target)
            if k is None:
                continue
            if k in seen:
                for it in items:
                    if it["path"] == k and not it["embedded"]:
                        it["embedded"] = True
                continue
            # 正文引用了产物目录外的既有图片：文件存在才算
            if target.exists() and target.suffix.lower() in IMAGE_EXTS:
                seen.add(k)
                embedded_only += 1
                items.append({"path": k, "embedded": True, "in_artifact": False})
    n_files = sum(1 for it in items if it["in_artifact"])
    n_in_art_embedded = sum(1 for it in items if it["in_artifact"] and it["embedded"])
    return {"files": n_files, "embedded": embedded_only, "total": len(items), "items": items,
            "embedded_in_artifact": n_in_art_embedded}


# ---------------------------------------------------------------------------
# 度量：字数
# ---------------------------------------------------------------------------

# 剔除：frontmatter / 代码块 / HTML 注释 / 图片 / 链接（只留文字）/ 行内代码
_STRIP_FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.S)
_STRIP_CODE = re.compile(r"```.*?```", re.S)
_STRIP_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_STRIP_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_TO_TEXT = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_HEADING_MARK = re.compile(r"^\s{0,3}#{1,6}\s*", re.M)
_LIST_MARK = re.compile(r"^(\s*)[-*+]\s+", re.M)
_ORDERED_MARK = re.compile(r"^(\s*)\d+\.\s+", re.M)
_QUOTE_MARK = re.compile(r"^(\s*)>\s?", re.M)
_TABLE_SEP = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{0,}:?\s*\|?\s*$|^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$", re.M)
_BOLD_ITALIC = re.compile(r"(\*\*|__|\*|_)(?=\S)|(?<=\S)(\*\*|__)", re.M)
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\u3040-\u30ff\uac00-\ud7af\u3400-\u4dbf]")
_PUNCT_OR_SYMBOL = re.compile(r"[\W_]+", re.U)


def count_text(text: str) -> tuple[int, int]:
    """(汉字数, 英文词数)——分开计、不互相折算。

    汉字 / 假名 / 韩文每字计 1；其余文字按空白切分计词，标点不计。
    """
    cjk = len(_CJK_CHAR.findall(text))
    rest = _CJK_CHAR.sub(" ", text)
    words = 0
    for tok in rest.split():
        # 只含标点/符号的 token 不算词
        if _PUNCT_OR_SYMBOL.sub("", tok):
            words += 1
    return cjk, words


def markdown_to_plain(text: str) -> str:
    """Markdown → 可计数纯文本：去 frontmatter、代码块、HTML 注释、图片、
    行内代码、标题/列表/引用标记、表格分隔线；链接只留文字。"""
    t = _STRIP_FRONTMATTER.sub("", text)
    t = _STRIP_CODE.sub("", t)
    t = _STRIP_HTML_COMMENT.sub("", t)
    t = _STRIP_IMAGE.sub("", t)
    t = _LINK_TO_TEXT.sub(r"\1", t)
    t = _INLINE_CODE.sub("", t)
    t = _HEADING_MARK.sub("", t)
    t = _LIST_MARK.sub("", t)
    t = _ORDERED_MARK.sub("", t)
    t = _QUOTE_MARK.sub("", t)
    t = _TABLE_SEP.sub("", t)
    t = _BOLD_ITALIC.sub("", t)
    # 表格竖线与残留的分隔线去掉，单元格里只留文字
    t = t.replace("|", " ")
    return re.sub(r"[ \t]+", " ", t)


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _read_via_parser(path: Path) -> Optional[str]:
    """treesearch 解析器取纯文本（docx / pdf / html / pptx）。失败返回 None。"""
    try:
        from treesearch.parsers.registry import get_parser

        parser = get_parser(path.suffix.lower())
        if parser is None:
            return None

        def _nodes_text(nodes) -> str:
            parts: list[str] = []
            for node in nodes or []:
                if node.get("title"):
                    parts.append(str(node["title"]))
                if node.get("text"):
                    parts.append(str(node["text"]))
                parts.append(_nodes_text(node.get("nodes") or []))
            return "\n".join(p for p in parts if p)

        import asyncio

        raw = asyncio.run(parser(str(path)))
        return _nodes_text(raw.get("structure") or [])
    except Exception:  # noqa: BLE001 —— 度量失败跳过并注明（ADR-0072 §8）
        return None


def _arxiv_ids(inp: dict) -> list[str]:
    ids: list[str] = []
    if isinstance(inp.get("arxiv_id"), str) and inp["arxiv_id"]:
        ids.append(re.sub(r"v\d+$", "", inp["arxiv_id"]))
    for x in inp.get("arxiv_ids") or []:
        if isinstance(x, str) and x:
            ids.append(re.sub(r"v\d+$", "", x))
    return ids


def _web_key(inp: dict) -> Optional[str]:
    url = inp.get("url") or inp.get("link") or inp.get("href")
    if not isinstance(url, str) or not url:
        return None
    url = url.strip().rstrip("/")
    return url.split("#", 1)[0] or None


def _s2_titles(inp: dict) -> list[str]:
    """Semantic Scholar 核实工具的标题列表（``title`` 或 ``titles``）。"""
    out: list[str] = []
    t = inp.get("title")
    if isinstance(t, str) and t.strip():
        out.append(t.strip().lower())
    for x in inp.get("titles") or []:
        if isinstance(x, str) and x.strip():
            out.append(x.strip().lower())
    return out


def count_sources(tool_calls: list[dict]) -> dict:
    """从工具调用记录统计互联网检索量（按来源去重；出错的调用不算）。

    三类来源：arXiv 下载（按 id 去版本号）、网页抓取（按 URL 去 fragment）、
    arXiv 核实（按标题归一化去重）。
    """
    arxiv: set[str] = set()
    web: set[str] = set()
    s2: set[str] = set()
    for tc in tool_calls or []:
        if tc.get("is_error"):
            continue
        name = tc.get("name") or ""
        inp = tc.get("input") if isinstance(tc.get("input"), dict) else {}
        if name in ARXIV_DOWNLOAD_TOOLS:
            arxiv.update(_arxiv_ids(inp))
        elif name in WEB_FETCH_TOOLS:
            k = _web_key(inp)
            if k:
                web.add(k)
        elif name in ARXIV_VERIFY_TOOLS:
            s2.update(_s2_titles(inp))
    return {"arxiv": len(arxiv), "web": len(web), "s2": len(s2),
            "total": len(arxiv) + len(web) + len(s2),
            "items": [{"kind": "arxiv", "ref": x} for x in sorted(arxiv)]
                     + [{"kind": "web", "ref": x} for x in sorted(web)]
                     + [{"kind": "verify", "ref": x} for x in sorted(s2)]}


# ---------------------------------------------------------------------------
# 度量：章节
# ---------------------------------------------------------------------------


def heading_tree(text: str) -> list[list]:
    """Markdown 标题树：[[level, title, has_body], ...]（按出现顺序）。"""
    lines = text.split("\n")
    out: list[list] = []
    in_code = False
    heads: list[tuple[int, str, int]] = []
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", ln)
        if m:
            heads.append((len(m.group(1)), m.group(2).strip(), i))
    for idx, (lvl, title, line_no) in enumerate(heads):
        end = heads[idx + 1][2] if idx + 1 < len(heads) else len(lines)
        body = "\n".join(lines[line_no + 1:end]).strip()
        out.append([lvl, title, bool(body)])
    return out


def _parser_headings(path: Path) -> list[list]:
    try:
        from treesearch.parsers.registry import get_parser

        parser = get_parser(path.suffix.lower())
        if parser is None:
            return []
        import asyncio

        raw = asyncio.run(parser(str(path)))
        out: list[list] = []

        def _walk(nodes, level: int) -> None:
            for node in nodes or []:
                if node.get("title"):
                    body = str(node.get("text") or node.get("summary") or "").strip()
                    out.append([level, str(node["title"]), bool(body)])
                    _walk(node.get("nodes") or [], level + 1)
                else:
                    _walk(node.get("nodes") or [], level)

        _walk(raw.get("structure") or [], 1)
        return out
    except Exception:  # noqa: BLE001
        return []


def section_counts(headings: list[list]) -> dict:
    """章节的结构事实：各层计数、最高内容层、不含文档标题的总数（供封顶判定）。"""
    levels: dict[str, int] = {}
    for lvl, _t, has_body in headings:
        if has_body:
            levels[f"H{lvl}"] = levels.get(f"H{lvl}", 0) + 1
    top = min((l for l, _t, has_body in headings if has_body), default=None)
    # 「最高内容层」：文档标题（唯一的 H1）之下最高的一层；没有文档标题时就是最浅层
    h1 = [h for h in headings if h[0] == 1 and h[2]]
    others = [h for h in headings if h[0] > 1 and h[2]]
    if len(h1) == 1 and others:
        top_content = min(h[0] for h in others)
    elif h1 and not others:
        top_content = 1
    else:
        top_content = top
    top_content_n = sum(1 for l, _t, has_body in headings if has_body and l == top_content) if top_content else 0
    total_wo_title = len(others) if (len(h1) == 1 and others) else sum(1 for h in headings if h[2])
    return {
        "levels": dict(sorted(levels.items())),
        "top_content_level": top_content,
        "top_content_count": top_content_n,
        "total_without_title": total_wo_title,
        "headings": [list(h) for h in headings],
    }


def sections_unmet(counts: dict, need: int) -> Optional[bool]:
    """封顶判定（ADR-0072 §5）：最高内容层 < N **且** 不含文档标题的总数 < N
    才算不达标；口径有分歧时返回 None（交评审员）。空标题不计。"""
    if not counts or not counts.get("headings"):
        return True
    top = counts.get("top_content_count", 0)
    total = counts.get("total_without_title", 0)
    if top >= need or total >= need:
        return False
    return True


# ---------------------------------------------------------------------------
# 度量：总入口
# ---------------------------------------------------------------------------


def measure(artifact_dir: Path, workdir: Path, requirements: list[Requirement],
            declared: Optional[list[str]] = None,
            tool_calls: list[dict] | None = None) -> Measures:
    """评审前度量（在 worker 线程里跑）。度量失败的项跳过并注明，不抛。"""
    m = Measures(requirements=list(requirements))
    need_len = any(r.kind == "length" and r.tier in ("strict", "flex") for r in requirements)
    need_sec = any(r.kind == "sections" for r in requirements)
    need_src = any(r.kind == "sources" for r in requirements)
    need_fig = any(r.kind == "figures" for r in requirements)
    if not (need_len or need_sec or need_src or need_fig):
        return m

    files: list[Path] = []
    if need_len or need_sec or need_fig:
        try:
            files = collect_files(Path(artifact_dir), Path(workdir), declared)
        except Exception:  # noqa: BLE001
            files = []

    per_file: list[dict] = []
    cjk = words = 0
    headings: list[list] = []
    for p in files:
        ext = p.suffix.lower()
        try:
            if ext in TEXT_EXTS:
                text = markdown_to_plain(_read_text(p))
            elif ext in PARSER_EXTS:
                raw = _read_via_parser(p)
                if raw is None:
                    per_file.append({"path": p.name, "skipped": "解析失败"})
                    continue
                text = markdown_to_plain(raw)
            else:
                per_file.append({"path": p.name, "skipped": "不可计数"})
                continue
        except Exception as e:  # noqa: BLE001
            per_file.append({"path": p.name, "skipped": f"读取失败：{type(e).__name__}"})
            continue
        c, w = count_text(text)
        cjk += c
        words += w
        per_file.append({"path": p.name, "cjk": c, "words": w})
        if need_sec and ext in TEXT_EXTS:
            try:
                headings.extend(heading_tree(_read_text(p)))
            except Exception:  # noqa: BLE001
                pass
        elif need_sec and ext in PARSER_EXTS and raw is not None:
            headings.extend(_parser_headings(p))

    if need_len:
        m.length = {"cjk": cjk, "words": words, "files": per_file}
        for r in requirements:
            if r.kind != "length" or r.tier not in ("strict", "flex"):
                continue
            val = words if r.unit == "words" else cjk
            lo, hi = (r.min or 0), (r.max or 10**12)
            ok = lo <= val <= hi
            if not ok and r.tier == "strict":
                m.unmet.append(r.label)

    if need_sec:
        counts = section_counts(headings)
        m.sections = counts
        for r in requirements:
            if r.kind != "sections":
                continue
            if sections_unmet(counts, r.min or 0) is True:
                m.unmet.append(r.label)

    if need_src:
        m.sources = count_sources(tool_calls or [])
        for r in requirements:
            if r.kind != "sources":
                continue
            val = (m.sources["arxiv"] if r.unit == "arxiv"
                   else m.sources["web"] if r.unit == "web" else m.sources["total"])
            if r.tier == "strict" and val < (r.min or 0):
                m.unmet.append(r.label)

    if need_fig:
        try:
            m.figures = count_figures(files, Path(artifact_dir), Path(workdir))
        except Exception as e:  # noqa: BLE001
            m.figures = {"files": 0, "embedded": 0, "total": 0, "items": [],
                         "error": f"统计失败：{type(e).__name__}"}
        for r in requirements:
            if r.kind != "figures" or r.tier != "strict":
                continue
            val = m.figures["total"]
            if r.min is not None and val < r.min:
                m.unmet.append(r.label)
            elif r.max is not None and val > r.max:
                m.unmet.append(r.label)
    return m
