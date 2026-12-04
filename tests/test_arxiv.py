"""doclens.arxiv.client 单元测试（mock urllib，不触网）。"""
from __future__ import annotations

import io
import json
import urllib.error
from unittest import mock

import pytest

from doclens.arxiv import client as ax

# ---------- 最小 Atom fixture（结构对齐 arXiv API 真实返回） ----------

_ATOM_FIXTURE = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <opensearch:totalResults>694</opensearch:totalResults>
  <entry>
    <id>http://arxiv.org/abs/2606.13643v1</id>
    <title>Recursive Agent
      Harnesses</title>
    <summary>Recursive language models  (RLMs) showed...</summary>
    <author><name>Elias  Lumer</name></author>
    <author><name>Sahil Sen</name></author>
    <published>2026-06-11T17:47:30Z</published>
    <updated>2026-06-12T10:00:00Z</updated>
    <arxiv:primary_category term="cs.CL"/>
    <category term="cs.CL"/>
    <category term="cs.AI"/>
    <arxiv:comment>12 pages</arxiv:comment>
    <arxiv:journal_ref>Proc. of X 2026</arxiv:journal_ref>
    <link href="http://arxiv.org/pdf/2606.13643v1" rel="related" title="pdf"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2603.25723v2</id>
    <title>Natural-Language Agent Harnesses</title>
    <summary>Agent performance...</summary>
    <author><name>Linyue Pan</name></author>
    <published>2026-03-26T17:58:15Z</published>
    <updated>2026-03-27T00:00:00Z</updated>
    <arxiv:primary_category term="cs.AI"/>
    <category term="cs.AI"/>
    <arxiv:doi>10.48550/arXiv.2603.25723</arxiv:doi>
  </entry>
</feed>
"""


def _fake_response(body: bytes, content_type: str = "application/atom+xml"):
    resp = mock.Mock()
    resp.read.return_value = body
    resp.headers = {"Content-Type": content_type}
    resp.__enter__ = lambda self: self
    resp.__exit__ = lambda self, *a: False
    return resp


# ---------- URL 组装与校验 ----------

def test_build_search_url_encodes_query_and_params():
    url = ax.build_search_url('ti:"agent harness" AND cat:cs.AI', max_results=25, start=10)
    assert url.startswith(ax.ARXIV_API_URL + "?")
    assert "search_query=ti%3A%22agent+harness%22+AND+cat%3Acs.AI" in url
    assert "max_results=25" in url and "start=10" in url
    assert "sortBy=relevance" in url and "sortOrder=descending" in url


@pytest.mark.parametrize("kwargs", [
    {"query": "   "},
    {"query": "x", "sort_by": "stars"},
    {"query": "x", "sort_order": "up"},
    {"query": "x", "max_results": 0},
    {"query": "x", "max_results": 5000},
    {"query": "x", "start": -1},
])
def test_build_search_url_rejects_bad_input(kwargs):
    with pytest.raises(ax.ArxivError):
        ax.build_search_url(**kwargs)


def test_strip_version():
    assert ax._strip_version("2606.13643v2") == "2606.13643"
    assert ax._strip_version("2606.13643") == "2606.13643"
    assert ax._strip_version("http://arxiv.org/abs/2606.13643v1") == "2606.13643"
    assert ax._strip_version("hep-th/9901001v3") == "hep-th/9901001"


# ---------- Atom 解析 ----------

def test_parse_atom_fields():
    r = ax.parse_atom(_ATOM_FIXTURE)
    assert r["total"] == 694
    assert len(r["papers"]) == 2
    p = r["papers"][0]
    assert p["arxiv_id"] == "2606.13643"
    assert p["versioned_id"] == "2606.13643v1"
    assert p["title"] == "Recursive Agent Harnesses"  # 折叠换行
    assert p["authors"] == ["Elias Lumer", "Sahil Sen"]
    assert p["published"] == "2026-06-11T17:47:30Z"
    assert p["primary_category"] == "cs.CL"
    assert p["categories"] == ["cs.CL", "cs.AI"]
    assert p["comment"] == "12 pages"
    assert p["journal_ref"] == "Proc. of X 2026"
    assert p["doi"] == ""
    assert p["pdf_url"] == "https://arxiv.org/pdf/2606.13643v1"
    assert r["papers"][1]["doi"] == "10.48550/arXiv.2603.25723"


def test_parse_atom_bad_xml():
    with pytest.raises(ax.ArxivError, match="Atom"):
        ax.parse_atom(b"<not-xml")


def test_parse_atom_empty_feed():
    empty = b'<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
    r = ax.parse_atom(empty)
    assert r["papers"] == [] and r["total"] == 0


# ---------- search（mock HTTP + 节流） ----------

def test_search_ok(monkeypatch):
    monkeypatch.setattr(ax, "_last_request_ts", 0.0)
    with mock.patch.object(ax.urllib.request, "urlopen", return_value=_fake_response(_ATOM_FIXTURE)) as m:
        r = ax.search("agent harness", max_results=2)
    assert r["returned"] == 2 and r["total"] == 694 and r["query"] == "agent harness"
    req = m.call_args[0][0]
    assert "agent+harness" in req.full_url
    assert req.headers["User-agent"].startswith("doclens-arxiv")


def test_search_http_error(monkeypatch):
    monkeypatch.setattr(ax, "_last_request_ts", 0.0)
    err = urllib.error.HTTPError("u", 429, "Too Many", {}, io.BytesIO(b""))
    with mock.patch.object(ax.urllib.request, "urlopen", side_effect=err):
        with pytest.raises(ax.ArxivError, match="429"):
            ax.search("x")


def test_throttle_sleeps_to_fill_interval(monkeypatch):
    calls = []
    monkeypatch.setattr(ax.time, "sleep", lambda s: calls.append(s))
    monkeypatch.setattr(ax.time, "monotonic", lambda: 100.0)
    ax._last_request_ts = 100.0  # 刚请求过
    ax._throttle()
    assert calls and 2.9 < calls[0] <= ax.ARXIV_MIN_INTERVAL
    calls.clear()
    ax._last_request_ts = 90.0  # 10s 前请求过
    ax._throttle()
    assert calls == []


# ---------- download ----------

_MD_FIXTURE = "# Recursive Agent Harnesses\n\n## Authors\n\nElias Lumer\n\n## Abstract\n\nText\n\n# Introduction\n\nBody *em*.\n"


def test_download_writes_file_and_metadata(tmp_path):
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(_MD_FIXTURE.encode(), "text/markdown")) as m:
        r = ax.download_markdown("2606.13643v1", workdir=tmp_path)
    out = tmp_path / ax.DEFAULT_OUTPUT_DIR / "2606.13643.md"
    assert out.exists() and out.read_text(encoding="utf-8") == _MD_FIXTURE
    assert r["arxiv_id"] == "2606.13643"
    assert r["title"] == "Recursive Agent Harnesses"
    assert r["headings"] == 4
    assert r["path"] == str(out)
    req = m.call_args[0][0]
    assert req.full_url == f"{ax.MARKXIV_BASE}/abs/2606.13643"
    assert req.headers["Accept"] == "text/markdown"


def test_download_legacy_id_keeps_slash_in_url_but_not_in_filename(tmp_path):
    """旧式 ID hep-th/9901001：URL 保留 /，落盘名换成 -。"""
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(_MD_FIXTURE.encode(), "text/markdown")) as m:
        r = ax.download_markdown("hep-th/9901001v3", workdir=tmp_path)
    assert r["arxiv_id"] == "hep-th/9901001"
    assert (tmp_path / ax.DEFAULT_OUTPUT_DIR / "hep-th-9901001.md").exists()
    assert m.call_args[0][0].full_url == f"{ax.MARKXIV_BASE}/abs/hep-th/9901001"


def test_download_output_dir_override_and_absolute(tmp_path):
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(_MD_FIXTURE.encode(), "text/markdown")):
        ax.download_markdown("2606.13643", workdir=tmp_path, output_dir="自定义/目录")
        abs_dir = tmp_path / "elsewhere"
        ax.download_markdown("2606.13643", workdir=tmp_path / "unused", output_dir=str(abs_dir))
    assert (tmp_path / "自定义/目录/2606.13643.md").exists()
    assert (abs_dir / "2606.13643.md").exists()


def test_download_rejects_bad_id(tmp_path):
    # 含目录穿越 / 隐藏段 / 注入字符 / 空——全部在触网前拦下
    for bad in ("../etc", "..", ".hidden", "2606.13643;rm", "a/../b", ""):
        with mock.patch.object(ax.urllib.request, "urlopen") as m:
            with pytest.raises(ax.ArxivError, match="不合法"):
                ax.download_markdown(bad, workdir=tmp_path)
            m.assert_not_called()  # 校验在 HTTP 之前


def test_download_maps_markxiv_404_422_502(tmp_path):
    """markxiv 错误码实测语义：404 不存在 / 422 无源 / 502 格式非法。"""
    for code, needle in ((404, "不存在"), (422, "无 LaTeX 源"), (502, "格式不合法")):
        err = urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b""))
        with mock.patch.object(ax.urllib.request, "urlopen", side_effect=err):
            with pytest.raises(ax.ArxivError, match=needle):
                ax.download_markdown("2606.13643", workdir=tmp_path)


def test_download_rejects_non_markdown_body(tmp_path):
    html = b"<html>oops</html>"
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(html, "text/html")):
        with pytest.raises(ax.ArxivError, match="非 Markdown"):
            ax.download_markdown("2606.13643", workdir=tmp_path)
    assert not (tmp_path / ax.DEFAULT_OUTPUT_DIR).exists()


# ---------- download_pdf ----------

_PDF_FIXTURE = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def test_download_pdf_writes_bytes(tmp_path):
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(_PDF_FIXTURE, "application/pdf")) as m:
        r = ax.download_pdf("2606.13643v1", workdir=tmp_path)
    out = tmp_path / ax.DEFAULT_OUTPUT_DIR / "2606.13643.pdf"
    assert out.read_bytes() == _PDF_FIXTURE
    assert r == {"arxiv_id": "2606.13643", "path": str(out),
                 "size_bytes": len(_PDF_FIXTURE), "source": "arxiv.org/pdf (official)"}
    req = m.call_args[0][0]
    assert req.full_url == f"{ax.ARXIV_PDF_BASE}/2606.13643"
    assert req.headers["Accept"] == "application/pdf"


def test_download_pdf_legacy_id(tmp_path):
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(_PDF_FIXTURE, "application/pdf")) as m:
        ax.download_pdf("hep-th/9901001", workdir=tmp_path)
    assert (tmp_path / ax.DEFAULT_OUTPUT_DIR / "hep-th-9901001.pdf").exists()
    assert m.call_args[0][0].full_url == f"{ax.ARXIV_PDF_BASE}/hep-th/9901001"


def test_download_pdf_rejects_bad_id_before_http(tmp_path):
    with mock.patch.object(ax.urllib.request, "urlopen") as m:
        with pytest.raises(ax.ArxivError, match="不合法"):
            ax.download_pdf("../etc", workdir=tmp_path)
    m.assert_not_called()


def test_download_pdf_maps_404(tmp_path):
    err = urllib.error.HTTPError("u", 404, "x", {}, io.BytesIO(b"<html>"))
    with mock.patch.object(ax.urllib.request, "urlopen", side_effect=err):
        with pytest.raises(ax.ArxivError, match="不存在"):
            ax.download_pdf("9999.99999", workdir=tmp_path)


def test_download_pdf_rejects_html_body(tmp_path):
    """200 但非 %PDF-（arXiv 偶发中间页/撤稿提示）→ 不落盘、报错。"""
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(b"<html>oops</html>", "text/html")):
        with pytest.raises(ax.ArxivError, match="非 PDF"):
            ax.download_pdf("2606.13643", workdir=tmp_path)
    assert not (tmp_path / ax.DEFAULT_OUTPUT_DIR).exists()


def test_md_and_pdf_coexist_same_dir(tmp_path):
    """同 ID 的 .md 与 .pdf 并存同一目录，互不覆盖。"""
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(_MD_FIXTURE.encode(), "text/markdown")):
        ax.download_markdown("2606.13643", workdir=tmp_path)
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(_PDF_FIXTURE, "application/pdf")):
        ax.download_pdf("2606.13643", workdir=tmp_path)
    d = tmp_path / ax.DEFAULT_OUTPUT_DIR
    assert sorted(p.name for p in d.iterdir()) == ["2606.13643.md", "2606.13643.pdf"]
    assert (d / "2606.13643.pdf").read_bytes() == _PDF_FIXTURE


# ---------- download_paper（format 分派：md / pdf / all） ----------

def _md_resp():
    return _fake_response(_MD_FIXTURE.encode(), "text/markdown")


def _pdf_resp():
    return _fake_response(_PDF_FIXTURE, "application/pdf")


def test_download_paper_each_format(tmp_path):
    ax.download_paper("2606.13643", format="md", workdir=tmp_path)
    ax.download_paper("2606.13643", format="pdf", workdir=tmp_path)
    d = tmp_path / ax.DEFAULT_OUTPUT_DIR
    assert sorted(p.name for p in d.iterdir()) == ["2606.13643.md", "2606.13643.pdf"]


def test_download_paper_all_downloads_both(tmp_path):
    """all：两种都下，files[] 两项，顺序 md → pdf。"""
    with mock.patch.object(ax.urllib.request, "urlopen", side_effect=[_md_resp(), _pdf_resp()]) as m:
        r = ax.download_paper("2606.13643", format="all", workdir=tmp_path)
    assert r["format"] == "all" and r["failures"] == []
    assert [f["path"].rsplit(".", 1)[-1] for f in r["files"]] == ["md", "pdf"]
    assert [c.args[0].full_url.split("/abs/")[-1] if "/abs/" in c.args[0].full_url
            else "pdf" for c in m.call_args_list] == ["2606.13643", "pdf"]
    assert sorted(p.name for p in (tmp_path / ax.DEFAULT_OUTPUT_DIR).iterdir()) == [
        "2606.13643.md", "2606.13643.pdf"]


def test_download_paper_all_partial_failure_keeps_success(tmp_path):
    """all 时 PDF 失败不影响已成功的 Markdown；failures 带 pdf 标注。"""
    err = urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b""))
    with mock.patch.object(ax.urllib.request, "urlopen", side_effect=[_md_resp(), err]):
        r = ax.download_paper("2606.13643", format="all", workdir=tmp_path)
    assert len(r["files"]) == 1 and r["files"][0]["path"].endswith(".md")
    assert len(r["failures"]) == 1 and r["failures"][0]["format"] == "pdf"
    assert "503" in r["failures"][0]["error"]
    assert (tmp_path / ax.DEFAULT_OUTPUT_DIR / "2606.13643.md").exists()


def test_download_paper_bad_id_dedupes_failure(tmp_path):
    """坏 ID 在两种 fetch 里都失败 → 合并成一条，且未触网。"""
    with mock.patch.object(ax.urllib.request, "urlopen") as m:
        with pytest.raises(ax.ArxivError, match="不合法"):
            ax.download_paper("../etc", format="all", workdir=tmp_path)
    m.assert_not_called()


def test_download_paper_rejects_bad_format(tmp_path):
    with pytest.raises(ax.ArxivError, match="format"):
        ax.download_paper("2606.13643", format="epub", workdir=tmp_path)


def test_download_paper_all_both_fail_raises(tmp_path):
    err = urllib.error.HTTPError("u", 404, "x", {}, io.BytesIO(b""))
    with mock.patch.object(ax.urllib.request, "urlopen", side_effect=[err, err]):
        with pytest.raises(ax.ArxivError, match="md 与 pdf 均失败"):
            ax.download_paper("9999.99999", format="all", workdir=tmp_path)


# ---------- 结果格式化 ----------

def test_format_search_result():
    r = ax.parse_atom(_ATOM_FIXTURE)
    r["returned"], r["query"] = 2, "agent harness"
    text = ax.format_search_result(r)
    assert "共 694 条（显示 2 条）" in text
    assert "start=2 翻页" in text
    assert "1. [2606.13643] Recursive Agent Harnesses" in text
    assert "et al." not in text  # 2 作者不出现
    text2 = ax.format_search_result(r, with_abstract=False)
    assert "摘要" not in text2


# ---------- 内置注册（免 key 无条件挂载） ----------

def test_builtin_unconditional_without_any_key(monkeypatch):
    from doclens import mcp_client
    from doclens.config import CortexConfig

    monkeypatch.delenv("JIMENG_API_KEY", raising=False)
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.setattr(CortexConfig, "load", classmethod(lambda cls: CortexConfig(_env_file=None)))
    names = [c["name"] for c in mcp_client.builtin_server_configs()]
    assert "arxiv" in names
    assert "jimeng" not in names and "mailer" not in names


def test_builtin_survives_config_load_failure(monkeypatch):
    """CortexConfig.load() 抛错时 arxiv 仍在（repo_root/base_env 不依赖配置）。"""
    from doclens import mcp_client
    from doclens.config import CortexConfig

    def boom(cls):
        raise RuntimeError("config broken")
    monkeypatch.setattr(CortexConfig, "load", classmethod(boom))
    cfgs = [c for c in mcp_client.builtin_server_configs() if c["name"] == "arxiv"]
    assert len(cfgs) == 1
    c = cfgs[0]
    assert c["id"] == mcp_client.BUILTIN_ID_PREFIX + "arxiv"
    assert c["args"] == ["-m", "doclens.arxiv"]
    assert c["timeout"] == mcp_client.ARXIV_TIMEOUT == 180.0
    assert c["enabled"] is True
    assert "PYTHONPATH" in c["env"]


# ---------- CLI 解析 ----------

def test_cli_parser_registered():
    from doclens.cortex_cli import _build_parser

    parser = _build_parser()
    a = parser.parse_args(["arxiv", "search", "agent", "harness", "--max", "5", "--no-abstract"])
    assert a.command == "arxiv" and a.arxiv_action == "search"
    assert a.query == ["agent", "harness"] and a.max == 5 and a.no_abstract
    d = parser.parse_args(["arxiv", "download", "2606.13643", "2603.25723", "--output-dir", "论文/x"])
    assert d.arxiv_action == "download" and d.format == "md"
    assert d.arxiv_ids == ["2606.13643", "2603.25723"] and d.output_dir == "论文/x"
    p = parser.parse_args(["arxiv", "download", "2606.13643", "--format", "pdf"])
    assert p.format == "pdf"
    a = parser.parse_args(["arxiv", "download", "2606.13643", "--format", "all"])
    assert a.format == "all"
    with pytest.raises(SystemExit):
        parser.parse_args(["arxiv", "download", "2606.13643", "--format", "epub"])


def test_cli_download_prints_and_exit_code(monkeypatch, tmp_path, capsys):
    from doclens.arxiv import cli as cli_mod
    from doclens.config import CortexConfig

    monkeypatch.setattr(CortexConfig, "load", classmethod(lambda cls: CortexConfig(search_path=str(tmp_path))))
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(_MD_FIXTURE.encode(), "text/markdown")):
        cli_mod._cli_download(type("A", (), {"arxiv_ids": ["2606.13643"], "output_dir": None,
                                               "format": "md"})(), None, None)
    out = capsys.readouterr().out
    assert "[2606.13643] Recursive Agent Harnesses" in out and "2606.13643.md" in out


def test_cli_download_pdf_format(monkeypatch, tmp_path, capsys):
    from doclens.arxiv import cli as cli_mod
    from doclens.config import CortexConfig

    monkeypatch.setattr(CortexConfig, "load", classmethod(lambda cls: CortexConfig(search_path=str(tmp_path))))
    with mock.patch.object(ax.urllib.request, "urlopen",
                           return_value=_fake_response(_PDF_FIXTURE, "application/pdf")) as m:
        cli_mod._cli_download(type("A", (), {"arxiv_ids": ["2606.13643"], "output_dir": None,
                                               "format": "pdf"})(), None, None)
    assert m.call_args[0][0].full_url.startswith(ax.ARXIV_PDF_BASE)
    out = capsys.readouterr().out
    assert "2606.13643.pdf" in out
    assert (tmp_path / ax.DEFAULT_OUTPUT_DIR / "2606.13643.pdf").read_bytes() == _PDF_FIXTURE


def test_cli_download_all(monkeypatch, tmp_path, capsys):
    from doclens.arxiv import cli as cli_mod
    from doclens.config import CortexConfig

    monkeypatch.setattr(CortexConfig, "load", classmethod(lambda cls: CortexConfig(search_path=str(tmp_path))))
    with mock.patch.object(ax.urllib.request, "urlopen", side_effect=[_md_resp(), _pdf_resp()]):
        cli_mod._cli_download(type("A", (), {"arxiv_ids": ["2606.13643"], "output_dir": None,
                                               "format": "all"})(), None, None)
    out = capsys.readouterr().out
    assert "2606.13643.md" in out and "2606.13643.pdf" in out
    assert len(list((tmp_path / ax.DEFAULT_OUTPUT_DIR).iterdir())) == 2
