"""LLM 语义解析层的单元测试（LLM 用 stub，不联网）。"""
from __future__ import annotations

import json

import pytest

from doclens.web_v2 import employee_requirements as rq
from doclens.web_v2 import employee_requirements_llm as llm


# ---------------------------------------------------------------------------
# 可疑语境判据（快路径 vs 兜底的分流）
# ---------------------------------------------------------------------------


def test_clean_task_skips_llm():
    """明确要求走快路径，零 LLM 成本。"""
    assert llm.needs_llm_review("报告不少于 5000 字", rq.parse_requirements("报告不少于 5000 字")) is False
    assert llm.needs_llm_review("至少 5 个章节", rq.parse_requirements("至少 5 个章节")) is False


def test_suspicious_contexts_trigger_llm():
    """历史 10 处 bug 的语境全部触发复核。"""
    cases = [
        "日志第 4 节的 6 条假设",
        "以 §2.7 为准",
        "见 2.7 节",
        "plotting_plan 共 13 张图",
        "正文估算约 5.0 万字符",
        "Section 1字不改",
        "引用库规模以 20–30 篇为准",
        "按 section 4 的要求",
        "已有 6 张图",
        "3000 字左右",
    ]
    for t in cases:
        assert llm.needs_llm_review(t, rq.parse_requirements(t)) is True, t


def test_zero_hit_with_number_unit_triggers_llm():
    """正则零命中但文本有「数字+单位」——可能漏提，交 LLM。"""
    assert llm.needs_llm_review("报告要有 5000 字篇幅", []) is True
    # 无数字则不触发
    assert llm.needs_llm_review("修一下 calculator.py 的 bug", []) is False


# ---------------------------------------------------------------------------
# LLM 输出校验
# ---------------------------------------------------------------------------


def _stub(payload):
    return lambda system, user: json.dumps(payload, ensure_ascii=False)


def test_validate_parses_valid_json():
    out = llm._validate(_stub({"requirements": [
        {"kind": "length", "tier": "strict", "min": 5000, "max": None,
         "unit": "chars", "quote": "不少于 5000 字"},
    ]})("s", "u"))
    assert out is not None and len(out) == 1
    r = out[0]
    assert r.kind == "length" and r.tier == "strict" and r.min == 5000 and r.max is None
    assert r.label == "不少于 5000 字"


def test_validate_rejects_bad_structure():
    assert llm._validate("not json") is None
    assert llm._validate({"requirements": "x"}) is None
    assert llm._validate([1, 2]) is None


def test_validate_drops_invalid_items():
    """非法 kind/tier、缺 quote、无边界的要求一律丢弃。"""
    out = llm._validate(_stub({"requirements": [
        {"kind": "unknown", "tier": "strict", "min": 1, "quote": "x"},
        {"kind": "length", "tier": "bogus", "min": 1, "quote": "x"},
        {"kind": "length", "tier": "strict", "min": 1, "quote": ""},        # 缺 quote
        {"kind": "length", "tier": "strict", "min": None, "max": None, "quote": "x"},  # 无边界
        {"kind": "length", "tier": "strict", "min": 5000, "quote": "不少于 5000 字"},  # 唯一合法
    ]})("s", "u"))
    assert out is not None and len(out) == 1
    assert out[0].min == 5000


def test_validate_expands_flex_tolerance():
    """flex 档只有 min 时自动展开 ±10% 容差。"""
    out = llm._validate(_stub({"requirements": [
        {"kind": "length", "tier": "flex", "min": 3000, "max": None,
         "unit": "chars", "quote": "约 3000 字"},
    ]})("s", "u"))
    assert out is not None
    assert out[0].min == 2700 and out[0].max == 3300
    assert "约" in out[0].label


def test_validate_keeps_vague_without_bounds():
    out = llm._validate(_stub({"requirements": [
        {"kind": "length", "tier": "vague", "quote": "内容要充实"},
    ]})("s", "u"))
    assert out is not None and len(out) == 1
    assert out[0].tier == "vague"


def test_validate_normalizes_units():
    out = llm._validate(_stub({"requirements": [
        {"kind": "length", "tier": "strict", "min": 500, "quote": "500 词", "unit": "bogus"},
        {"kind": "sections", "tier": "strict", "min": 5, "quote": "5 个章节"},
        {"kind": "figures", "tier": "strict", "min": 3, "quote": "3 张图"},
        {"kind": "sources", "tier": "strict", "min": 10, "quote": "10 篇"},
    ]})("s", "u"))
    assert out is not None
    assert [r.unit for r in out] == ["chars", "headings", "images", "any"]


# ---------------------------------------------------------------------------
# 端到端：快路径 / 兜底 / 降级
# ---------------------------------------------------------------------------


def test_fast_path_returns_none_without_llm():
    """明确要求不调 LLM（call_llm 为 None 也返回 None）。"""
    assert llm.parse_requirements_llm("报告不少于 5000 字") is None
    assert llm.parse_requirements_llm("报告不少于 5000 字", call_llm=_stub({})) is None


def test_llm_corrects_false_positive():
    """正则误判的描述性文本，LLM 复核后清空。"""
    task = "plotting_plan 共 13 张图。按计划顺序出图"
    out = llm.parse_requirements_llm(task, call_llm=_stub({"requirements": []}))
    assert out == []


def test_llm_recovers_missed_requirement():
    """正则判错的要求（「8000 字上下」被当上限），LLM 修正为 flex。"""
    task = "这份报告篇幅控制在 8000 字上下"
    assert rq.parse_requirements(task)          # 正则判成「不超过 8000 字」
    out = llm.parse_requirements_llm(task, call_llm=_stub({"requirements": [
        {"kind": "length", "tier": "flex", "min": 8000, "quote": "8000 字上下"},
    ]}))
    assert out is not None and len(out) == 1
    assert out[0].tier == "flex"
    assert out[0].min == 7200 and out[0].max == 8800


def test_llm_treats_estimate_as_flex():
    """「估算约 5.0 万字符」→ flex，不是「不少于 50000 字」。"""
    task = "正文估算约 5.0 万字符，双栏"
    out = llm.parse_requirements_llm(task, call_llm=_stub({"requirements": [
        {"kind": "length", "tier": "flex", "min": 50000, "quote": "估算约 5.0 万字符"},
    ]}))
    assert out is not None and out[0].tier == "flex"
    assert out[0].min == 45000 and out[0].max == 55000


def test_llm_failure_falls_back_to_none():
    """LLM 抛异常 → 返回 None（调用方回退正则），绝不阻断派活。"""
    def boom(system, user):
        raise RuntimeError("provider 挂了")
    assert llm.parse_requirements_llm("日志第 4 节的 6 条假设", call_llm=boom) is None


def test_llm_invalid_output_falls_back():
    """LLM 返回非法结构 → None。"""
    assert llm.parse_requirements_llm("日志第 4 节的 6 条假设",
                                     call_llm=lambda s, u: "garbage") is None


def test_force_skips_suspicious_check():
    """force=True 时明确要求也走 LLM（测试用）。"""
    called = {"n": 0}
    def spy(system, user):
        called["n"] += 1
        return json.dumps({"requirements": []})
    llm.parse_requirements_llm("报告不少于 5000 字", call_llm=spy, force=True)
    assert called["n"] == 1


def test_empty_task_returns_none():
    assert llm.parse_requirements_llm("") is None
    assert llm.parse_requirements_llm("   ", call_llm=_stub({})) is None


def test_chinese_numeral_triggers_llm():
    """口语化中文数字必须触发 LLM 复核（正则归一化覆盖不到）。

    真机实测（DeepSeek-Flash，25 条自然语言）：
    - `字数别少于五千` → 正则（无），LLM 补出 strict 5000 字
    - `图至少得有三张` → 正则（无），LLM 补出 strict 3 图
    `_normalize_cn_numerals` 只转**紧跟单位词**的中文数字，`少于五千` / `有三张`
    这类口语表述转不了；判据此前只看阿拉伯数字，故漏触发。
    """
    for t in ("字数别少于五千", "图至少得有三张", "至少五篇论文", "来三张图"):
        assert llm.needs_llm_review(t, rq.parse_requirements(t)) is True, t

    # 归一化能覆盖的（数字紧跟单位词）正则已能提取，但仍触发 LLM 复核——
    # 中文数字语境多变（`五千字` 可能是「约五千字」的前半段），复核成本可接受
    assert rq.parse_requirements("五千字")          # 正则能提
    assert llm.needs_llm_review("五千字", rq.parse_requirements("五千字")) is True

    # 纯阿拉伯数字的明确要求不触发（快路径零成本）
    assert llm.needs_llm_review("报告不少于 5000 字",
                                 rq.parse_requirements("报告不少于 5000 字")) is False
