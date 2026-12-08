"""Semantic Scholar MCP stdio server 壳（GUI 内置注册，2026-12-08）。

启动形态：``python -m doclens.semantic_scholar``（mcp_client 内置注册经
``sys.executable -m doclens.semantic_scholar`` spawn；不经设置页 mcp_servers.json）。

三件套（注册名 ``mcp__semantic_scholar__<tool>``），同步阻塞语义：
- ``verify``：核实单篇论文是否真实存在（双钥引用制的钥匙 2）
- ``verify_many``：批量核实（串行 + 限流；按标题去重）
- ``search``：按标题/关键词搜候选（不做阈值判定，供探索）

**无需任何 API key**——Semantic Scholar Graph API 免 key，未认证限流约
1 query/s，故内置注册无条件挂载（与 arxiv 同）。

**为什么需要它**：宿主度量按工具调用统计检索量（``count_sources`` 只认
``ARXIV_DOWNLOAD_TOOLS`` / ``WEB_FETCH_TOOLS``）。员工若用 ``bash`` 写脚本
直调 S2 API，核实工作对宿主不可见——2026-12-08 真机：文献综述员落盘 32 份
资料却记为 0 检索量，被封顶 4 轮耗尽。做成 MCP server 后核实走可计数通道。

**不落盘**：本 server 只核实与返回元数据，不下载论文全文（那是 arxiv 的职责）。
"""
from __future__ import annotations

import json
from typing import Any, List, Optional

from mcp.server.mcpserver import MCPServer

from doclens.semantic_scholar.client import (
    MATCH_THRESHOLD,
    S2Error,
    format_verify_result,
    search,
    verify,
)

SERVER_NAME = "semantic_scholar"

_VERIFY_DESCRIPTION = f"""核实一篇论文是否真实存在（双钥引用制的「钥匙 2」）。

写论文引用时用它验证候选论文——LLM 找的候选可能不存在或张冠李戴，必须经
Semantic Scholar 确认。**引未核实的论文 = 幻觉引用**。

四条核实规则（任一不满足即不通过）：
1. 标题模糊匹配 Levenshtein 距离比 > {MATCH_THRESHOLD:.0f}（年份精确对齐额外加分）
2. 候选有可检索摘要
3. 严格早于研究截止日（cutoff 精确到月时以该月第一天为界）
4. 有唯一 paperId（调用方按它去重）

参数：
- title（必填）：论文标题原文（不要用引用 key 如 `Lu2024AIScientist`——查不到）
- year（可选）：发表年份，用于加分与筛选
- cutoff（可选）：研究截止日 `YYYY-MM-DD` 或 `YYYY-MM`
- with_abstract（默认 true）：是否返回摘要（省 token 可关）

返回：verdict（ok / rejected / late / noresult）+ 匹配度 + 论文元数据
（paperId / 标题 / 年份 / venue / 引用数 / 作者 / 摘要）。"""

_SEARCH_DESCRIPTION = """按标题或关键词搜 Semantic Scholar 候选（**不做阈值判定**，供探索）。

与 verify 的区别：search 返回全部候选，verify 给出是否通过核实的判定。
要引用某篇论文请用 verify。

参数：
- query（必填）：标题或关键词
- limit：候选条数（默认 5，上限 20）
- year（可选）：限定年份

返回：候选列表，每条含 paperId / 标题 / 年份 / venue / 引用数 / 摘要。"""

_VERIFY_MANY_DESCRIPTION = """批量核实多篇论文（串行 + 限流；按标题去重）。

写 Introduction / Related Work 前把候选清单一次核实完。Semantic Scholar
限流约 1 query/s，N 篇约需 N 秒——**一次调用比 N 次 verify 省往返**。

参数：
- titles（必填）：论文标题列表
- cutoff（可选）：研究截止日 `YYYY-MM-DD` 或 `YYYY-MM`
- with_abstract（默认 false）：是否返回摘要（批量时建议关掉省 token）

返回 JSON：每篇的 verdict + 匹配度 + 元数据，以及汇总（ok / rejected / late /
noresult 各几条）。"""


def create_semantic_scholar_server() -> MCPServer:
    """构建 semantic_scholar MCP server（工具注册）。"""
    mcp = MCPServer(SERVER_NAME)

    @mcp.tool(name="verify", description=_VERIFY_DESCRIPTION)
    def verify_paper(
        title: str,
        year: Optional[int] = None,
        cutoff: Optional[str] = None,
        with_abstract: bool = True,
    ) -> str:
        try:
            result = verify(title, year=year, cutoff=cutoff)
        except S2Error as e:
            return f"Error: {e}"
        return format_verify_result(result, with_abstract=with_abstract)

    @mcp.tool(name="verify_many", description=_VERIFY_MANY_DESCRIPTION)
    def verify_many(
        titles: List[str],
        cutoff: Optional[str] = None,
        with_abstract: bool = False,
    ) -> str:
        seen: set[str] = set()
        results: list[dict] = []
        for t in titles or []:
            key = (t or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            try:
                r = verify(t, cutoff=cutoff)
            except S2Error as e:
                results.append({"query": t, "verdict": "error", "reason": str(e), "paper": None})
                continue
            if not with_abstract and r.get("paper"):
                r = {**r, "paper": {**r["paper"], "abstract": None}}
            results.append(r)
        summary: dict[str, int] = {}
        for r in results:
            v = str(r.get("verdict"))
            summary[v] = summary.get(v, 0) + 1
        return json.dumps({"results": results, "summary": summary, "total": len(results)},
                          ensure_ascii=False)

    @mcp.tool(name="search", description=_SEARCH_DESCRIPTION)
    def search_papers(query: str, limit: int = 5, year: Optional[int] = None) -> str:
        try:
            papers = search(query, limit=limit, year=year)
        except S2Error as e:
            return f"Error: {e}"
        if not papers:
            return f"未找到候选：{query}"
        out: list[dict] = []
        for p in papers:
            out.append({
                "paperId": p.get("paperId"),
                "title": p.get("title"),
                "year": p.get("year"),
                "venue": p.get("venue") or "",
                "citationCount": p.get("citationCount"),
                "abstract": (str(p.get("abstract"))[:300] if p.get("abstract") else None),
            })
        return json.dumps({"query": query, "count": len(out), "candidates": out},
                          ensure_ascii=False)

    return mcp


def main() -> None:
    """stdio 入口：python -m doclens.semantic_scholar"""
    server = create_semantic_scholar_server()
    server.run()


if __name__ == "__main__":
    main()
