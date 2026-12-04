"""arXiv CLI 子命令实现（``doclens arxiv search|download ...``）。

skill/脚本直调入口：与 MCP server 共享同一核心客户端。
handler 不依赖索引组件（cortex_cli.main 特判跳过 _init_components，
仿 jimeng/mail 先例），自行 CortexConfig.load() 拿工作目录。
"""
from __future__ import annotations

import argparse
import json
from typing import Any


def register_parser(sub: argparse._SubParsersAction) -> None:
    """注册 ``doclens arxiv`` 子命令（二级 subparsers，仿 jimeng）。"""
    arxiv_parser = sub.add_parser(
        "arxiv",
        help="arXiv 论文搜索与下载（官方 API 搜索；Markdown 落盘知识库）",
    )
    arxiv_sub = arxiv_parser.add_subparsers(dest="arxiv_action", required=True)

    s = arxiv_sub.add_parser("search", help="搜索 arXiv 论文（免 key）")
    s.add_argument("query", nargs="+", help="查询（arXiv 语法：ti:/au:/abs:/cat: 与 AND/OR/ANDNOT）")
    s.add_argument("--max", type=int, default=10, help="条数（默认 10）")
    s.add_argument("--start", type=int, default=0, help="翻页偏移")
    s.add_argument(
        "--sort-by", type=str, default="relevance",
        choices=["relevance", "submittedDate", "lastUpdatedDate"],
    )
    s.add_argument(
        "--sort-order", type=str, default="descending",
        choices=["ascending", "descending"],
    )
    s.add_argument("--no-abstract", action="store_true", help="不输出摘要")
    s.add_argument("--json", action="store_true", help="输出 JSON（默认可读文本）")
    s.set_defaults(func=_cli_search)

    d = arxiv_sub.add_parser("download", help="下载论文（默认 Markdown；--format pdf 取官方 PDF 原文）")
    d.add_argument("arxiv_ids", nargs="+", help="arXiv ID（可多个）")
    d.add_argument(
        "--format", type=str, default="md", choices=["md", "pdf", "all"],
        help="md = 经 markxiv 转 Markdown（可全文检索，默认）；pdf = arXiv 官方原文；all = 两种都下",
    )
    d.add_argument("--output-dir", type=str, default=None, help="落盘子目录（默认 论文/arXiv）")
    d.set_defaults(func=_cli_download)


def _cli_search(args: Any, config: Any, idx: Any) -> None:
    from doclens.arxiv.client import ArxivError, format_search_result, search

    try:
        result = search(
            " ".join(args.query), max_results=args.max, start=args.start,
            sort_by=args.sort_by, sort_order=args.sort_order,
        )
    except ArxivError as e:
        print(f"搜索失败: {e}")
        raise SystemExit(1) from e
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(format_search_result(result, with_abstract=not args.no_abstract))


def _cli_download(args: Any, config: Any, idx: Any) -> None:
    from pathlib import Path

    from doclens.arxiv.client import ArxivError, download_paper
    from doclens.config import CortexConfig

    workdir = Path(CortexConfig.load().search_path)
    failed = 0
    for pid in args.arxiv_ids:
        try:
            r = download_paper(pid, format=args.format, workdir=workdir, output_dir=args.output_dir)
        except ArxivError as e:
            print(f"[{pid}] 失败: {e}")
            failed += 1
            continue
        for f in r["files"]:
            label = f.get("title") or Path(f["path"]).suffix.lstrip(".")
            print(f"[{pid}] {label[:70]}  → {f['path']}  ({f['size_bytes'] // 1024}KB)")
        for fl in r["failures"]:
            print(f"[{pid}] {fl['format']} 失败: {fl['error']}")
            failed += 1
    if failed:
        raise SystemExit(1)
