"""Semantic Scholar 核实客户端（单一真相源）。

职责：给定论文标题（+ 可选年份），经 Semantic Scholar Graph API 核实该论文
是否真实存在，并返回结构化元数据（paperId / 标题 / 作者 / 年份 / venue /
引用数 / 摘要 / externalIds）。

领域口径（2026-12-08 决议）：
- 走 ``https://api.semanticscholar.org/graph/v1/paper/search``，**免 key**，
  但官方限流约 **1 query/s**（未认证）；本模块只做**进程内**最近一次请求
  时间的间隔保障（同进程串行调用足够，与 arxiv 客户端同一套路）。
- 核实四条规则（论文 arXiv 2604.05018 附录 D.3）：
  1. 标题模糊匹配 **Levenshtein 距离比 > 70**（``difflib.SequenceMatcher``
     的 ratio × 100），年份精确对齐额外加分；
  2. 必须有可检索摘要（``abstract`` 非空）；
  3. 必须严格早于研究截止日（cutoff 精确到月时以该月第一天为界）；
  4. 按唯一 ``paperId`` 去重（由调用方按返回结果去重）。
- 判定结果四种：``ok``（通过）/ ``rejected``（匹配但被规则拒）/ ``late``
  （晚于 cutoff）/ ``noresult``（S2 无候选）。
- **不落盘**：本模块只核实与返回元数据，落盘由调用方决定（与 arxiv 的
  下载语义不同——S2 核实是「验证引用真实性」，不是「把论文搬进知识库」）。
"""
from __future__ import annotations

import difflib
import json
import logging
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Semantic Scholar Graph API（免 key；未认证限流约 1 query/s）。
S2_API_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
S2_MIN_INTERVAL = 1.1

#: 标题匹配阈值（Levenshtein 距离比 × 100）。论文原值 70。
MATCH_THRESHOLD = 70.0

#: 年份精确对齐的额外加分（仅用于候选排序，不影响阈值判定）。
YEAR_BONUS = 5.0

#: 单次查询超时（秒）。
S2_TIMEOUT = 30.0

#: 429 限流时的重试次数与退避基数（秒）。未认证配额极紧，单次请求常撞 429；
#: 指数退避 + 抖动让批量核实能慢慢推进而不是整批失败。
S2_MAX_RETRIES = 4
S2_BACKOFF_BASE = 2.0

#: 请求返回的字段（一次拿全，避免二次请求加剧限流）。
S2_FIELDS = "title,abstract,year,authors,venue,citationCount,externalIds,publicationDate"

_UA = "doclens-s2/1.0 (+https://github.com/)"

#: 进程内节流：S2 要求约 1 query/s。
_last_request_ts = 0.0

#: 判定结果枚举
VERDICT_OK = "ok"
VERDICT_REJECTED = "rejected"
VERDICT_LATE = "late"
VERDICT_NO_RESULT = "noresult"


class S2Error(Exception):
    """Semantic Scholar 核实失败的统一异常（CLI/MCP 壳层转用户可读文本）。"""


def _throttle() -> None:
    """进程内节流：保证两次请求间隔 ≥ ``S2_MIN_INTERVAL``。"""
    global _last_request_ts
    now = time.monotonic()
    wait = _last_request_ts + S2_MIN_INTERVAL - now
    if wait > 0:
        time.sleep(wait)
    _last_request_ts = time.monotonic()


def _http_get(url: str, *, timeout: float) -> bytes:
    """GET + 429 指数退避重试（S2 未认证配额极紧，单次请求常撞限流）。"""
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    last_err: Exception | None = None
    for attempt in range(S2_MAX_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < S2_MAX_RETRIES:
                # 优先用服务端 Retry-After，缺省指数退避 + 抖动
                retry_after = e.headers.get("Retry-After") if e.headers else None
                try:
                    wait = float(retry_after) if retry_after else S2_BACKOFF_BASE * (2 ** attempt)
                except (TypeError, ValueError):
                    wait = S2_BACKOFF_BASE * (2 ** attempt)
                wait = min(wait + random.uniform(0, 0.5), 60.0)
                logger.warning("S2 限流（429），%.1fs 后重试（%d/%d）",
                               wait, attempt + 1, S2_MAX_RETRIES)
                time.sleep(wait)
                last_err = e
                continue
            if e.code == 429:
                raise S2Error(
                    f"Semantic Scholar 限流（429），已重试 {S2_MAX_RETRIES} 次仍失败。"
                    "未认证配额约 1 query/s，请降低频率或分批核实"
                ) from e
            raise S2Error(f"Semantic Scholar HTTP {e.code}: {e.reason}") from e
        except urllib.error.URLError as e:
            raise S2Error(f"Semantic Scholar 网络错误：{e.reason}") from e
        except TimeoutError as e:
            raise S2Error("Semantic Scholar 请求超时") from e
    raise S2Error(f"Semantic Scholar 请求失败：{last_err}")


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


def search(query: str, *, limit: int = 5, year: Optional[int] = None) -> list[dict]:
    """按标题搜候选（原始返回，未做阈值判定）。"""
    if not (query or "").strip():
        raise S2Error("query 不能为空")
    params = {"query": query.strip(), "limit": str(max(1, min(int(limit), 20))), "fields": S2_FIELDS}
    if year:
        params["year"] = str(int(year))
    url = f"{S2_API_URL}?{urllib.parse.urlencode(params)}"
    _throttle()
    raw = _http_get(url, timeout=S2_TIMEOUT)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise S2Error(f"Semantic Scholar 返回非 JSON：{e}") from e
    papers = data.get("data") or []
    if not isinstance(papers, list):
        raise S2Error("Semantic Scholar 返回结构异常（data 不是数组）")
    return [p for p in papers if isinstance(p, dict)]


def verify(title: str, *, year: Optional[int] = None, cutoff: Optional[str] = None,
           limit: int = 5) -> dict:
    """核实一篇论文是否真实存在并返回元数据。

    返回 ``{"verdict": ok|rejected|late|noresult, "query": ..., "ratio": ...,
    "paper": {...} | None, "reason": "..."}``。

    四条规则任一不满足即非 ``ok``：匹配度 >70、有摘要、早于 cutoff、有 paperId。
    """
    query = (title or "").strip()
    if not query:
        raise S2Error("title 不能为空")
    candidates = search(query, limit=limit, year=year)
    if not candidates:
        return {"verdict": VERDICT_NO_RESULT, "query": query, "ratio": None, "paper": None,
                "reason": "Semantic Scholar 无候选"}

    boundary = _cutoff_boundary(cutoff)
    scored: list[tuple[float, dict]] = []
    for p in candidates:
        r = title_ratio(query, str(p.get("title") or ""))
        if year and p.get("year") == int(year):
            r += YEAR_BONUS
        scored.append((r, p))
    scored.sort(key=lambda x: x[0], reverse=True)
    best_ratio, best = scored[0]
    raw_ratio = title_ratio(query, str(best.get("title") or ""))

    paper = {
        "paperId": best.get("paperId"),
        "title": best.get("title"),
        "year": best.get("year"),
        "publicationDate": best.get("publicationDate") or "",
        "venue": best.get("venue") or "",
        "citationCount": best.get("citationCount"),
        "authors": [a.get("name") for a in (best.get("authors") or []) if isinstance(a, dict)],
        "externalIds": best.get("externalIds") or {},
        "abstract": best.get("abstract"),
    }

    if not paper["paperId"]:
        return {"verdict": VERDICT_REJECTED, "query": query, "ratio": round(raw_ratio, 1),
                "paper": paper, "reason": "候选无 paperId"}
    if raw_ratio <= MATCH_THRESHOLD:
        return {"verdict": VERDICT_REJECTED, "query": query, "ratio": round(raw_ratio, 1),
                "paper": paper,
                "reason": f"标题匹配度 {raw_ratio:.1f} ≤ 阈值 {MATCH_THRESHOLD:.0f}"}
    if not paper["abstract"]:
        return {"verdict": VERDICT_REJECTED, "query": query, "ratio": round(raw_ratio, 1),
                "paper": paper, "reason": "候选无可检索摘要"}
    if boundary:
        pub = str(paper["publicationDate"] or "")[:10]
        if not pub and paper["year"]:
            pub = f"{paper['year']}-01-01"
        if pub and pub >= boundary:
            return {"verdict": VERDICT_LATE, "query": query, "ratio": round(raw_ratio, 1),
                    "paper": paper, "reason": f"发表日 {pub} 不早于研究截止边界 {boundary}"}
    return {"verdict": VERDICT_OK, "query": query, "ratio": round(raw_ratio, 1),
            "paper": paper, "reason": ""}


def format_verify_result(result: dict, *, with_abstract: bool = True) -> str:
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
        lines.append(f"paperId：{p.get('paperId')}")
        lines.append(f"年份：{p.get('year')}　venue：{p.get('venue') or '—'}")
        lines.append(f"引用数：{p.get('citationCount')}")
        au = p.get("authors") or []
        lines.append("作者：" + ("、".join(au[:5]) + ("…" if len(au) > 5 else "") if au else "—"))
        if with_abstract and p.get("abstract"):
            lines.append(f"摘要：{str(p['abstract'])[:600]}")
    return "\n".join(lines)
