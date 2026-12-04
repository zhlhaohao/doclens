"""arXiv 论文搜索与下载模块（2026-12-04 决议）。

搜索走 arXiv 官方 API、下载走 markxiv.org（LaTeX→pandoc→Markdown）的
doclens 内置封装，三件套共享同一核心客户端（单一真相源）：

- ``client``：核心——arXiv API 搜索（Atom 解析）+ markxiv Markdown 下载落盘
- ``server``：MCP stdio server 壳（GUI 内置注册，``mcp__arxiv__search/download/download_many``）
- ``cli``：``doclens arxiv search|download`` 子命令（skill/脚本直调入口）

**无需 API key**（两个上游均免注册），故内置注册无条件挂载。
不进 dist-workspace、不单独发版。
"""
