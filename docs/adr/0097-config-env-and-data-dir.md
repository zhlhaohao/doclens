# ADR-0097: 配置面——TREESEARCH_* 环境变量、数据目录产物、发现规则

- 状态：已接受
- 日期：2026-12-08（**补记**——本篇汇总现状）
- 关联决议：ADR-0018（`TREESEARCH_INDEX_CHUNK_SIZE`）、ADR-0087（指纹模式）、ADR-0094（`TREESEARCH_PST_EXTRACT`）、ADR-0098（shadow MD）、ADR-0096（Rust 独有 env）

> **为什么补记**：配置项散落在 `config.py` / 各 parser / Rust 三处，没有单一清单；
> 部分配置**只有 env 口**、部分**完全无 env 口**（硬编码），运维与宿主接入时无据可查。

## 决策

### 1. TREESEARCH_* 环境变量（Python 实读）

| 键 | 用途 | 位置 |
|---|---|---|
| `TREESEARCH_CJK_TOKENIZER` | CJK 分词器（`auto` = jieba） | `config.py:39` |
| `TREESEARCH_FINGERPRINT_MODE` | 指纹模式 `stat` / `content` | `config.py:40` |
| `TREESEARCH_PRUNE` | 隐式 prune 开关 | `config.py:41` |
| `TREESEARCH_ENABLE_SHADOW_MD` | shadow MD 开关（默认 False） | `config.py:42` |
| `TREESEARCH_ALLOWED_SOURCE_TYPES` | 允许索引的 source_type | `config.py:43` |
| `TREESEARCH_MAX_DIR_FILES` | 单目录文件数上限（`0` = 不限） | `config.py:44` |
| `TREESEARCH_INDEX_CHUNK_SIZE` | 分块索引块大小 | `config.py:45` |
| `TREESEARCH_XLSX_MAX_ROWS_PER_SHEET` | Excel 每 sheet 最大行数 | `config.py:183-188` |
| `TREESEARCH_XLSX_MAX_CONSECUTIVE_EMPTY_ROWS` | Excel 连续空行停止阈值（默认 100） | `config.py:183-188` |
| `TREESEARCH_PST_EXTRACT` | PST sidecar 路径（**不在 config.py 清单内**，见 `pst_parser.py:83`） | `pst_parser.py:83` |

**仅 Rust 读、Python 不认**：`TREESEARCH_SEARCH_MODE` / `TREESEARCH_MAX_NODES_PER_DOC` /
`TREESEARCH_TOP_K_DOCS`（`rust/src/config.rs:128-143`）——见 ADR-0096 §三。

**无 env 口（硬编码）**：`max_pst_concurrency`（=1）、`max_index_fail_count`、
`auto_optimize_threshold`、各搜索阈值（树搜索 20 文档上限、锚点 3×、ratio 0.3、decay 0.6 等）。

### 2. 数据目录 `.treesearch/` 产物清单

| 产物 | 用途 | 位置 |
|---|---|---|
| `index.db` + `-wal` / `-shm` | 索引主库 | `fts.py:514-515` |
| `index.db.lock` | 索引咨询锁 | `indexer.py:1164-1250`（ADR-0088） |
| `tokenize.log` | 分词日志 | `indexer.py:1597` |
| `images/<doc_hash>/` | 图像落盘 | `indexer.py:1539-1542` |
| `pst_attachments/<doc_hash>/<entry_id>/` | PST 附件落盘 | `indexer.py:1543-1545` |

**注意**：库自身默认 db 是 `./index.db`（`treesearch.py:61`、`cli.py:60`）——
`.treesearch/` 由**宿主传入**；仅 Rust `ts` CLI 默认写 `.treesearch/`（`rust/src/main.rs:248-251`）。

### 3. 发现规则（pathutil）

- **只读被索引根目录的 `.gitignore`，不向上找父级**（`pathutil.py:76-88`）；
- `.gitignore` 匹配依赖 `pathspec`（可选组 `[gitignore]`，缺失则跳过过滤）；
- **扩展名过滤只作用于目录遍历**，显式文件/glob 不过滤（`pathutil.py:244,285-305`）；
- `max_dir_files` 超限 **raise 而非截断**，`0` = 不限（`pathutil.py:212-217`，ADR-0018）；
- **锁文件永不索引**：`~$*` / `.~lock.*#`（`pathutil.py:27-35`）——
  2026-11-01 审计发现 168 次 `PermissionError`；
- ghost 排除点目录与 gitignore 路径（`pathutil.py:189-203`，ADR-0054）。

### 4. watch.py 与宿主 file_watcher 是双实现、不回合并

`treesearch/watch.py:8-16` 注释明确：

> doclens 侧已修复的可靠性问题（atime 伪事件去重 / 回调异常防护 / reindex …）**未同步**——
> 以通用形态使用时如遇同类问题，参考 `doclens/file_watcher.py`。

**分工**：`treesearch/watch.py` 是引擎自带的通用 watcher；`doclens/file_watcher.py` 是宿主特化版
（知道数据目录 / shadow md / 索引回调）。两者**刻意不合并**（引擎不认宿主概念）。

watch 的关键顺序（`watch.py:229-232`）：**先索引存在文件，再 prune 缺失文件**——
保住 rename 的指纹（否则先 prune 会把改名的文件当删除清掉，ADR-0087 移动检测失效）。

### 5. CLI 面

`treesearch/cli.py`（554 行）：子命令含 `verify` / `watch` 等；
**CLI 默认 `search_mode=tree`（:449），而库默认是 `auto`**（`config.py:108`）——
CLI 用户与 API 用户默认行为不同。

## 后果

- **配置无单一清单**：新增配置需同时看 `config.py` env 段、各 parser 的独立 env、硬编码常量。
- **`TREESEARCH_PST_EXTRACT` 是孤儿**：不在 `config.py` 的 env 清单里，只在 `pst_parser.py:83`。
- **Rust 独有 env 会误导**：设了 `TREESEARCH_SEARCH_MODE` 对 Python 侧无效（ADR-0096）。
- **`.treesearch/` 不是引擎默认**：库默认 `./index.db`，宿主必须显式传路径。
- **`max_dir_files` 超限 raise**：大目录会导致整轮索引失败（而非跳过该目录）——这是刻意选择
  （截断会让索引静默不完整）。
- **验证**：`tests/test_max_dir_files.py`、`tests/test_pathutil_source_type.py`、
  `tests/test_shadow_md_default.py`、`tests/test_change_detection.py`、
  `tests/test_file_watcher_*.py`（宿主侧）。`treesearch/watch.py` 与 `cli.py` **无测试**。
