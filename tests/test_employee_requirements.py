"""ADR-0072 / ADR-0133 任务明示要求：结构校验 / 度量口径 / 封顶兜底 / 指令与返工留档。

要求的语义理解在编排者（ADR-0133）；这里只测宿主侧：validate_requirements 的结构校验、
确定性度量、评审指令与返工指令的渲染、封顶兜底。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doclens.web_v2 import employee_requirements as rq
from doclens.web_v2 import employee_runner as er


def test_measures_payload_roundtrip():
    rs = [R("length", lo=3000, quote="不少于 3000 字"), R("sections", lo=5, quote="至少 5 个章节")]
    m = rq.Measures(requirements=rs, unmet=["不少于 3000 字"],
                    length={"cjk": 1, "words": 0, "files": []})
    back = rq.Measures.from_payload(json.loads(json.dumps(m.to_payload())))
    assert back.unmet == m.unmet and back.length == m.length
    assert [(r.kind, r.min) for r in back.requirements] == [("length", 3000), ("sections", 5)]
    assert rq.Measures.from_payload(None).requirements == []
    assert not rq.Measures.from_payload(None).active
    assert m.active


# ---------------------------------------------------------------------------
# 结构化要求（ADR-0133：编排者提取并经用户确认后传入，宿主只校验不解析）
# ---------------------------------------------------------------------------


def R(kind: str, tier: str = "strict", lo=None, hi=None, quote: str = "q",
      unit: str | None = None) -> rq.Requirement:
    item = {"kind": kind, "tier": tier, "min": lo, "max": hi, "quote": quote}
    if unit:
        item["unit"] = unit
    return rq.validate_requirements([item])[0]


# ---------------------------------------------------------------------------
# validate_requirements：编排者传入的结构化要求
# ---------------------------------------------------------------------------


def test_validate_accepts_each_kind_and_normalizes_unit():
    rs = rq.validate_requirements([
        {"kind": "length", "tier": "strict", "max": 200, "quote": "别超过 200 字"},
        {"kind": "figures", "tier": "flex", "min": 3, "quote": "3 张图左右"},
        {"kind": "sources", "tier": "strict", "min": 5, "quote": "下载 5 篇论文"},
        {"kind": "sections", "tier": "strict", "min": 5, "unit": "bogus", "quote": "5 个章节"},
        {"kind": "length", "tier": "vague", "quote": "写详细点"},
    ])
    assert [(r.kind, r.tier, r.min, r.max, r.unit) for r in rs] == [
        ("length", "strict", None, 200, "chars"),
        ("figures", "flex", 2, 4, "images"),          # flex 只给下限 → ±10%
        ("sources", "strict", 5, None, "any"),         # 未指明来源 → any
        ("sections", "strict", 5, None, "headings"),
        ("length", "vague", None, None, "chars"),
    ]
    assert rs[0].label == "不超过 200 字" and rs[4].label == "模糊要求"
    assert rq.validate_requirements([]) == []


@pytest.mark.parametrize("bad", [
    None, {}, "x",
    [{"kind": "length", "tier": "strict", "quote": "x"}],              # 无边界
    [{"kind": "length", "tier": "strict", "min": 5}],                  # 无 quote
    [{"kind": "length", "tier": "strict", "min": 5, "quote": "  "}],   # quote 空白
    [{"kind": "xxx", "tier": "strict", "min": 5, "quote": "x"}],
    [{"kind": "length", "tier": "loose", "min": 5, "quote": "x"}],
    [{"kind": "length", "tier": "strict", "min": 500, "max": 200, "quote": "x"}],
    [{"kind": "length", "tier": "strict", "min": -1, "quote": "x"}],
    [{"kind": "length", "tier": "strict", "min": "5", "quote": "x"}],
    [{"kind": "length", "tier": "strict", "min": True, "quote": "x"}],
    ["not-an-object"],
])
def test_validate_rejects_invalid_wholesale(bad):
    # 任何一条不合法 → 整单拒绝（用户确认的是一份清单，宿主不得悄悄删改）
    with pytest.raises(rq.RequirementValueError):
        rq.validate_requirements(bad)


def test_host_does_not_parse_task_text():
    # 宿主不再解析任务文本（ADR-0133）：解析层已移除
    for name in ("parse_requirements", "_normalize_cn_numerals", "_cn_to_int"):
        assert not hasattr(rq, name), name


# ---------------------------------------------------------------------------
# 字数口径
# ---------------------------------------------------------------------------


def test_markdown_to_plain_strips_non_prose():
    md = """---
title: x
---
# 标题

## 结论

正文一二三。

```python
print("code here")
```

[链接文字](https://example.com/a) 与 ![图](https://e.com/i.png) 和 `inline_code`

| 列A | 列B |
|---|---|
| 数据甲 | data乙 |

<!-- 注释 -->
"""
    plain = rq.markdown_to_plain(md)
    assert "print" not in plain and "code here" not in plain
    assert "example.com" not in plain and "i.png" not in plain
    assert "inline_code" not in plain and "注释" not in plain and "title" not in plain
    assert "链接文字" in plain and "数据甲" in plain
    assert "---" not in plain and "|" not in plain
    cjk, words = rq.count_text(plain)
    # 汉字 21：标题2 结论2 正文一二三5 链接文字4 与1 和1 列A列B2 数据甲3 乙1
    # 英文词 3：A B data —— 「data乙」拆成 data(词)+乙(字)，分开计不折算
    assert cjk == 21 and words == 3


def test_count_text_separates_cjk_and_words():
    cjk, words = rq.count_text("你好 world，这是 test。")
    assert cjk == 4 and words == 2
    cjk, words = rq.count_text("!!! ... ———")
    assert cjk == 0 and words == 0


# ---------------------------------------------------------------------------
# 章节
# ---------------------------------------------------------------------------


def test_heading_tree_and_counts():
    md = """# 文档标题

## 甲

正文甲

### 甲一

- 要点

## 乙

```python
x = 1  # 这里的 # 不是标题
```

## 丙

"""
    tree = rq.heading_tree(md)
    assert tree == [[1, "文档标题", False], [2, "甲", True], [3, "甲一", True],
                    [2, "乙", True], [2, "丙", False]]
    c = rq.section_counts(tree)
    # 空标题「丙」不计；文档标题不计入 total_without_title
    assert c["levels"] == {"H2": 2, "H3": 1}
    assert c["top_content_level"] == 2 and c["top_content_count"] == 2
    assert c["total_without_title"] == 3


def test_sections_unmet_conservative():
    """两种口径都不够才封顶；口径有分歧交评审员。"""
    tree = [[1, "T", False], [2, "a", True], [2, "b", True], [3, "a1", True], [3, "a2", True]]
    c = rq.section_counts(tree)      # top_content=2, total=4
    assert rq.sections_unmet(c, 2) is False
    assert rq.sections_unmet(c, 4) is False
    assert rq.sections_unmet(c, 5) is True
    assert rq.sections_unmet(rq.section_counts([]), 1) is True


def test_heading_tree_all_h1_sections():
    """没有文档标题、全用 H1 分章：最高内容层就是 H1。"""
    tree = rq.heading_tree("# 一\n\n正文\n\n# 二\n\n正文\n\n# 三\n\n正文")
    c = rq.section_counts(tree)
    assert c["top_content_count"] == 3 and c["total_without_title"] == 3
    assert rq.sections_unmet(c, 3) is False


# ---------------------------------------------------------------------------
# 检索量
# ---------------------------------------------------------------------------


def test_count_sources_dedup_and_exclusions():
    calls = [
        {"name": "mcp__arxiv__download", "input": {"arxiv_id": "2601.12345v2"}},
        {"name": "mcp__arxiv__download", "input": {"arxiv_id": "2601.12345"}},       # 同 id 去版本
        {"name": "mcp__arxiv__download_many", "input": {"arxiv_ids": ["2601.12345", "2602.00001"]}},
        {"name": "mcp__arxiv__download_pdf", "input": {"arxiv_id": "2601.99999"}, "is_error": True},
        {"name": "mcp__anysearch__extract", "input": {"url": "https://a.com/x#sec"}},
        {"name": "webfetch", "input": {"url": "https://a.com/x/"}},                    # 去 # 与尾斜杠后同 URL
        {"name": "mcp__anysearch__search", "input": {"query": "x"}},                  # 搜索不算
        {"name": "read_document", "input": {"path": "a.md"}},                         # 本地不算
    ]
    s = rq.count_sources(calls)
    assert (s["arxiv"], s["web"], s["total"]) == (2, 1, 3)
    assert [i["ref"] for i in s["items"]] == ["2601.12345", "2602.00001", "https://a.com/x"]


# ---------------------------------------------------------------------------
# measure()：端到端口径
# ---------------------------------------------------------------------------


def _artifact(tmp_path: Path, files: dict[str, str]) -> Path:
    d = tmp_path / "kb" / "产物" / "20260101-任务"
    for rel, content in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content.encode("utf-8") if rel.endswith(".png") is False else b"\x89PNG")
    return d


def test_measure_length_sum_and_exclusions(tmp_path: Path):
    d = _artifact(tmp_path, {
        "报告.md": "# T\n\n## 甲\n\n" + "字" * 100 + "\n",
        "附录.md": "字" * 50,
        "tmp/scratch.md": "字" * 999,
        "论文/x.md": "字" * 999,
        "图.png": "\x89PNG",
    })
    rs = [R("length", lo=120, quote="不少于 120 字"), R("sections", lo=2, quote="至少 2 个章节")]
    m = rq.measure(d, tmp_path / "kb", rs)
    # 报告.md：标题 T(1 词)、甲 + 100 字 = 101（标题文字计入）；附录 50 → 151 字 1 词
    assert m.length["cjk"] == 151 and m.length["words"] == 1
    names = {f["path"] for f in m.length["files"]}
    # files[].path 是 workdir 相对路径（含目录）——只记文件名查不出「读了同名文件」这类问题
    assert names == {"产物/20260101-任务/报告.md", "产物/20260101-任务/附录.md", "产物/20260101-任务/图.png"}
    skipped = [f for f in m.length["files"] if f.get("skipped")]
    assert skipped and skipped[0]["path"] == "产物/20260101-任务/图.png"
    assert m.unmet == ["至少 2 个章节"]                 # 字数达标；章节只有 1 个


def test_measure_declared_paths_take_priority(tmp_path: Path):
    d = _artifact(tmp_path, {"报告.md": "字" * 100, "笔记.md": "字" * 900})
    rs = [R("length", lo=500, quote="不少于 500 字")]
    # 申报只认「报告.md」→ 100 字不达标；未申报则取目录全部（1000 字达标）
    m = rq.measure(d, tmp_path / "kb", rs, declared=["产物/20260101-任务/报告.md"])
    assert m.length["cjk"] == 100 and m.unmet == ["不少于 500 字"]
    m2 = rq.measure(d, tmp_path / "kb", rs)
    assert m2.length["cjk"] == 1000 and m2.unmet == []


def test_measure_unmet_and_flex_no_cap(tmp_path: Path):
    d = _artifact(tmp_path, {"报告.md": "字" * 2800})
    strict = R("length", lo=3000, quote="不少于 3000 字")
    flex = R("length", "flex", lo=3000, quote="3000 字左右")
    m = rq.measure(d, tmp_path / "kb", [strict])
    assert m.unmet == ["不少于 3000 字"]
    m = rq.measure(d, tmp_path / "kb", [flex])
    assert m.unmet == [] and m.length["cjk"] == 2800     # 2800 在 2700–3300 内
    d2 = _artifact(tmp_path, {"报告.md": "字" * 100})
    m = rq.measure(d2, tmp_path / "kb", [flex])
    assert m.unmet == []                                   # 弹性永不封顶


def test_measure_sources_generic_and_strict(tmp_path: Path):
    d = _artifact(tmp_path, {"报告.md": "字" * 10})
    calls = [{"name": "mcp__arxiv__download", "input": {"arxiv_id": "1.1"}},
             {"name": "webfetch", "input": {"url": "https://x"}}]
    # 泛称：合计判定，也是 strict（2026-12-05 修订）
    gen = R("sources", lo=3, unit="any", quote="至少检索 3 篇资料")
    m = rq.measure(d, tmp_path / "kb", [gen], tool_calls=calls)
    assert m.sources["total"] == 2 and m.unmet == ["不少于 3 份互联网资料"]
    gen_ok = R("sources", lo=2, unit="any", quote="至少检索 2 篇资料")
    m = rq.measure(d, tmp_path / "kb", [gen_ok], tool_calls=calls)
    assert m.unmet == []
    arc = R("sources", lo=3, unit="arxiv", quote="下载 3 篇论文")
    m = rq.measure(d, tmp_path / "kb", [arc], tool_calls=calls)
    assert m.sources["arxiv"] == 1 and m.unmet == ["不少于 3 篇论文"]
    web = R("sources", lo=1, unit="web", quote="抓取 1 个网页")
    m = rq.measure(d, tmp_path / "kb", [web], tool_calls=calls)
    assert m.unmet == []


def test_measure_silent_without_measurable_requirements(tmp_path: Path):
    m = rq.measure(tmp_path, tmp_path, [R("length", "vague", quote="内容要充实")])
    assert m.length is None and m.sections is None and m.sources is None and not m.unmet
    assert m.figures is None
    assert not m.active


# ---------------------------------------------------------------------------
# 图表（ADR-0072 扩展）：度量
# ---------------------------------------------------------------------------


def test_measure_figures_files_and_embedded(tmp_path: Path):
    d = _artifact(tmp_path, {
        "报告.md": "# T\n\n![图 1](figures/a.png)\n![图 2](figures/b.png)\n![外部](素材/old.png)\n![悬空](figures/none.png)\n",
        "figures/a.png": "PNG", "figures/b.png": "PNG", "figures/c.png": "PNG",   # c 未引用
        "figures/d.jpg": "JPG",                                                   # jpg 也算
        "tmp/scratch.png": "PNG",                                                 # tmp 不计
        "论文/fig.png": "PNG",                                                    # 论文工作副本不计
    })
    (tmp_path / "kb" / "素材").mkdir(parents=True)
    (tmp_path / "kb" / "素材" / "old.png").write_bytes(b"PNG")
    rs = [R("figures", lo=5, quote="至少 5 张图")]
    m = rq.measure(d, tmp_path / "kb", rs)
    # 产物目录图片：a b c d = 4；正文另引用既有图 old.png = 1；悬空 none.png 不算
    assert (m.figures["files"], m.figures["embedded"], m.figures["total"]) == (4, 1, 5)
    paths = {i["path"] for i in m.figures["items"]}
    assert paths == {"产物/20260101-任务/figures/a.png", "产物/20260101-任务/figures/b.png",
                     "产物/20260101-任务/figures/c.png", "产物/20260101-任务/figures/d.jpg", "素材/old.png"}
    assert m.unmet == []
    emb = {i["path"]: i["embedded"] for i in m.figures["items"]}
    assert emb["产物/20260101-任务/figures/a.png"] is True
    assert emb["产物/20260101-任务/figures/c.png"] is False
    # 同一文件既落盘又被引用只算一次
    assert m.figures["total"] == len(m.figures["items"])


def test_measure_figures_unmet_and_flex(tmp_path: Path):
    d = _artifact(tmp_path, {"报告.md": "![a](figures/a.png)", "figures/a.png": "PNG"})
    strict = R("figures", lo=3, quote="至少 3 张图")
    m = rq.measure(d, tmp_path / "kb", [strict])
    assert m.figures["total"] == 1 and m.unmet == ["至少 3 张图"]
    flex = R("figures", "flex", lo=3, quote="3 张图左右")
    m = rq.measure(d, tmp_path / "kb", [flex])
    assert m.unmet == []


def test_format_and_rework_figures():
    rs = [R("figures", lo=5, quote="至少 5 张图")]
    m = rq.Measures(requirements=rs, figures={"files": 2, "embedded": 0, "total": 2,
                                              "items": [{"path": "p/figures/a.png", "embedded": True}]},
                    unmet=["至少 5 张图"])
    s = er.format_measures(m.to_payload())
    assert ("- 图表：合计 2 张——产物目录内图片文件 2 张（其中 1 张已被正文 `![]()` 引用）。"
            "清单：a.png。要求：至少 5 张图。") in s
    assert "你无需数图" in s and "**未达标，不得判为达标。**" in s
    # 产物目录外的引用单独说明；没有则不提（避免评审员误读「引用 0 张」）
    m2 = rq.Measures(requirements=rs, figures={"files": 2, "embedded": 1, "total": 3,
                                               "items": [{"path": "p/a.png", "embedded": True},
                                                         {"path": "p/b.png", "embedded": False},
                                                         {"path": "素材/x.png", "embedded": True}]},
                     unmet=[])
    s2 = er.format_measures(m2.to_payload())
    assert "其中 2 张已被正文" in s2 and "正文另引用产物目录外的既有图片 1 张" in s2 and "清单：a.png；b.png；x.png" in s2
    lines = er.rework_lines_from_measures(m.to_payload())
    assert len(lines) == 1 and "实测 2 张图，还差 3 张图" in lines[0] and "matplotlib" in lines[0]


def test_build_system_extra_injects_figure_rules_only_when_asked():
    # 出图规则与度量同源（ADR-0133）：只看 requirements 里的 figures 项。
    base = dict(prompt="p", workdir=Path("/k"), artifact_dir=Path("/k/a"), work_skills=[])
    assert "出图规则" not in er.build_system_extra(**base)
    assert "出图规则" not in er.build_system_extra(requirements=[R("length", lo=3000)], **base)
    rs = [R("figures", lo=5, quote="至少 5 张图")]
    s = er.build_system_extra(requirements=rs, **base)
    assert "出图规则" in s and "至少 5 张图" in s and "matplotlib" in s
    assert "不要用文生图" in s and "Mermaid" in s
    # 先评后做不注入
    s2 = er.build_system_extra(requirements=rs, mode=er.MODE_REVIEW_FIRST, review_scope="/k", **base)
    assert "出图规则" not in s2


# ---------------------------------------------------------------------------
# 指令、返工与封顶
# ---------------------------------------------------------------------------


def test_format_measures_tiers():
    rs = [R("length", lo=3000, quote="不少于 3000 字"), R("sections", lo=5, quote="至少 5 个章节"), R("sources", lo=5, unit="any", quote="至少检索 5 篇资料"), R("length", "vague", quote="内容要充实")]
    m = rq.Measures(requirements=rs, length={"cjk": 1820, "words": 0,
                                             "files": [{"path": "报告.md", "cjk": 1820, "words": 0}]},
                    sections={"levels": {"H2": 3}, "top_content_count": 3, "total_without_title": 4,
                              "headings": [[1, "T", False], [2, "a", True]]},
                    sources={"arxiv": 2, "web": 1, "total": 3, "items": []},
                    unmet=["不少于 3000 字", "至少 5 个章节"])
    s = er.format_measures(m.to_payload())
    assert s.startswith("<host-measures>") and s.endswith("</host-measures>")
    assert "- 字数：1,820 字（报告.md 1820/0）。要求：不少于 3000 字。**未达标，不得判为达标。**" in s
    assert "- 章节：H2 3。标题清单：# T；## a。要求：至少 5 个章节。" in s
    assert "论文 2 篇、网页 1 个，合计 3。要求：不少于 5 份互联网资料。" in s
    assert "不得判为达标" not in s.split("- 已下载互联网资料")[1]      # 泛称不封顶
    assert "不要自己去下载资料" in s
    assert "请你自行判断：「内容要充实」" in s
    assert er.format_measures(None) == "" and er.format_measures({}) == ""


def test_review_order_carries_measures_only_when_present():
    base = dict(skill="rev-a", artifact_dir=Path("/k/a"), task="写报告", criteria="标准", threshold=90)
    assert "<host-measures>" not in er.build_review_order(**base)
    m = rq.Measures(requirements=[R("length", lo=3000, quote="不少于 3000 字")], unmet=["不少于 3000 字"],
                    length={"cjk": 1, "words": 0, "files": []}).to_payload()
    out = er.build_review_order(**base, measures=m)
    assert "<host-measures>" in out and "不得判为达标" in out
    # 预检 / 先评后做复审不附度量（先评后做完全不管）
    assert "<host-measures>" not in er.build_review_order(**base, measures=m, phase=er.PHASE_PRE_REVIEW)


def test_rework_order_lists_host_unmet_first_with_delta():
    m = rq.Measures(requirements=[R("length", lo=3000, quote="不少于 3000 字"), R("sources", lo=5, unit="arxiv", quote="下载 5 篇论文")],
                    unmet=["不少于 3000 字", "不少于 5 篇论文"],
                    length={"cjk": 1820, "words": 0, "files": []},
                    sources={"arxiv": 2, "web": 0, "total": 2, "items": []}).to_payload()
    r = er.ReviewResult(score=89, passed=False, issues=["缺来源"], measures=m, raw_score=92)
    ro = er.build_rework_order(r, 90, Path("/k/a"))
    assert "评审员给出 92 分，但任务明示要求未达标，按 89 分计" in ro
    assert "【任务要求】不少于 3000 字：实测 1,820 字，还差 1,180 字，请补足。" in ro
    assert "【任务要求】不少于 5 篇论文：实测 2 篇论文，还差 3 篇论文" in ro
    assert ro.index("【任务要求】") < ro.index("1. 缺来源")
    # 上限超额
    r2 = er.ReviewResult(score=89, passed=False, issues=[],
                         measures=rq.Measures(requirements=[R("length", hi=2000, quote="不超过 2000 字")],
                                              unmet=["不超过 2000 字"],
                                              length={"cjk": 2500, "words": 0, "files": []}).to_payload())
    assert "超出 500 字，请删减" in er.build_rework_order(r2, 90, Path("/k/a"))
    # 无未达标 → 不出现宿主行，也不出现封顶说明
    r3 = er.ReviewResult(score=70, passed=False, issues=["x"])
    ro3 = er.build_rework_order(r3, 90, Path("/k/a"))
    assert "【任务要求】" not in ro3 and "本次 70 分" in ro3


def test_cap_if_unmet_keeps_raw_score():
    runner = er._TurnRunner.__new__(er._TurnRunner)
    runner.threshold = 90
    m = rq.Measures(requirements=[R("length", lo=3000, quote="不少于 3000 字")],
                    unmet=["不少于 3000 字"]).to_payload()
    r = runner._cap_if_unmet(er.ReviewResult(95, True), m)
    assert r.score == 89 and r.passed is False and r.raw_score == 95
    # 评审员自己已经判不达标 → 不动（无封顶必要）
    r = runner._cap_if_unmet(er.ReviewResult(70, False), m)
    assert r.score == 70 and r.raw_score is None
    # 无未达标 / 无度量 / 评审失败 → 不动
    assert runner._cap_if_unmet(er.ReviewResult(95, True), None).score == 95
    ok = rq.Measures(requirements=[R("length", lo=3000, quote="不少于 3000 字")], unmet=[]).to_payload()
    assert runner._cap_if_unmet(er.ReviewResult(95, True), ok).score == 95
    failed = er.ReviewResult(None, False, kind="failed")
    assert runner._cap_if_unmet(failed, m).score is None


def test_review_payload_roundtrip_measures():
    m = rq.Measures(requirements=[R("length", lo=3000, quote="不少于 3000 字")], unmet=["不少于 3000 字"]).to_payload()
    r = er.ReviewResult(89, False, measures=m, raw_score=95)
    p = r.to_payload(1, 90)
    assert p["measures"] == m and p["raw_score"] == 95 and p["score"] == 89
    # 旧事件无 measures/raw_score → 前端按缺省处理（payload 里显式 None）
    assert er.ReviewResult(90, True).to_payload(1, 90)["measures"] is None


def test_task_note_excluded_from_counting(tmp_path):
    """产物目录里的 _task.md（任务原文）不参与字数/章节计数。

    目录名改成任务哈希后，任务原文落 _task.md；它是宿主元数据不是交付物，
    计入字数会让「不少于 N 字」凭空多出几百字。
    """
    art = tmp_path / "员工产物" / "x" / "20261211-abc123"
    art.mkdir(parents=True)
    (art / "tmp").mkdir()
    (art / "_task.md").write_text("# 派活任务原文\n\n" + "任务" * 300, encoding="utf-8")
    (art / "报告.md").write_text("字" * 500, encoding="utf-8")
    files = rq.collect_files(art, tmp_path, None)
    assert [f.name for f in files] == ["报告.md"]
    m = rq.measure(art, tmp_path, [R("length", lo=300, quote="不少于 300 字")],
                   declared=None, tool_calls=[])
    assert m.length["cjk"] == 500
