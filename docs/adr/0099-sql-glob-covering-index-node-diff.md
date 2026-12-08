# ADR-0099: SQL 层面的三处刻意选择——GLOB 索引、覆盖索引、节点级增量 diff

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0019（惰性搜索）、ADR-0020（流式变更检测）、ADR-0086（连接与锁）、ADR-0087（指纹）

> **为什么补记**：这三处都是「踩过性能坑才这样写」的选择，注释里带着实测数字。
> 零 ADR 意味着重构时极易被改回「看起来更自然」的写法（LIKE / COUNT(*) / 整文档重建），
> 直接造成 0.5s 级退化或增量索引失效。

## 决策

### 1. 目录下子项查询用 GLOB 而非 LIKE（走 BINARY 索引）

`treesearch/fts.py:74-81,1997-2004`。

`_glob_escape`（:74-81）注释：

> Only `[` and `]` need escaping（`*`/`?` cannot appear in real paths on the platforms we index）.
> Escaped brackets keep the GLOB pattern **case-sensitive AND index-friendly**（see `indexed_children_of`）.

**为什么不用 LIKE**（:1997-2004 注释）：「LIKE 的 NOCASE 让 planner 放弃索引，每次 0.5s 全表扫」。

即：LIKE 的大小写不敏感语义会破坏索引使用；GLOB 的 BINARY 排序规则天然走索引。
代价是 GLOB **大小写敏感**——路径匹配必须精确。

### 2. 覆盖索引让 COUNT 从 0.5s → 2ms

`fts.py:654-660,2726-2732`：

- 建覆盖索引 `(node_count)`；
- 统计用**单次 `COUNT FILTER`**（一趟扫描多个条件），而非多次 COUNT。

**效果**：节点统计从 0.5s 降到 2ms（注释实测）。

### 3. `has_documents()` 用 EXISTS 而非 COUNT(*)

`fts.py:1943-1950`（ADR-0019 §5 已记录）：存在性判断不需要数全表。

### 4. 节点级增量 diff + 文档级 fast-path

`fts.py:870-919,1011`：

- **文档级 fast-path**：structure hash 相同即整文档跳过（指纹已匹配时无需逐节点比较）；
- **节点级增量**：只写 added / changed 节点，**targeted delete** 而非整文档清空重建。

**为什么关键**（:1011 注释）：「avoids FTS written but fingerprint missing → next run rebuilds」——
即：整文档清空重建若中途失败，会出现「FTS 已写但指纹未更新」的中间态，
下一轮会把该文档当新文件重建（浪费一轮 + 可能丢 node_id 稳定性）。

### 5. 每次索引结束 `wal_checkpoint(TRUNCATE)`

`fts.py:2756-2767`：防止 WAL 文件涨到多 GB。

### 6. 流式原语（ADR-0020）

`fts.py:2562-2612`：

- `iter_index_meta`：**键集分页**（keyset pagination，不用 OFFSET）；
- `filter_known_source_paths`：批 500 探测。

配合 `pathutil.py` 的 `iter_resolve_paths` / `_iter_walk_directory`，
让宿主的变更检测可以流式消费（ADR-0020），避免全量载入内存。

## 后果

- **GLOB 的大小写敏感是行为约束**：Windows 路径大小写不敏感但 GLOB 匹配敏感——
  调用方需保证路径规范化一致。
- **节点级 diff 的正确性依赖原子事务**：每文档一个事务（ADR-0087 §版本历史 v2），
  失败回滚不留中间态。
- **覆盖索引占额外空间**：`(node_count)` 索引换取 250 倍 COUNT 加速——值得。
- **验证**：`tests/test_fts_concurrent_connection.py`、`tests/test_fts_search_batch_meta.py`、
  `tests/test_change_detection.py`、`tests/test_index_chunking.py`。
  GLOB vs LIKE 的性能回归**无测试**（靠注释里的实测数字维系）。
