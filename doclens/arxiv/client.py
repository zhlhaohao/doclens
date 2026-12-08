"""arXiv 论文搜索与下载核心客户端（单一真相源）。

职责链：arXiv 官方 API 搜索（Atom XML → 结构化 dict）→ 经 markxiv.org
把 LaTeX 源经 pandoc 转成 GitHub-Flavored Markdown → 落盘知识库。

领域口径（2026-12-04 决议）：
- 搜索走 ``export.arxiv.org/api/query``（免 key）；3 秒节流由 arXiv 要求，
  本模块只做**进程内**最近一次请求时间的间隔保障（同进程串行调用足够）。
- 下载走 ``markxiv.org/abs/<id>``（免 key 的开源服务：拉 arXiv e-print
  LaTeX 源 → pandoc → gfm）。不走 PDF 抽文本——pandoc 路径保留标题层级、
  表格、代码、公式。已知瑕疵：``\\cite`` 展开的引用编号为空、ACM CCS 分类
  码偶有乱码——pandoc 固有，非本模块问题。
- 落盘目录调用者决定（output_dir），未指定兜底 ``论文/arXiv/``。
- 文件名 = ``<arxiv_id>.md``（无版本号——同一论文新版本覆盖）。
- 已知 arXiv 官方**没有** Markdown 下载功能（/format/ 只列 PDF/PS/Source）；
  markxiv 的 LaTeX→pandoc 是当前质量最好的 Markdown 来源。
"""
from __future__ import annotations

import difflib
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# arXiv 官方 API（免 key；arXiv 要求请求间隔 ≥ 3s）。
ARXIV_API_URL = "http://export.arxiv.org/api/query"
ARXIV_MIN_INTERVAL = 3.0

# markxiv.org：开源（tonydavis629/markxiv），免 key，拉 LaTeX 源经 pandoc 转 gfm。
MARKXIV_BASE = "https://markxiv.org"
# 单篇转换上限（实测 1–8s；pandoc 处理 300+ 页附录的大论文可能更久）。
MARKXIV_TIMEOUT = 120.0

# 兜底落盘目录（相对知识库工作目录）。
DEFAULT_OUTPUT_DIR = "论文/arXiv"

_UA = "doclens-arxiv/1.0 (+https://github.com/)"

_SORT_BY = {"relevance", "lastUpdatedDate", "submittedDate"}
_SORT_ORDER = {"ascending", "descending"}

_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV = "{http://arxiv.org/schemas/atom}"

# 进程内节流：arXiv 要求 ≥3s/请求。
_last_request_ts = 0.0


class ArxivError(Exception):
    """arXiv 搜索/下载失败的统一异常（CLI/MCP 壳层转用户可读文本）。"""


def _http_get(url: str, *, timeout: float, accept: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        raise ArxivError(f"HTTP {e.code} {e.reason}: {url}") from e
    except urllib.error.URLError as e:
        raise ArxivError(f"网络错误: {e.reason}") from e
    except TimeoutError as e:
        raise ArxivError(f"请求超时（{timeout:.0f}s）: {url}") from e


def _throttle() -> None:
    """arXiv API 节流：距上次请求不足 3s 则 sleep 补足（进程内）。"""
    global _last_request_ts
    wait = ARXIV_MIN_INTERVAL - (time.monotonic() - _last_request_ts)
    if wait > 0:
        time.sleep(wait)
    _last_request_ts = time.monotonic()


def build_search_url(
    query: str,
    *,
    max_results: int = 10,
    start: int = 0,
    sort_by: str = "relevance",
    sort_order: str = "descending",
) -> str:
    """组装 arXiv API 搜索 URL。query 原样透传（支持 ti:/au:/abs:/cat: 与 AND/OR/ANDNOT）。"""
    if not query or not query.strip():
        raise ArxivError("query 不能为空")
    if sort_by not in _SORT_BY:
        raise ArxivError(f"sort_by 不合法: {sort_by!r}（可选 {sorted(_SORT_BY)}）")
    if sort_order not in _SORT_ORDER:
        raise ArxivError(f"sort_order 不合法: {sort_order!r}（可选 {sorted(_SORT_ORDER)}）")
    if not 1 <= max_results <= 2000:
        raise ArxivError(f"max_results 超出范围 1–2000: {max_results}")
    if start < 0:
        raise ArxivError(f"start 不能为负: {start}")
    params = urllib.parse.urlencode({
        "search_query": query.strip(),
        "start": start,
        "max_results": max_results,
        "sortBy": sort_by,
        "sortOrder": sort_order,
    })
    return f"{ARXIV_API_URL}?{params}"


def _strip_version(arxiv_id: str) -> str:
    """去版本号并归一为裸 ID。

    - ``2606.13643v2`` → ``2606.13643``
    - ``http://arxiv.org/abs/2606.13643v1`` → ``2606.13643``
    - ``hep-th/9901001v3`` → ``hep-th/9901001``（旧式 ID 含斜杠，不能当 URL 切）
    """
    s = arxiv_id.strip()
    # 只对真正的 arXiv URL 取路径末段；裸旧式 ID 的 ``cat/nnn`` 保留
    if "/abs/" in s or "://arxiv.org/" in s:
        s = s.rsplit("/", 1)[-1]
    return re.sub(r"v\d+$", "", s)


def parse_atom(xml_bytes: bytes) -> Dict[str, Any]:
    """Atom XML → ``{"total": int, "papers": [...]}``。"""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as e:
        raise ArxivError(f"arXiv API 返回非合法 Atom XML: {e}") from e
    total_el = root.find("{http://a9.com/-/spec/opensearch/1.1/}totalResults")
    papers: List[Dict[str, Any]] = []
    for entry in root.findall(f"{_ATOM}entry"):
        def _text(tag: str) -> str:
            el = entry.find(tag)
            return re.sub(r"\s+", " ", el.text or "").strip() if el is not None and el.text else ""

        raw_id = _text(f"{_ATOM}id")
        published = _text(f"{_ATOM}published")
        updated = _text(f"{_ATOM}updated")
        primary = entry.find(f"{_ARXIV}primary_category")
        doi_el = entry.find(f"{_ARXIV}doi")
        comment_el = entry.find(f"{_ARXIV}comment")
        journal_el = entry.find(f"{_ARXIV}journal_ref")
        papers.append({
            "arxiv_id": _strip_version(raw_id),
            "versioned_id": raw_id.rsplit("/", 1)[-1] if "/" in raw_id else raw_id,
            "title": _text(f"{_ATOM}title"),
            "authors": [re.sub(r"\s+", " ", a.text or "").strip()
                        for a in entry.findall(f"{_ATOM}author/{_ATOM}name")],
            "abstract": _text(f"{_ATOM}summary"),
            "published": published,
            "updated": updated,
            "primary_category": primary.get("term", "") if primary is not None else "",
            "categories": [c.get("term", "") for c in entry.findall(f"{_ATOM}category")],
            "doi": doi_el.text.strip() if doi_el is not None and doi_el.text else "",
            "comment": re.sub(r"\s+", " ", comment_el.text or "").strip() if comment_el is not None else "",
            "journal_ref": journal_el.text.strip() if journal_el is not None and journal_el.text else "",
            "pdf_url": f"https://arxiv.org/pdf/{raw_id.rsplit('/', 1)[-1]}" if raw_id else "",
            "abs_url": f"https://arxiv.org/abs/{raw_id.rsplit('/', 1)[-1]}" if raw_id else "",
        })
    return {"total": int(total_el.text) if total_el is not None and total_el.text else len(papers),
            "papers": papers}


def search(
    query: str,
    *,
    max_results: int = 10,
    start: int = 0,
    sort_by: str = "relevance",
    sort_order: str = "descending",
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """arXiv 官方 API 搜索。返回 ``{"total", "returned", "papers"}``。"""
    url = build_search_url(query, max_results=max_results, start=start,
                           sort_by=sort_by, sort_order=sort_order)
    _throttle()
    data = _http_get(url, timeout=timeout, accept="application/atom+xml")
    result = parse_atom(data)
    result["returned"] = len(result["papers"])
    result["query"] = query
    return result


# ---------------------------------------------------------------------------
# 引用核实（双钥引用制的「钥匙 2」）
# ---------------------------------------------------------------------------

#: 标题匹配阈值（Levenshtein 距离比 × 100）。论文 arXiv 2604.05018 附录 D.3 原值 70。
MATCH_THRESHOLD = 70.0

#: 年份精确对齐的额外加分（仅用于候选排序，不影响阈值判定）。
YEAR_BONUS = 5.0

#: 判定结果枚举
VERDICT_OK = "ok"
VERDICT_REJECTED = "rejected"
VERDICT_LATE = "late"
VERDICT_NO_RESULT = "noresult"


def _norm_title(t: str) -> str:
    """标题归一化：小写、去标点、压缩空白（模糊匹配前处理）。"""
    t = re.sub(r"[^\w\s]", " ", (t or "").lower())
    return re.sub(r"\s+", " ", t).strip()


def title_ratio(a: str, b: str) -> float:
    """标题相似度（Levenshtein 距离比 × 100）。"""
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio() * 100.0


def _cutoff_boundary(cutoff: Optional[str]) -> Optional[str]:
    """研究截止日 → 严格边界（``YYYY-MM`` 精确到月时取该月第一天）。"""
    if not cutoff:
        return None
    c = cutoff.strip()
    if re.fullmatch(r"\d{4}-\d{2}", c):
        return f"{c}-01"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", c):
        return c
    if re.fullmatch(r"\d{4}", c):
        return f"{c}-01-01"
    return None


def verify(
    title: str,
    *,
    year: Optional[int] = None,
    cutoff: Optional[str] = None,
    max_results: int = 5,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """核实一篇论文是否真实存在（双钥引用制的「钥匙 2」）。

    arXiv 官方 API 免 key、无 429 配额问题，但**只覆盖有 arXiv 预印本的论文**
    （顶会论文多数有，期刊/书籍/早期工作没有）。

    四条规则：标题 Levenshtein 距离比 > 70、有可检索摘要、严格早于研究截止日、
    有唯一 arXiv ID（按去版本号的 id 去重）。

    返回 ``{"verdict", "query", "ratio", "paper", "reason"}``，verdict 取
    ``ok`` / ``rejected`` / ``late`` / ``noresult``。
    """
    query = (title or "").strip()
    if not query:
        raise ArxivError("title 不能为空")

    # 用 ti: 字段限定标题搜索，避免全文检索带来的噪声候选
    escaped = query.replace('"', " ")
    result = search(f'ti:"{escaped}"', max_results=max_results, timeout=timeout)
    papers = result.get("papers") or []
    if not papers:
        return {"verdict": VERDICT_NO_RESULT, "query": query, "ratio": None, "paper": None,
                "reason": "arXiv 无候选（该论文可能没有 arXiv 预印本）"}

    boundary = _cutoff_boundary(cutoff)
    scored: list[tuple[float, Dict[str, Any]]] = []
    for p in papers:
        r = title_ratio(query, str(p.get("title") or ""))
        pub_year = int(str(p.get("published") or "")[:4]) if str(p.get("published") or "")[:4].isdigit() else None
        if year and pub_year == int(year):
            r += 5.0
        scored.append((r, p))
    scored.sort(key=lambda x: x[0], reverse=True)
    _best_score, best = scored[0]
    raw_ratio = title_ratio(query, str(best.get("title") or ""))

    paper = {
        "arxiv_id": best.get("arxiv_id"),
        "title": best.get("title"),
        "year": int(str(best.get("published") or "")[:4])
                if str(best.get("published") or "")[:4].isdigit() else None,
        "publicationDate": str(best.get("published") or "")[:10],
        "venue": best.get("journal_ref") or "",
        "citationCount": None,          # arXiv API 不提供引用数
        "authors": best.get("authors") or [],
        "externalIds": {"ArXiv": best.get("arxiv_id"), "DOI": best.get("doi") or ""},
        "abstract": best.get("abstract") or None,
        "abs_url": best.get("abs_url") or "",
    }

    if not paper["arxiv_id"]:
        return {"verdict": VERDICT_REJECTED, "query": query, "ratio": round(raw_ratio, 1),
                "paper": paper, "reason": "候选无 arXiv ID"}
    if raw_ratio <= MATCH_THRESHOLD:
        return {"verdict": VERDICT_REJECTED, "query": query, "ratio": round(raw_ratio, 1),
                "paper": paper,
                "reason": f"标题匹配度 {raw_ratio:.1f} ≤ 阈值 {MATCH_THRESHOLD:.0f}"}
    if not paper["abstract"]:
        return {"verdict": VERDICT_REJECTED, "query": query, "ratio": round(raw_ratio, 1),
                "paper": paper, "reason": "候选无可检索摘要"}
    if boundary:
        pub = paper["publicationDate"] or (f"{paper['year']}-01-01" if paper["year"] else "")
        if pub and pub >= boundary:
            return {"verdict": VERDICT_LATE, "query": query, "ratio": round(raw_ratio, 1),
                    "paper": paper,
                    "reason": f"发表日 {pub} 不早于研究截止边界 {boundary}"}
    return {"verdict": VERDICT_OK, "query": query, "ratio": round(raw_ratio, 1),
            "paper": paper, "reason": ""}


def format_verify_result(result: Dict[str, Any], *, with_abstract: bool = True) -> str:
    """``verify`` 结果 → 给人看的文本（工具返回体）。"""
    v = result.get("verdict")
    p = result.get("paper") or {}
    head = {
        VERDICT_OK: "通过核实",
        VERDICT_REJECTED: "未通过（规则拒绝）",
        VERDICT_LATE: "未通过（晚于研究截止日）",
        VERDICT_NO_RESULT: "未通过（无候选）",
    }.get(v, str(v))
    lines = [f"{head}：{result.get('query', '')}"]
    if result.get("reason"):
        lines.append(f"原因：{result['reason']}")
    if p:
        lines.append(f"匹配度：{result.get('ratio')}（阈值 >{MATCH_THRESHOLD:.0f}）")
        lines.append(f"标题：{p.get('title')}")
        ids: List[str] = []
        if p.get("arxiv_id"):
            ids.append(f"arxiv_id：{p['arxiv_id']}")
        if p.get("abs_url"):
            ids.append(f"abs：{p['abs_url']}")
        if p.get("externalIds", {}).get("DOI"):
            ids.append(f"DOI：{p['externalIds']['DOI']}")
        lines.append("　".join(ids) if ids else "ID：—")
        lines.append(f"年份：{p.get('year')}　venue：{p.get('venue') or '—'}")
        au = p.get("authors") or []
        lines.append("作者：" + ("、".join(au[:5]) + ("…" if len(au) > 5 else "") if au else "—"))
        if with_abstract and p.get("abstract"):
            lines.append(f"摘要：{str(p['abstract'])[:600]}")
    return "\n".join(lines)


def _is_markdown(content: str) -> bool:
    """markxiv 返回体校验：以 ``# `` 开头且含 Markdown 结构。"""
    s = content.lstrip()
    return s.startswith("# ") and "\n" in s


# arXiv PDF 端点（免 key）：实测直接 200 application/pdf，无跳转；
# 无版本 ID 取最新版；不存在 → 404 text/html。大论文可到几十 MB，超时放宽。
ARXIV_PDF_BASE = "https://arxiv.org/pdf"
PDF_TIMEOUT = 180.0
_PDF_MAGIC = b"%PDF-"


def _normalize_id(arxiv_id: str) -> str:
    """归一 + 校验 arXiv ID，返回裸 ID（无版本）。

    旧式 ID（hep-th/9901001）含斜杠予以保留；每段须以字母数字开头——
    排除 ".." / ".hidden" 这类路径段，杜绝目录穿越。
    """
    base_id = _strip_version(arxiv_id)
    _SEG = r"[A-Za-z0-9][\w.\-]*"
    if not re.fullmatch(rf"{_SEG}(?:/{_SEG})?", base_id):
        raise ArxivError(f"arXiv ID 不合法: {arxiv_id!r}")
    return base_id


def _resolve_out_dir(workdir: Path, output_dir: Optional[str]) -> Path:
    """落盘目录：相对路径按知识库根解析，绝对路径原样；自动建目录。"""
    rel_dir = output_dir or DEFAULT_OUTPUT_DIR
    out_dir = (workdir / rel_dir) if not Path(rel_dir).is_absolute() else Path(rel_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def download_markdown(
    arxiv_id: str,
    *,
    workdir: Path,
    output_dir: Optional[str] = None,
    timeout: float = MARKXIV_TIMEOUT,
) -> Dict[str, Any]:
    """经 markxiv.org 下载单篇论文的 Markdown 并落盘。返回落盘路径与元信息。"""
    base_id = _normalize_id(arxiv_id)
    file_stem = base_id.replace("/", "-")  # 旧式 ID 的 / 换成 -，防建出子目录
    # 旧式 ID 的 / 是 markxiv 路径的一部分，不能被 quote 编成 %2F
    url = f"{MARKXIV_BASE}/abs/{urllib.parse.quote(base_id, safe='/')}"
    try:
        data = _http_get(url, timeout=timeout, accept="text/markdown")
    except ArxivError as e:
        # markxiv 错误码实测语义（2026-12-04 真机）：
        #   404 = 格式合法但不存在；422 = PDF-only 且 pdftotext 也失败；
        #   502 = ID 格式非法（arXiv 查询接口对垃圾 ID 报上游错，markxiv 透传）
        msg = str(e)
        if "HTTP 404" in msg:
            raise ArxivError(f"arXiv 上不存在该论文: {base_id}") from e
        if "HTTP 422" in msg:
            raise ArxivError(f"该论文无 LaTeX 源且 PDF 抽文本失败，无法转 Markdown: {base_id}") from e
        if "HTTP 502" in msg:
            raise ArxivError(f"arXiv ID 格式不合法（不是有效论文 ID）: {base_id}") from e
        raise
    content = data.decode("utf-8", "replace")
    if not _is_markdown(content):
        raise ArxivError(f"markxiv 返回非 Markdown 内容: {content[:80]!r}")
    # 标题 = 首行 ``# xxx``
    m = re.match(r"^#\s+(.+?)\s*$", content, re.M)
    title = m.group(1).strip() if m else ""

    out_dir = _resolve_out_dir(workdir, output_dir)
    out_path = out_dir / f"{file_stem}.md"
    out_path.write_text(content, encoding="utf-8", newline="\n")

    headings = sum(1 for line in content.splitlines() if line.startswith("#"))
    return {
        "arxiv_id": base_id,
        "title": title,
        "path": str(out_path),
        "size_bytes": len(content.encode("utf-8")),
        "headings": headings,
        "source": "markxiv.org (LaTeX→pandoc→gfm)",
    }


def download_pdf(
    arxiv_id: str,
    *,
    workdir: Path,
    output_dir: Optional[str] = None,
    timeout: float = PDF_TIMEOUT,
) -> Dict[str, Any]:
    """从 arXiv 官方端点下载论文 PDF 落盘（免 key）。返回落盘路径与元信息。

    与 ``download_markdown`` 落同一目录、同 ID 不同后缀——PDF 排版完整
    适合人读，Markdown 可全文检索，两者并存互补。无版本 ID 取最新版。
    """
    base_id = _normalize_id(arxiv_id)
    file_stem = base_id.replace("/", "-")
    url = f"{ARXIV_PDF_BASE}/{urllib.parse.quote(base_id, safe='/')}"
    try:
        data = _http_get(url, timeout=timeout, accept="application/pdf")
    except ArxivError as e:
        if "HTTP 404" in str(e):
            raise ArxivError(f"arXiv 上不存在该论文: {base_id}") from e
        raise
    if not data.startswith(_PDF_MAGIC):
        # 200 但非 PDF：arXiv 偶发返回 HTML 中间页 / 撤稿提示
        raise ArxivError(f"arXiv 返回非 PDF 内容（前 80 字节）: {data[:80]!r}")

    out_dir = _resolve_out_dir(workdir, output_dir)
    out_path = out_dir / f"{file_stem}.pdf"
    out_path.write_bytes(data)
    return {
        "arxiv_id": base_id,
        "path": str(out_path),
        "size_bytes": len(data),
        "source": "arxiv.org/pdf (official)",
    }


# download 的 format 取值 → (MIME/说明)。all = md + pdf 都下。
DOWNLOAD_FORMATS = ("md", "pdf", "all")


def download_paper(
    arxiv_id: str,
    *,
    format: str = "md",
    workdir: Path,
    output_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """按 ``format`` 下载单篇：md / pdf / all（两种都下）。

    返回 ``{"arxiv_id", "format", "files": [...], "failures": [...]}``。
    ``all`` 时两种格式各自独立成败——PDF 失败不影响已成功的 Markdown。
    """
    if format not in DOWNLOAD_FORMATS:
        raise ArxivError(f"format 不合法: {format!r}（可选 {' / '.join(DOWNLOAD_FORMATS)}）")
    fetchers = [download_markdown, download_pdf] if format == "all" else [
        download_markdown if format == "md" else download_pdf]
    files, failures = [], []
    for fetch in fetchers:
        try:
            files.append(fetch(arxiv_id, workdir=workdir, output_dir=output_dir))
        except ArxivError as e:
            failures.append({"format": "md" if fetch is download_markdown else "pdf",
                             "error": str(e)})
    # 坏 ID 在两种 fetch 里都会失败——合并成一条，别重复报
    if len(failures) == 2 and failures[0]["error"] == failures[1]["error"]:
        failures = failures[:1]
    if files:
        return {"arxiv_id": files[0]["arxiv_id"], "format": format,
                "files": files, "failures": failures}
    # 全失败：抛首个错（单格式保持原异常语义；all 时抛带格式标注的）
    if format == "all":
        raise ArxivError(f"md 与 pdf 均失败: {failures[0]['error']}")
    raise ArxivError(failures[0]["error"])


def format_search_result(result: Dict[str, Any], *, with_abstract: bool = True) -> str:
    """搜索结果 → agent 可读文本（MCP/CLI 共用）。"""
    lines = [f"共 {result['total']} 条（显示 {result['returned']} 条）"
             f" | query: {result['query']}"]
    if result["returned"] < result["total"]:
        lines.append(f"还有更多：用 start={result['returned']} 翻页")
    for i, p in enumerate(result["papers"], 1):
        authors = ", ".join(p["authors"][:3]) + (" et al." if len(p["authors"]) > 3 else "")
        lines.append("")
        lines.append(f"{i}. [{p['arxiv_id']}] {p['title']}")
        lines.append(f"   作者: {authors}")
        lines.append(f"   发布: {p['published'][:10]}  分类: {p['primary_category']}  "
                     f"引用: {p['journal_ref'] or '-'}")
        if p.get("comment"):
            lines.append(f"   备注: {p['comment'][:100]}")
        if with_abstract:
            lines.append(f"   摘要: {p['abstract'][:400]}{'…' if len(p['abstract']) > 400 else ''}")
    return "\n".join(lines)
