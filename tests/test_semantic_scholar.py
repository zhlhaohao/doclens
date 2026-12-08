"""Semantic Scholar 核实客户端与 MCP server 的单元测试（不联网）。

真实 API 未认证配额极紧（本机实测常撞 429），故核实逻辑用 monkeypatch
注入候选数据测试；网络层只测错误转译与重试参数。
"""
from __future__ import annotations

import json
import urllib.error
from types import SimpleNamespace

import pytest

from doclens.semantic_scholar import client as s2


# ---------------------------------------------------------------------------
# 标题匹配与 cutoff 边界
# ---------------------------------------------------------------------------


def test_title_ratio_exact_and_partial():
    assert s2.title_ratio("Attention Is All You Need", "Attention Is All You Need") == 100.0
    # 标点/大小写归一化后仍应满分
    assert s2.title_ratio("Attention is all you need!", "Attention Is All You Need") == 100.0
    # 完全不同 → 低分
    assert s2.title_ratio("Attention Is All You Need", "A Survey of Underwater Robots") < 40
    assert s2.title_ratio("", "x") == 0.0


def test_cutoff_boundary_month_defaults_to_first_day():
    assert s2._cutoff_boundary("2026-06") == "2026-06-01"
    assert s2._cutoff_boundary("2026-06-30") == "2026-06-30"
    assert s2._cutoff_boundary("2026") == "2026-01-01"
    assert s2._cutoff_boundary(None) is None
    assert s2._cutoff_boundary("乱写") is None


# ---------------------------------------------------------------------------
# verify 的四条规则
# ---------------------------------------------------------------------------


def _cand(**over) -> dict:
    base = {
        "paperId": "abc123",
        "title": "Attention Is All You Need",
        "year": 2017,
        "publicationDate": "2017-06-12",
        "venue": "NeurIPS",
        "citationCount": 100000,
        "authors": [{"name": "A. Vaswani"}],
        "externalIds": {"ArXiv": "1706.03762"},
        "abstract": "The dominant sequence transduction models...",
    }
    base.update(over)
    return base


def test_verify_ok(monkeypatch):
    monkeypatch.setattr(s2, "search", lambda q, **kw: [_cand()])
    r = s2.verify("Attention Is All You Need", cutoff="2026-06-30")
    assert r["verdict"] == s2.VERDICT_OK
    assert r["paper"]["paperId"] == "abc123"
    assert r["paper"]["authors"] == ["A. Vaswani"]
    assert r["ratio"] == 100.0


def test_verify_rejects_low_ratio(monkeypatch):
    """S2 返回相似但不匹配的论文 → rejected（真机案例：查 AI Scientist 综述
    返回 2019 年水下机器人论文，ratio 51.2）。"""
    monkeypatch.setattr(s2, "search", lambda q, **kw: [
        _cand(title="A Survey of Challenges and Potentials for AI Technologies",
              year=2019, venue="AI Technology for Underwater Robots", citationCount=3,
              abstract=None),
    ])
    r = s2.verify("A Survey of AI Scientists", cutoff="2026-06-30")
    assert r["verdict"] == s2.VERDICT_REJECTED
    assert r["ratio"] < s2.MATCH_THRESHOLD


def test_verify_rejects_missing_abstract(monkeypatch):
    monkeypatch.setattr(s2, "search", lambda q, **kw: [_cand(abstract=None)])
    r = s2.verify("Attention Is All You Need")
    assert r["verdict"] == s2.VERDICT_REJECTED
    assert "摘要" in r["reason"]


def test_verify_rejects_missing_paper_id(monkeypatch):
    monkeypatch.setattr(s2, "search", lambda q, **kw: [_cand(paperId=None)])
    r = s2.verify("Attention Is All You Need")
    assert r["verdict"] == s2.VERDICT_REJECTED
    assert "paperId" in r["reason"]


def test_verify_late_after_cutoff(monkeypatch):
    monkeypatch.setattr(s2, "search", lambda q, **kw: [
        _cand(publicationDate="2026-10-23", year=2026),
    ])
    r = s2.verify("Attention Is All You Need", cutoff="2026-06-30")
    assert r["verdict"] == s2.VERDICT_LATE
    assert "2026-10-23" in r["reason"]


def test_verify_late_month_cutoff_uses_first_day(monkeypatch):
    """cutoff 精确到月 → 以该月第一天为界：2026-06-15 发表的论文晚于 06-01。"""
    monkeypatch.setattr(s2, "search", lambda q, **kw: [
        _cand(publicationDate="2026-06-15", year=2026),
    ])
    r = s2.verify("Attention Is All You Need", cutoff="2026-06")
    assert r["verdict"] == s2.VERDICT_LATE


def test_verify_no_result(monkeypatch):
    monkeypatch.setattr(s2, "search", lambda q, **kw: [])
    r = s2.verify("完全虚构的论文标题")
    assert r["verdict"] == s2.VERDICT_NO_RESULT
    assert r["paper"] is None


def test_verify_year_bonus_picks_better_candidate(monkeypatch):
    """两个候选相似度接近时，年份精确对齐的胜出。"""
    monkeypatch.setattr(s2, "search", lambda q, **kw: [
        _cand(title="Attention Is All You Need", year=2020, paperId="wrong"),
        _cand(title="Attention Is All You Need", year=2017, paperId="right"),
    ])
    r = s2.verify("Attention Is All You Need", year=2017)
    assert r["paper"]["paperId"] == "right"


def test_verify_empty_title_raises():
    with pytest.raises(s2.S2Error):
        s2.verify("   ")


# ---------------------------------------------------------------------------
# 限流重试
# ---------------------------------------------------------------------------


def _http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("http://x", code, "Too Many Requests", headers, None)


def test_http_get_retries_on_429_then_succeeds(monkeypatch):
    calls = {"n": 0}

    class _Resp:
        def read(self):
            return b'{"data": []}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise _http_error(429, retry_after="0.01")
        return _Resp()

    monkeypatch.setattr(s2.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(s2.time, "sleep", lambda s: None)
    raw = s2._http_get("http://x", timeout=1)
    assert raw == b'{"data": []}'
    assert calls["n"] == 3


def test_http_get_gives_up_after_max_retries(monkeypatch):
    monkeypatch.setattr(s2.urllib.request, "urlopen",
                        lambda req, timeout=None: (_ for _ in ()).throw(_http_error(429)))
    monkeypatch.setattr(s2.time, "sleep", lambda s: None)
    with pytest.raises(s2.S2Error, match="429"):
        s2._http_get("http://x", timeout=1)


def test_http_get_non_429_raises_immediately(monkeypatch):
    monkeypatch.setattr(s2.urllib.request, "urlopen",
                        lambda req, timeout=None: (_ for _ in ()).throw(_http_error(500)))
    with pytest.raises(s2.S2Error, match="HTTP 500"):
        s2._http_get("http://x", timeout=1)


# ---------------------------------------------------------------------------
# 格式化
# ---------------------------------------------------------------------------


def test_format_verify_result_ok(monkeypatch):
    monkeypatch.setattr(s2, "search", lambda q, **kw: [_cand()])
    txt = s2.format_verify_result(s2.verify("Attention Is All You Need"), with_abstract=False)
    assert "通过核实" in txt and "abc123" in txt and "摘要" not in txt


def test_format_verify_result_with_abstract(monkeypatch):
    monkeypatch.setattr(s2, "search", lambda q, **kw: [_cand()])
    txt = s2.format_verify_result(s2.verify("Attention Is All You Need"), with_abstract=True)
    assert "摘要：" in txt


# ---------------------------------------------------------------------------
# MCP server 工具面
# ---------------------------------------------------------------------------


def test_server_exposes_three_tools():
    import asyncio

    from doclens.semantic_scholar.server import create_semantic_scholar_server

    mcp = create_semantic_scholar_server()
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert names == {"verify", "verify_many", "search"}


def test_server_verify_many_dedups_and_summarizes(monkeypatch):
    """批量核实：按标题去重（大小写不敏感）+ 汇总各判定数 + 默认不带摘要。"""
    import asyncio

    from doclens.semantic_scholar import server as srv

    monkeypatch.setattr(srv, "verify", lambda t, **kw: {
        "verdict": s2.VERDICT_OK, "query": t, "ratio": 100.0,
        "paper": {"paperId": "p", "title": t, "abstract": "x"}, "reason": "",
    })
    mcp = srv.create_semantic_scholar_server()
    res = asyncio.run(mcp.call_tool("verify_many", {"titles": ["A", "a", "B"]}))
    payload = _tool_text(res)
    out = json.loads(payload)
    assert out["total"] == 2                              # 「A」与「a」去重
    assert out["summary"][s2.VERDICT_OK] == 2
    assert out["results"][0]["paper"]["abstract"] is None   # with_abstract 默认关


def _tool_text(result) -> str:
    """call_tool 返回（CallToolResult）→ 文本。"""
    content = getattr(result, "content", None)
    if content:
        return getattr(content[0], "text", None) or str(content[0])
    return str(result)
