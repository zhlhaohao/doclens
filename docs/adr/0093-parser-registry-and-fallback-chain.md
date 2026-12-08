# ADR-0093: parser 注册表——按扩展名分派、后注册覆盖、分层降级链

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0013（anydoc 旧格式）、ADR-0002/0005（PST）、ADR-0031（PDF 页表）、ADR-0009（图像元数据）、ADR-0085（vision 占位）

> **为什么补记**：解析器降级链决定「某种格式解析失败时会发生什么」——是静默产出垃圾、
> 还是优雅退到 text 兜底。ADR-0013 只覆盖 anydoc 一支，注册表的分派规则与覆盖顺序从未成篇。

## 决策

### 1. 按**扩展名**分派，后注册覆盖先注册

`treesearch/parsers/registry.py:175-186,243-258,344-346`：

- 分派键是扩展名（**不是** source_type）；
- **后注册覆盖先注册**——因此覆盖顺序表达优先级：
  - `html` 覆盖 `code`（.html 文件归 html parser 而非代码 parser）；
  - `treesitter` 覆盖 regex 版 `code_to_tree`。

### 2. 可选依赖缺失 → 不注册 → indexer 落 text 兜底

`registry.py:293-321` + `indexer.py:864-880`：

- 解析器在函数内惰性 import（`pyproject.toml` 唯一模块级依赖是 `tqdm`，其余全部惰性）；
- `ImportError` → **不注册该 parser**（而非注册后报错）；
- 未命中任何 parser → `indexer.py:1871-1878` 落 `text_to_tree` 兜底。

pyproject 的可选组：`cjk`（jieba）、`parsers`（pdfplumber / PyMuPDF / python-docx / python-pptx / openpyxl）、
`gitignore`（pathspec）、`image` / `convert` / `ast` / `nlp`（见 `treesearch/pyproject.toml:35-88`）。

### 3. 各格式的内部分层降级

| 格式 | 降级链 | 位置 |
|---|---|---|
| 代码 | treesitter → regex `code_to_tree` | `treesitter_parser.py:378-391` |
| Python | `ast` 解析 .py 优先 → `SyntaxError` 回退 regex | `indexer.py:693-699`、`ast_parser.py:24-30` |
| docx | 有标题走结构化 → 无标题退 `text_to_tree` | `docx_parser.py:317-334` |
| html | 结构化 → 无标题退 `text_to_tree` | `registry.py:293-321` |
| JSON | 解析失败 → text | `indexer.py:864-880` |
| PDF 内嵌图 | PyMuPDF 提取 → `fitz` 缺失降级纯文字 | `pdf_parser.py:110-148,397-413` |
| pptx | markitdown（老格式 ppt 走 anydoc） | `registry.py:307-321,373-385` |

### 4. markitdown 与 anydoc 有意共存

`registry.py:307-321,373-385` + `markitdown_parser.py:23`：pptx 走 markitdown；
doc/ppt/xls/rtf/epub 等老格式走 anydoc（ADR-0013）。两者不是替代关系。

### 5. md_table 归一化在 dispatch 汇合点统一做

`indexer.py:1880-1887` + `md_table.py:1-25`（2026-11-09）：
表格归一化**不逐 parser 打补丁**，而在 parser dispatch 的汇合点统一执行。
`md_table.py:129-167`：**永不抛异常**（归一化失败不影响索引）。

### 6. 各 parser 的关键取舍

- **PDF**（`pdf_parser.py:179-243`）：pdfplumber 字号/边缘过滤 + 行距分段；**双栏不处理（已知局限）**；
  标题数不足时 `[PAGE N]` 转标题分页（:308-356）；`page_starts` 页表（ADR-0031），断号页与后一页共享起始行（:62-98）。
- **docx**（:72-149`）：表格直遍历 `w:tr/w:tc` + `gridSpan`（**不用** `table.rows[].cells`，因合并单元格会重复）；
  列表补 `- ` 前缀，有序无序统一。
- **Excel**（`excel_parser.py:76-150`）：标题行探测（行 1 仅 1 格非空且行 2 ≥2）；
  每 sheet 一节点；**只展示前 200 行**。
- **anydoc**（`anydoc_parser.py:74-123,170-177`）：图片从 `assets` 提取全部**追加末尾**（md 不含位置信息）；
  epub DRM 预检。
- **pptx**（`markitdown_parser.py:31-49,105-150,234-256`）：monkey-patch python-pptx `shape_type` 吞 `NotImplementedError`；
  图片按 `<!-- Slide number -->` 或 H1 边界注入，**块数不符则全追加末尾**；pptx 包一层根节点、ppt 不包。
- **PST**（`pst_parser.py`）：每封邮件一个文档、`source_path=<pst>#<entry_id>`、返回 `multi_docs`（ADR-0002）；
  sidecar 优先 `TREESEARCH_PST_EXTRACT` env，否则包内 `_bin/`（:77-95）；
  **sidecar 崩溃但已有邮件 → 返回部分结果**（:702-716，「部分成功优于 0 文档」）；
  附件解析独立线程池 max 2 + 60s 超时（:66-70,135-155，**线程不可杀，权衡不用进程池**）；
  Outlook 头转储邮件可读化重排（:251-342）。
- **图像**（`image_parser.py:18-23`）：扩展名收窄为 **jpg/jpeg/png/webp**（gif/bmp/tiff 不再处理）。

### 7. 图像落盘 store

`image_store.py:60-141`：`images/<sha256(relpath)[:12]>/<seq>.<ext>` + `_meta.json`；
文档内按 blob sha256 去重；`inline_md` 指向宿主 `/api/preview/asset`（:70——引擎内嵌宿主路由，见 ADR-0096）。

## 后果

- **降级是常态路径而非异常路径**：可选依赖缺失、解析失败、无标题结构都会落到 text 兜底——
  索引不会因格式问题中断，但**质量会静默下降**（需看日志）。
- **覆盖顺序是隐式契约**：`html` 覆盖 `code`、`treesitter` 覆盖 regex——
  调整注册顺序会改变解析结果。
- **双栏 PDF 是已知局限**：`pdf_parser.py` 不做双栏识别，双栏文档的段落会交错。
- **PST 部分成功语义**：「部分成功优于 0 文档」——崩溃时已解析的邮件仍入索引。
- **图像扩展名收窄**：gif/bmp/tiff 不再走视觉解析（ADR-0009 提范围，收窄本身无记录）。
- **验证**：`tests/test_anydoc_parser.py`、`test_docx_parser.py`、`test_docx_merged_cells.py`、
  `test_md_table.py`、`test_pdf_page_starts.py`、`test_pst_parser.py`、`test_image_metadata.py`、
  `test_png_support.py`、`test_webp_support.py`、`test_image_extensions_shrunk.py`。
  **parser 注册顺序（覆盖关系）无专门测试**。
