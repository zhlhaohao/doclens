"""ADR-0072 任务明示要求：解析四档 / 度量口径 / 封顶兜底 / 指令与返工留档。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doclens.web_v2 import employee_requirements as rq
from doclens.web_v2 import employee_runner as er


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------


def _one(task, kind="length"):
    rs = [r for r in rq.parse_requirements(task) if r.kind == kind]
    assert len(rs) == 1, rs
    return rs[0]


def test_parse_strict_lower_bound_and_bare_number():
    r = _one("写周报，不少于 3000 字")
    assert (r.tier, r.min, r.max, r.unit) == ("strict", 3000, None, "chars")
    # 裸数字 = 下限（ADR-0072 §3：用户没写「不超过」就是没有上限）
    r = _one("写一篇 3000 字的调研报告")
    assert (r.tier, r.min, r.max) == ("strict", 3000, None)
    assert r.label == "不少于 3000 字"


def test_parse_range_and_upper_bound():
    r = _one("3000–4000 字，至少 5 个章节")
    assert (r.min, r.max) == (3000, 4000)
    r = _one("不超过 2000 字")
    assert (r.min, r.max) == (None, 2000) and r.label == "不超过 2000 字"
    r = _one("控制在 1.5k 字以内")
    assert r.max == 1500


def test_parse_flex_with_tolerance():
    r = _one("写 3000 字左右的综述")
    assert r.tier == "flex" and (r.min, r.max) == (2700, 3300)


def test_parse_scale_suffix_and_english_words():
    r = _one("2 万字深度报告")
    assert r.min == 20000
    r = _one("写 500 words 的摘要")
    assert (r.unit, r.min) == ("words", 500)
    r = _one("大约 500 words")
    assert r.tier == "flex" and (r.min, r.max) == (450, 550)


def test_parse_sections():
    r = _one("至少 5 个章节", "sections")
    assert (r.tier, r.min, r.unit) == ("strict", 5, "headings") and r.label == "至少 5 个章节"
    r = _one("大概 4 个章节", "sections")
    assert r.min == 4          # 章节无弹性档：数字即要求
    assert rq.parse_requirements("修一下 calculator.py 的 bug") == []


def test_parse_sources_strict_vs_generic():
    rs = rq.parse_requirements("下载至少 5 篇论文，参考 8 个网页")
    assert [(r.unit, r.tier, r.min) for r in rs] == [("arxiv", "strict", 5), ("web", "strict", 8)]
    # 泛称（未指明论文/网页）= 合计、也是 strict（2026-12-05 真机修订：评审员放过了）
    rs = rq.parse_requirements("至少检索 5 篇资料，内容要充实")
    assert [(r.kind, r.tier) for r in rs] == [("sources", "strict"), ("length", "vague")]
    assert rs[0].unit == "any"


def test_parse_does_not_eat_word_count_word():
    """「字数」里的「字」不是单位。"""
    assert rq.parse_requirements("统计一下这份文档的字数") == []


def test_parse_chinese_numerals():
    """中文数字（任务里最常见的写法）→ 归一化后走既有规则。"""
    r = _one("报告不少于一万字")
    assert (r.min, r.max, r.tier) == (10000, None, "strict")
    r = _one("至少三千字")
    assert r.min == 3000
    r = _one("写两万字报告")
    assert r.min == 20000
    r = _one("五千字左右")
    assert r.tier == "flex" and (r.min, r.max) == (4500, 5500)
    r = _one("控制在三千字以内")
    assert r.max == 3000
    r = _one("三千至五千字")
    assert (r.min, r.max) == (3000, 5000)
    r = _one("调研报告 1 万字以上")
    assert r.min == 10000
    # 口语省略尾单位
    assert rq._cn_to_int("一万二") == 12000 and rq._cn_to_int("两万五") == 25000
    assert rq._cn_to_int("一百零五") == 105 and rq._cn_to_int("二十万") == 200000
    assert rq._cn_to_int("万") is None


def test_chinese_numeral_normalization_is_conservative():
    """只转紧跟单位词 / 区间连接词的中文数字；阿拉伯数字后的「万」是量级词。"""
    assert rq._normalize_cn_numerals("2 万字深度报告，1.5k 字") == "2 万字深度报告，1.5k 字"
    assert rq._normalize_cn_numerals("一句话说明，三思而后行，十万火急也要六个章节") == \
        "一句话说明，三思而后行，十万火急也要6个章节"
    rs = rq.parse_requirements("一句话说明，三思而后行，十万火急也要六个章节")
    assert [(r.kind, r.min) for r in rs] == [("sections", 6)]
    rs = rq.parse_requirements("2 万字深度报告，1.5k 字")
    assert [(r.min) for r in rs] == [20000, 1500]


def test_measures_payload_roundtrip():
    rs = rq.parse_requirements("不少于 3000 字，至少 5 个章节")
    m = rq.Measures(requirements=rs, unmet=["不少于 3000 字"],
                    length={"cjk": 1, "words": 0, "files": []})
    back = rq.Measures.from_payload(json.loads(json.dumps(m.to_payload())))
    assert back.unmet == m.unmet and back.length == m.length
    assert [(r.kind, r.min) for r in back.requirements] == [("length", 3000), ("sections", 5)]
    assert rq.Measures.from_payload(None).requirements == []
    assert not rq.Measures.from_payload(None).active
    assert m.active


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
    rs = rq.parse_requirements("不少于 120 字，至少 2 个章节")
    m = rq.measure(d, tmp_path / "kb", rs)
    # 报告.md：标题 T(1 词)、甲 + 100 字 = 101（标题文字计入）；附录 50 → 151 字 1 词
    assert m.length["cjk"] == 151 and m.length["words"] == 1
    names = {f["path"] for f in m.length["files"]}
    assert names == {"报告.md", "附录.md", "图.png"}
    skipped = [f for f in m.length["files"] if f.get("skipped")]
    assert skipped and skipped[0]["path"] == "图.png"
    assert m.unmet == ["至少 2 个章节"]                 # 字数达标；章节只有 1 个


def test_measure_declared_paths_take_priority(tmp_path: Path):
    d = _artifact(tmp_path, {"报告.md": "字" * 100, "笔记.md": "字" * 900})
    rs = rq.parse_requirements("不少于 500 字")
    # 申报只认「报告.md」→ 100 字不达标；未申报则取目录全部（1000 字达标）
    m = rq.measure(d, tmp_path / "kb", rs, declared=["产物/20260101-任务/报告.md"])
    assert m.length["cjk"] == 100 and m.unmet == ["不少于 500 字"]
    m2 = rq.measure(d, tmp_path / "kb", rs)
    assert m2.length["cjk"] == 1000 and m2.unmet == []


def test_measure_unmet_and_flex_no_cap(tmp_path: Path):
    d = _artifact(tmp_path, {"报告.md": "字" * 2800})
    strict = rq.parse_requirements("不少于 3000 字")[0]
    flex = rq.parse_requirements("3000 字左右")[0]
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
    gen = rq.parse_requirements("至少检索 3 篇资料")[0]
    m = rq.measure(d, tmp_path / "kb", [gen], tool_calls=calls)
    assert m.sources["total"] == 2 and m.unmet == ["检索至少 3 份互联网资料"]
    gen_ok = rq.parse_requirements("至少检索 2 篇资料")[0]
    m = rq.measure(d, tmp_path / "kb", [gen_ok], tool_calls=calls)
    assert m.unmet == []
    arc = rq.parse_requirements("下载 3 篇论文")[0]
    m = rq.measure(d, tmp_path / "kb", [arc], tool_calls=calls)
    assert m.sources["arxiv"] == 1 and m.unmet == ["下载至少 3 篇论文"]
    web = rq.parse_requirements("抓取 1 个网页")[0]
    m = rq.measure(d, tmp_path / "kb", [web], tool_calls=calls)
    assert m.unmet == []


def test_measure_silent_without_measurable_requirements(tmp_path: Path):
    m = rq.measure(tmp_path, tmp_path, rq.parse_requirements("内容要充实"))
    assert m.length is None and m.sections is None and m.sources is None and not m.unmet
    assert m.figures is None
    assert not m.active


# ---------------------------------------------------------------------------
# 图表（ADR-0072 扩展）：解析 + 度量
# ---------------------------------------------------------------------------


def test_parse_figures_strict_and_flex():
    r = _one("写调研报告，至少 5 张图", "figures")
    assert (r.tier, r.min, r.max, r.unit, r.label) == ("strict", 5, None, "images", "至少 5 张图")
    r = _one("报告不少于 3 个图表", "figures")
    assert (r.min, r.label) == (3, "至少 3 个图表")
    r = _one("带 2 张配图", "figures")
    assert r.min == 2
    r = _one("大概 4 张图", "figures")
    assert r.tier == "flex" and (r.min, r.max) == (3, 5)       # d = max(1, int(0.4)) = 1
    # 中文数字
    r = _one("至少五张图", "figures")
    assert r.min == 5
    # 与字数 / 章节并存，互不吞并
    rs = rq.parse_requirements("不少于一万字、6 个章节、至少 5 张图")
    assert sorted((x.kind, x.min) for x in rs) == [("figures", 5), ("length", 10000), ("sections", 6)]


def test_parse_figures_does_not_misfire():
    """「图层」「图书馆」「图片库」不是图数；「下载 5 张图片」是资料不是图表要求。"""
    assert rq.parse_requirements("分析这张图的图层结构") == []
    assert rq.parse_requirements("整理图片库") == []
    assert [x.kind for x in rq.parse_requirements("下载 5 张图片做素材")] == ["sources"]
    assert [x.kind for x in rq.parse_requirements("找 5 个图")] == ["figures"]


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
    rs = rq.parse_requirements("至少 5 张图")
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
    strict = rq.parse_requirements("至少 3 张图")[0]
    m = rq.measure(d, tmp_path / "kb", [strict])
    assert m.figures["total"] == 1 and m.unmet == ["至少 3 张图"]
    flex = rq.parse_requirements("3 张图左右")[0]
    m = rq.measure(d, tmp_path / "kb", [flex])
    assert m.unmet == []


def test_format_and_rework_figures():
    rs = rq.parse_requirements("至少 5 张图")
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
    base = dict(prompt="p", workdir=Path("/k"), artifact_dir=Path("/k/a"), work_skills=[])
    assert "出图规则" not in er.build_system_extra(task="写调研报告", **base)
    assert "出图规则" not in er.build_system_extra(task="不少于 3000 字", **base)
    s = er.build_system_extra(task="写调研报告，至少 5 张图", **base)
    assert "出图规则" in s and "至少 5 张图" in s and "matplotlib" in s
    assert "不要用文生图" in s and "Mermaid" in s
    # 先评后做不注入
    s2 = er.build_system_extra(task="至少 5 张图", mode=er.MODE_REVIEW_FIRST, review_scope="/k", **base)
    assert "出图规则" not in s2


# ---------------------------------------------------------------------------
# 指令、返工与封顶
# ---------------------------------------------------------------------------


def test_format_measures_tiers():
    rs = rq.parse_requirements("不少于 3000 字，至少 5 个章节，至少检索 5 篇资料，内容要充实")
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
    assert "论文 2 篇、网页 1 个，合计 3。要求：检索至少 5 份互联网资料。" in s
    assert "不得判为达标" not in s.split("- 已下载互联网资料")[1]      # 泛称不封顶
    assert "不要自己去下载资料" in s
    assert "请你自行判断：「内容要充实」" in s
    assert er.format_measures(None) == "" and er.format_measures({}) == ""


def test_review_order_carries_measures_only_when_present():
    base = dict(skill="rev-a", artifact_dir=Path("/k/a"), task="写报告", criteria="标准", threshold=90)
    assert "<host-measures>" not in er.build_review_order(**base)
    m = rq.Measures(requirements=rq.parse_requirements("不少于 3000 字"), unmet=["不少于 3000 字"],
                    length={"cjk": 1, "words": 0, "files": []}).to_payload()
    out = er.build_review_order(**base, measures=m)
    assert "<host-measures>" in out and "不得判为达标" in out
    # 预检 / 先评后做复审不附度量（先评后做完全不管）
    assert "<host-measures>" not in er.build_review_order(**base, measures=m, phase=er.PHASE_PRE_REVIEW)


def test_rework_order_lists_host_unmet_first_with_delta():
    m = rq.Measures(requirements=rq.parse_requirements("不少于 3000 字，下载 5 篇论文"),
                    unmet=["不少于 3000 字", "下载至少 5 篇论文"],
                    length={"cjk": 1820, "words": 0, "files": []},
                    sources={"arxiv": 2, "web": 0, "total": 2, "items": []}).to_payload()
    r = er.ReviewResult(score=89, passed=False, issues=["缺来源"], measures=m, raw_score=92)
    ro = er.build_rework_order(r, 90, Path("/k/a"))
    assert "评审员给出 92 分，但任务明示要求未达标，按 89 分计" in ro
    assert "【任务要求】不少于 3000 字：实测 1,820 字，还差 1,180 字，请补足。" in ro
    assert "【任务要求】下载至少 5 篇论文：实测 2 篇论文，还差 3 篇论文" in ro
    assert ro.index("【任务要求】") < ro.index("1. 缺来源")
    # 上限超额
    r2 = er.ReviewResult(score=89, passed=False, issues=[],
                         measures=rq.Measures(requirements=rq.parse_requirements("不超过 2000 字"),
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
    m = rq.Measures(requirements=rq.parse_requirements("不少于 3000 字"),
                    unmet=["不少于 3000 字"]).to_payload()
    r = runner._cap_if_unmet(er.ReviewResult(95, True), m)
    assert r.score == 89 and r.passed is False and r.raw_score == 95
    # 评审员自己已经判不达标 → 不动（无封顶必要）
    r = runner._cap_if_unmet(er.ReviewResult(70, False), m)
    assert r.score == 70 and r.raw_score is None
    # 无未达标 / 无度量 / 评审失败 → 不动
    assert runner._cap_if_unmet(er.ReviewResult(95, True), None).score == 95
    ok = rq.Measures(requirements=rq.parse_requirements("不少于 3000 字"), unmet=[]).to_payload()
    assert runner._cap_if_unmet(er.ReviewResult(95, True), ok).score == 95
    failed = er.ReviewResult(None, False, kind="failed")
    assert runner._cap_if_unmet(failed, m).score is None


def test_review_payload_roundtrip_measures():
    m = rq.Measures(requirements=rq.parse_requirements("不少于 3000 字"), unmet=["不少于 3000 字"]).to_payload()
    r = er.ReviewResult(89, False, measures=m, raw_score=95)
    p = r.to_payload(1, 90)
    assert p["measures"] == m and p["raw_score"] == 95 and p["score"] == 89
    # 旧事件无 measures/raw_score → 前端按缺省处理（payload 里显式 None）
    assert er.ReviewResult(90, True).to_payload(1, 90)["measures"] is None


# ---------------------------------------------------------------------------
# 序数引用误命中与上限词（2026-12-08 真机修复）
# ---------------------------------------------------------------------------


def test_ordinal_section_reference_not_a_requirement():
    """「日志第 4 节的 6 条假设」是位置引用，不是「至少 4 个节」。

    真机事故：task 里无任何章节数要求，宿主把「第 4 节」解析成数量要求，
    度量 headings 为空 → 判未达标 → 评审 94 分被封顶到 84，员工无法满足。
    """
    assert rq.parse_requirements("日志第 4 节的 6 条未验证假设不得作为结论来源") == []
    assert rq.parse_requirements("见第 3 章的内容") == []
    assert rq.parse_requirements("详见第 12 节") == []
    assert rq.parse_requirements("按 section 4 的要求") == []
    assert rq.parse_requirements("the 3rd section covers") == []


def test_real_section_requirement_still_parsed():
    """真数量要求不能被序数排除误伤。"""
    rs = rq.parse_requirements("报告至少 5 个章节")
    assert len(rs) == 1 and rs[0].kind == "sections" and rs[0].min == 5
    assert rq.parse_requirements("写 3 个小节")[0].kind == "sections"


def test_postfix_upper_bound_words():
    """「5000 字以内」「6 张以内」是上限，不补会被当下限。"""
    rs = rq.parse_requirements("5000 字以内")
    assert len(rs) == 1
    assert rs[0].kind == "length" and rs[0].min is None and rs[0].max == 5000

    rs = rq.parse_requirements("正文 3000 字以下")
    assert rs[0].max == 3000 and rs[0].min is None


def test_figure_upper_bound_without_figure_word():
    """「图数量控制在 6 张以内」——量词后无「图」字，原正则漏掉。"""
    rs = rq.parse_requirements("plotting_plan 的图数量控制在 6 张以内")
    assert len(rs) == 1
    assert rs[0].kind == "figures" and rs[0].max == 6 and rs[0].min is None


def test_figure_upper_bound_needs_figure_context():
    """无「图/表」上下文时不猜（「3 张以内」可能指别的东西）。"""
    assert rq.parse_requirements("3 张以内") == []


def test_figure_lower_bound_unchanged():
    """下限不受影响。"""
    rs = rq.parse_requirements("至少 3 张图")
    assert len(rs) == 1 and rs[0].kind == "figures" and rs[0].min == 3 and rs[0].max is None


def test_english_identifier_number_not_a_length_requirement():
    """「Section 1字不改」里的「1字」是编号，不是「不少于 1 字」。

    真机事故：文献综述员 task 里的英文标识符被解析成字数要求 → 判未达标。
    """
    assert rq.parse_requirements("Section 1字不改") == []
    assert rq.parse_requirements("见 Figure 2词说明") == []
    # 中文语境仍要识别
    rs = rq.parse_requirements("报告不少于 3000 字")
    assert len(rs) == 1 and rs[0].kind == "length" and rs[0].min == 3000


def test_range_not_a_sources_requirement():
    """「引用库规模以 20–30 篇为准」是范围描述，不是「检索至少 30 份」。

    真机事故：区间上界被当要求 → 宿主度量判未达标 → 封顶返工。
    """
    assert rq.parse_requirements("引用库规模以 20–30 篇为准") == []
    assert rq.parse_requirements("参考文献 10-15 篇之间") == []
    # 真实下限要求不受影响
    rs = rq.parse_requirements("检索至少 10 篇")
    assert len(rs) == 1 and rs[0].kind == "sources" and rs[0].min == 10


def test_section_symbol_and_decimal_number_not_a_requirement():
    """「§2.7」「2.7 节」是小节编号引用，不是数量要求。

    真机事故：`(\d+)` 从 `2.7` 里取到 `7`，解析成「至少 7 个节」→ 判未达标。
    """
    assert rq.parse_requirements("以 §1.1 / §2.7 为准 = 14 个 HTTP 端点") == []
    assert rq.parse_requirements("见 2.7 节") == []
    assert rq.parse_requirements("第 3.2 节的内容") == []
    # 整数数量要求不受影响
    rs = rq.parse_requirements("至少 5 个章节")
    assert len(rs) == 1 and rs[0].kind == "sections" and rs[0].min == 5


def test_product_description_not_a_section_requirement():
    """「写 Introduction 与 Related Work 两节」「已填两节」是产物描述。

    真机事故：中文数字归一化成 `2节`，被解析成「至少 2 个节」→ 判未达标。
    判据：数字前紧贴英文标识符/括号，或前文是「写/填/含/保证/覆盖」等动词，
    且无量词（个/章/部分）。
    """
    assert rq.parse_requirements("写 Introduction 与 Related Work 两节") == []
    assert rq.parse_requirements("template.tex（已填两节，其余部分与原模板一致）") == []
    # 有量词的真要求不受影响
    rs = rq.parse_requirements("至少 5 个章节")
    assert len(rs) == 1 and rs[0].min == 5
    # 无量词但非描述语境（中文前文）仍算要求
    rs = rq.parse_requirements("报告分 4 节")
    assert len(rs) == 1 and rs[0].min == 4


def test_descriptive_figure_count_not_a_requirement():
    """「plotting_plan 共 13 张图」是陈述既有计划，不是「至少 13 张」。

    真机事故：被判未达标 → 配图员工无法满足（它只能按计划画）。
    """
    assert rq.parse_requirements("plotting_plan 共 13 张图。按计划顺序出图") == []
    assert rq.parse_requirements("合计 6 张图") == []
    # 真要求不受影响
    rs = rq.parse_requirements("至少 3 张图")
    assert len(rs) == 1 and rs[0].kind == "figures" and rs[0].min == 3


def test_prefix_flex_words_on_length():
    """「约 3000 字」「估算约 5.0 万字符」是估算陈述，不是硬下限。

    真机事故：主会话 task 写「正文估算约 5.0 万字符」，被解析成「不少于 50000 字」
    → 论文执笔人三轮原始分 90→92→97 全被封顶到 84，3 轮耗尽 512,151 token。
    英文词数规则早有此前置检查，字数规则此前漏了。
    """
    rs = rq.parse_requirements("正文估算约 5.0 万字符，双栏")
    assert len(rs) == 1 and rs[0].tier == "flex"
    assert rs[0].min == 45000 and rs[0].max == 55000

    for text in ("约 3000 字", "大约 5000 字", "预计 8000 字"):
        rs = rq.parse_requirements(text)
        assert len(rs) == 1 and rs[0].tier == "flex", text

    # 后置弹性词不受影响
    assert rq.parse_requirements("3000 字左右")[0].tier == "flex"
    # 硬下限仍为 strict
    assert rq.parse_requirements("不少于 5000 字")[0].tier == "strict"
    assert rq.parse_requirements("5000 字")[0].tier == "strict"
