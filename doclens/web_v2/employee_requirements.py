"""任务明示要求的校验与度量（ADR-0072 / ADR-0133）。

要求的**语义理解在编排者**（主会话模型按 employee-orchestrator 技能规则提取、经用户确认），
宿主只接收结构化 ``requirements``：先 :func:`validate_requirements` 做结构校验（纯代码，
不看任务文本），再 :func:`measure` 确定性度量，把实测事实写进评审指令并在明确要求未达标时封顶兜底。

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

#: 产物目录内的宿主元数据文件（不参与计数）——目录名是任务哈希，任务原文写在这里
EXCLUDED_FILES: frozenset[str] = frozenset({"_task.md"})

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
# 校验：编排者传入的结构化要求 → Requirement 列表
# ---------------------------------------------------------------------------

KINDS = ("length", "sections", "sources", "figures")
TIERS = ("strict", "flex", "vague")


class RequirementValueError(ValueError):
    """结构不合法的要求（宿主拒绝派活，REQUIREMENTS_INVALID）。"""


_UNIT_CN = {"chars": "字", "words": "词", "headings": "个章节",
            "images": "张图", "arxiv": "篇论文", "web": "个网页", "any": "份互联网资料"}


def _label(kind: str, tier: str, lo: Optional[int], hi: Optional[int], unit: str) -> str:
    """人读标签（评审指令 / 评审卡用）。

    下限措辞按 kind：章节与图表用「至少 N 个章节 / 至少 N 张图」（与评审指令、
    返工指令历来措辞一致），字数与检索量用「不少于 N 字 / 不少于 N 篇论文」。
    上限与区间各类统一为「不超过」「lo–hi」。
    """
    if tier == "vague":
        return "模糊要求"
    unit_cn = _UNIT_CN.get(unit, "")
    lower_word = "至少" if kind in ("sections", "figures") else "不少于"
    if tier == "flex":
        if lo is not None and hi is not None:
            return f"约 {lo}–{hi} {unit_cn}"
        if lo is not None:
            return f"约 {lo} {unit_cn}"
        return f"约 {hi} {unit_cn}" if hi is not None else f"约 {unit_cn}"
    if lo is not None and hi is not None:
        return f"{lo}–{hi} {unit_cn}"
    if lo is not None:
        return f"{lower_word} {lo} {unit_cn}"
    if hi is not None:
        return f"不超过 {hi} {unit_cn}"
    return unit_cn


def validate_requirements(raw: object) -> list[Requirement]:
    """校验编排者传入的要求数组（ADR-0133）。

    逐条校验 kind / tier 枚举、min / max 为非负整数、可度量要求至少有一个边界、
    ``quote`` 非空（可审计）；按 kind 归一化 unit；flex 只给下限时按 ``FLEX_TOLERANCE``
    展开区间。任何一条不合法即抛 :class:`RequirementValueError`——**整单拒绝**，
    不做部分采纳（用户确认的是一份清单，宿主不得悄悄删改其中几条）。

    ``raw`` 必须是 list；``None`` / 缺失与不合法同样拒绝（必填语义，ADR-0133 §2）。
    """
    if not isinstance(raw, list):
        raise RequirementValueError("requirements 必须是数组（无可数要求时传 []）")
    out: list[Requirement] = []
    for i, it in enumerate(raw):
        where = f"requirements[{i}]"
        if not isinstance(it, dict):
            raise RequirementValueError(f"{where} 必须是对象")
        kind = str(it.get("kind") or "")
        tier = str(it.get("tier") or "")
        if kind not in KINDS:
            raise RequirementValueError(f"{where}.kind 须为 {'/'.join(KINDS)}，得到 {kind!r}")
        if tier not in TIERS:
            raise RequirementValueError(f"{where}.tier 须为 {'/'.join(TIERS)}，得到 {tier!r}")
        quote = str(it.get("quote") or "").strip()
        if not quote:
            raise RequirementValueError(f"{where}.quote 必填（用户原话片段，用于审计）")

        def _bound(name: str) -> Optional[int]:
            v = it.get(name)
            if v is None:
                return None
            if isinstance(v, bool) or not isinstance(v, int):
                raise RequirementValueError(f"{where}.{name} 须为整数或 null")
            if v < 0:
                raise RequirementValueError(f"{where}.{name} 不能为负")
            return v

        lo, hi = _bound("min"), _bound("max")
        if tier != "vague" and lo is None and hi is None:
            raise RequirementValueError(f"{where} 可度量要求须至少给出 min 或 max")
        if lo is not None and hi is not None and lo > hi:
            raise RequirementValueError(f"{where}.min 不能大于 max")
        unit = str(it.get("unit") or "")
        if kind == "length":
            unit = unit if unit in ("chars", "words") else "chars"
        elif kind == "sections":
            unit = "headings"
        elif kind == "figures":
            unit = "images"
        else:
            unit = unit if unit in ("arxiv", "web", "any") else "any"
        if tier == "flex" and lo is not None and hi is None:
            d = max(1, int(lo * FLEX_TOLERANCE))
            lo, hi = max(0, lo - d), lo + d
        out.append(Requirement(kind=kind, tier=tier, min=lo, max=hi, unit=unit,
                               label=_label(kind, tier, lo, hi, unit), quote=quote))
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
                if (q.is_file() and q.name not in EXCLUDED_FILES
                        and not any(part in EXCLUDED_SUBDIRS for part in q.relative_to(rp).parts)):
                    _add(q)
            return
        if rp.name in EXCLUDED_FILES:
            return                                  # 宿主元数据（_task.md）不计入字数/章节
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
                    per_file.append({"path": p.relative_to(workdir).as_posix(), "skipped": "解析失败"})
                    continue
                text = markdown_to_plain(raw)
            else:
                per_file.append({"path": p.relative_to(workdir).as_posix(), "skipped": "不可计数"})
                continue
        except Exception as e:  # noqa: BLE001
            per_file.append({"path": p.relative_to(workdir).as_posix(), "skipped": f"读取失败：{type(e).__name__}"})
            continue
        c, w = count_text(text)
        cjk += c
        words += w
        per_file.append({"path": p.relative_to(workdir).as_posix(), "cjk": c, "words": w})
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
