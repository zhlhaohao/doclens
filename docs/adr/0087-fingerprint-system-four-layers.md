# ADR-0087: 指纹体系四层——schema 版本 / 解析器盐 / 采样模式 / 像素指纹，附移动检测

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地于 2026-07~11，本篇事后记录）
- 关联决议：ADR-0002（PST `:pst5` 盐）、ADR-0005（指纹版本号）、ADR-0009（图像内容指纹）、ADR-0054（ghost `:ghost1` 盐）、ADR-0020（变更检测）

> **为什么补记**：指纹是增量索引的**正确性根基**——指纹算错的后果是「文件变了却漏索引」或
> 「文件没变却全库重建」。现行是四层叠加的体系，0005/0009/0054 各提一角，
> **解析器盐机制**与**移动检测两阶段**从未成篇。

## 决策

### 第 1 层：`INDEX_SCHEMA_VERSION`——全库级失效

`treesearch/config.py:24-34`，当前 `"3"`。注释写明触发条件与后果：

> Bump whenever a change in tree builder, tokenizer, FTS schema, or node_id algorithm
> would invalidate previously-built indexes. The version is folded into every file's
> fingerprint so old `index_meta` entries automatically miss and the file is re-indexed on next run.

版本历史（:28-33）：

| 版本 | 变更 |
|---|---|
| `"1"` | 原始 `(mtime_ns:size)` 指纹 + 顺序 int node_ids |
| `"2"` | 稳定 hash node_ids + 节点级 diff + 每文档原子事务 |
| `"3"` | docx parser 段间发 `\n\n`（预览渲染正确）+ 表格渲染为 GFM markdown |

**代价**：bump 即全库重建——这是「宁可全量重做也不错漏」的取舍。

### 第 2 层：解析器格式盐——只重建单类文件

指纹格式 `v{SCHEMA_VER}:{mode}:{payload}`；盐插在版本号后（`indexer.py:30-41,1305-1328`）：

| 盐 | 用途 | 位置 |
|---|---|---|
| `:pst5` | PST 解析器格式 | `indexer.py:30-41` |
| `:ghost1` | ghost 行登记 | `ghost.py:23-27` |

设计意图（注释）：「不像 `INDEX_SCHEMA_VERSION` 那样连累全库」——
解析器改了输出格式时，只需让该格式的文件指纹失效，其他格式不动。

（历史：`pst2` → `pst5` 的演进无记录，属实现细节。）

### 第 3 层：`stat` / `content` 采样模式

`config.py:122-128`，env `TREESEARCH_FINGERPRINT_MODE`（:40）。

- **默认 `stat`**：`(mtime_ns, size)`——快，但改内容不改 mtime 会漏；
- **`content` 模式**：大文件按**头/中/尾各 64KB 采样**——不读全文件，兼顾大文件性能与内容敏感性。

### 第 4 层：图像像素指纹（内容口径）

`indexer.py:1316-1323` + `parsers/image_metadata.py:320-345`：解码像素后算 md5（`v{VER}:image:`）。
理由见 ADR-0009：`piexif.insert` 会移除 APP0 段导致字节 hash 漂移，
而 vision 结果写回元数据必须不改指纹（否则增量索引死循环）。

### 移动检测：两阶段（指纹精确 → basename+size 启发式）

`_detect_and_apply_moves`（`indexer.py:1344-1457`）：

1. **指纹匹配（精确）**：算指纹后在反向索引里查。content 模式下完美工作；
   stat 模式下只能捕获「移动后 mtime 恰好保留」的罕见情况。
2. **size 启发式（兜底）**：stat 模式下 mtime 会变——
   判据「same basename + same size + old path gone = move」，经 `fts.rename_document` 原地改名。

**为什么需要**：移动/改名不该触发重新解析（费时且会丢 node_id 稳定性）；
两阶段是为了在 stat 模式（默认）下也能保住 rename。

### 确定性 doc_id

`indexer.py:1575-1584`：`{basename}_{md5(relpath)[:8]}`——同一相对路径永远同一 id，
rename 时靠移动检测改 `source_path` 而非换 id。

## 后果

- **四层各管一类失效**：全库级（schema）/ 格式级（盐）/ 模式级（stat vs content）/ 格式特例（图像像素）。
  改动前先问「该 bump 版本还是加盐」——加盐的代价小得多。
- **stat 模式的已知漏检**：改内容不改 mtime 不触发重索引；需要强一致时用 `content` 模式。
- **移动检测在 stat 模式下是启发式**：同名同大小才判 move，误判方向是「漏判为删除+新增」（安全）。
- **`prune` 与 ghost 的关系**：隐式 prune 只删磁盘已不存在的；显式 `prune=True` 收缩到 paths；
  ghost 候选计入范围（ADR-0054）。
- **验证**：`tests/test_change_detection.py`、`tests/test_image_fingerprint_injection.py`、
  `tests/test_pst_parser.py`（`:pst5` 盐）、`tests/test_force_reindex_out_of_scope.py`。
  移动检测的 size 启发式**无专门测试**。
