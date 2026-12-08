"""arXiv MCP stdio server 壳（GUI 内置注册，2026-12-04 决议）。

启动形态：``python -m doclens.arxiv``（mcp_client 内置注册经
``sys.executable -m doclens.arxiv`` spawn；不经设置页 mcp_servers.json）。

三件套（注册名 ``mcp__arxiv__<tool>``），同步阻塞语义：
- ``search``：arXiv 官方 API 搜索（免 key）
- ``download``：经 markxiv.org 把单篇转 Markdown 落盘知识库
- ``download_pdf``：从 arXiv 官方端点下载 PDF 原文落盘
- ``download_many``：批量下载（串行 + 节流；format 选 md / pdf）

**无需任何 API key**——arXiv API 与 markxiv 均免费免注册，故内置注册
无条件挂载（与 jimeng/mailer 的「配 key 才挂」不同）。

子进程 cwd = 宿主 spawn 时传的 cwd（GUI 的知识库工作目录），落盘目录
按此解析。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, List, Optional

from mcp.server.mcpserver import MCPServer

from doclens.arxiv.client import (
    ArxivError,
    DOWNLOAD_FORMATS,
    download_paper,
    format_search_result,
    format_verify_result,
    search,
    verify,
)

SERVER_NAME = "arxiv"

_VERIFY_DESCRIPTION = """核实一篇论文是否真实存在（双钥引用制的「钥匙 2」）。

写论文引用时用它验证候选论文——LLM 找的候选可能不存在或张冠李戴，必须经
arXiv 确认。**引未核实的论文 = 幻觉引用**。

四条核实规则（任一不满足即不通过）：
1. 标题模糊匹配 Levenshtein 距离比 > 70（年份精确对齐额外加分）
2. 候选有可检索摘要
3. 严格早于研究截止日（cutoff 精确到月时以该月第一天为界）
4. 有唯一 arXiv ID（按去版本号的 id 去重）

**限制**：只覆盖**有 arXiv 预印本**的论文（顶会论文多数有，期刊/书籍/早期工作
没有）。`noresult` **不代表论文不存在**——只说明它没有 arXiv 预印本，此时应
在正文里改用「已核实来源」或直接丢弃该候选，不要凭记忆补引用。

参数：
- title（必填）：论文标题原文（不要用引用 key 如 `Lu2024AIScientist`——查不到）
- year（可选）：发表年份，用于加分
- cutoff（可选）：研究截止日 `YYYY-MM-DD` 或 `YYYY-MM`
- with_abstract（默认 true）：是否返回摘要（省 token 可关）

返回：verdict（ok / rejected / late / noresult）+ 匹配度 + 论文元数据。
**noresult 不代表论文不存在**——只说明它没有 arXiv 预印本。"""

_FORMAT_PARAM = """- format：md（默认，经 markxiv 转 Markdown，可全文检索）/ pdf（arXiv 官方原文，排版完整）/ all（两种都下）；
  落同一目录、同 ID 不同后缀，可并存"""

_SEARCH_DESCRIPTION = """搜索 arXiv 论文（官方 API，免 key）。用户要找论文 / 查某主题的研究 / 查某作者的文章时用。

参数：
- query（必填）：arXiv 查询语法。支持字段前缀 ti:（标题）au:（作者）abs:（摘要）cat:（分类，如 cat:cs.AI）；
  布尔 AND / OR / ANDNOT（大写）；短语加双引号。例：ti:"agent harness" AND cat:cs.AI
- max_results：条数（默认 10，上限 2000）
- start：翻页偏移（默认 0；返回的「还有更多」行会给出下一页的 start）
- sort_by：relevance（默认）/ submittedDate / lastUpdatedDate
- sort_order：descending（默认）/ ascending
- with_abstract：false 则不返回摘要（只要标题列表时省 token）

返回：每篇的 arXiv_id、标题、作者、发布日期、分类、摘要；is_error=False 不代表有结果——
看「共 N 条」。arXiv **没有**星数/被引字段，按「最高星数」排序不可行，相关性排序是唯一原生依据。"""

_DOWNLOAD_DESCRIPTION = """把一篇 arXiv 论文下载落盘到知识库。用户要「下载 / 保存 / 拉取这篇论文」时用；search 拿到 arXiv_id 后调本工具。

参数：
- arxiv_id（必填）：如 2606.13643 或带版本的 2606.13643v2（版本号会被去掉，始终取最新版）
""" + _FORMAT_PARAM + """
- output_dir：落盘子目录（默认 论文/arXiv，相对知识库根）

返回 JSON：format + files[]（每格式一项：path / title / size_bytes / headings 或 source）+ failures[]。
Markdown 已知瑕疵（pandoc 固有）：引用编号为空、ACM CCS 分类码偶有乱码；图片是 arXiv HTML 外链（离线不可见，图注在）。
标题层级、正文、表格、代码、公式完好。PDF 经 pdf 解析器入索引，preview 面板可看原文排版。
同一论文重复下载会覆盖；下载后自动入知识库索引，可用 read_document 读。"""

_DOWNLOAD_MANY_DESCRIPTION = """批量把 arXiv 论文下载落盘（串行，自动节流）。用户要「把这 N 篇都下了」时用，一次调用替代 N 次 download。

参数：
- arxiv_ids（必填）：arXiv ID 列表
""" + _FORMAT_PARAM + """
- output_dir：同 download

返回：逐篇明细（每篇 files[] + failures[]）+ 汇总 ok/failed；部分失败不影响其余。"""

_DOWNLOAD_PDF_DESCRIPTION = """从 arXiv 官方端点下载论文 PDF 原文落盘到知识库（= download(format="pdf") 的显式别名）。用户明确要「PDF / 原文 / 原版排版」时用；若只是要读内容，优先 download（Markdown，可全文检索）。

参数：
- arxiv_id（必填）：如 2606.13643 或带版本 2606.13643v2（版本号会被去掉，始终取最新版）
- output_dir：落盘子目录（默认 论文/arXiv）

返回 JSON：落盘路径、大小。与 Markdown 落同一目录、同 ID 不同后缀，两者可并存。
PDF 经 treesearch 的 pdf 解析器入索引，同样可被 search_kb / read_document 检索与预览。"""


def _load_config() -> Any:
    """加载 doclens 配置（cwd = 宿主 spawn 传入的知识库工作目录）。"""
    from doclens.config import CortexConfig

    return CortexConfig.load()


def _workdir(config: Any) -> Path:
    return Path(config.search_path)


def _rel(path: str, workdir: Path) -> str:
    """路径转知识库相对形态（正斜杠；不在其内则原样）。"""
    try:
        return str(Path(path).resolve().relative_to(workdir.resolve())).replace("\\", "/")
    except ValueError:
        return path


def create_arxiv_server() -> MCPServer:
    """构建 arxiv MCP server（工具注册）。"""
    mcp = MCPServer(SERVER_NAME)

    @mcp.tool(name="search", description=_SEARCH_DESCRIPTION)
    def search_papers(
        query: str,
        max_results: int = 10,
        start: int = 0,
        sort_by: str = "relevance",
        sort_order: str = "descending",
        with_abstract: bool = True,
    ) -> str:
        try:
            result = search(query, max_results=max_results, start=start,
                            sort_by=sort_by, sort_order=sort_order)
        except ArxivError as e:
            return f"Error: {e}"
        return format_search_result(result, with_abstract=with_abstract)

    def _fetch(arxiv_id: str, fmt: str, output_dir: Optional[str]) -> str:
        """单篇下载 → JSON 文本（download / download_pdf 共用）。"""
        config = _load_config()
        wd = _workdir(config)
        try:
            result = download_paper(arxiv_id, format=fmt, workdir=wd, output_dir=output_dir)
        except ArxivError as e:
            return f"Error: {e}"
        for f in result["files"]:
            f["path"] = _rel(f["path"], wd)
        result["hint"] = (
            "文件已落知识库并自动入索引；可用 read_document 精读、search_kb/grep 全文检索；"
            "PDF 可在 preview 面板看原文排版。"
        )
        return json.dumps(result, ensure_ascii=False)

    @mcp.tool(name="verify", description=_VERIFY_DESCRIPTION)
    def verify_paper(
        title: str,
        year: Optional[int] = None,
        cutoff: Optional[str] = None,
        with_abstract: bool = True,
    ) -> str:
        """核实一篇论文是否真实存在（双钥引用制的「钥匙 2」）。"""
        try:
            result = verify(title, year=year, cutoff=cutoff)
        except ArxivError as e:
            return f"Error: {e}"
        return format_verify_result(result, with_abstract=with_abstract)

    @mcp.tool(name="download", description=_DOWNLOAD_DESCRIPTION)
    def download(arxiv_id: str, format: str = "md", output_dir: Optional[str] = None) -> str:
        return _fetch(arxiv_id, format, output_dir)

    @mcp.tool(name="download_pdf", description=_DOWNLOAD_PDF_DESCRIPTION)
    def download_pdf_tool(arxiv_id: str, output_dir: Optional[str] = None) -> str:
        return _fetch(arxiv_id, "pdf", output_dir)

    @mcp.tool(name="download_many", description=_DOWNLOAD_MANY_DESCRIPTION)
    def download_many(
        arxiv_ids: List[str],
        format: str = "md",
        output_dir: Optional[str] = None,
    ) -> str:
        if format not in DOWNLOAD_FORMATS:
            return f"Error: format 不合法: {format!r}（可选 {' / '.join(DOWNLOAD_FORMATS)}）"
        config = _load_config()
        wd = _workdir(config)
        done, failed = [], []
        for pid in arxiv_ids:
            try:
                r = download_paper(pid, format=format, workdir=wd, output_dir=output_dir)
            except ArxivError as e:
                failed.append({"arxiv_id": pid, "error": str(e)})
                continue
            for f in r["files"]:
                f["path"] = _rel(f["path"], wd)
            done.append(r)
        return json.dumps({
            "format": format,
            "ok": len(done), "failed": len(failed),
            "papers": done, "failures": failed,
        }, ensure_ascii=False)

    return mcp


def main() -> None:
    """stdio 入口：python -m doclens.arxiv"""
    server = create_arxiv_server()
    server.run()


if __name__ == "__main__":
    main()
