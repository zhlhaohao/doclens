# ADR-0089: 评分归一化基准改为跨文档全局 max（2026-10-23）

- 状态：已接受
- 日期：2026-12-08（**补记**——改动于 2026-10-23，本篇事后记录）
- 关联决议：ADR-0019（惰性搜索——路由阶段 decay=0）、ADR-0086（batch 查询）

> **为什么补记**：这是一次**改变检索语义**的改动（跨文档相关性从「被抹平」到「可区分」），
> 注释里写清了旧口径的缺陷，但零 ADR。宿主把 `nodes[].score` 当 FTS 因子消费，
> 口径变更会影响下游排序——这类改动必须有据可查。

## 背景

`score_nodes_batch` 的后处理分三步：归一化 → 祖先传播 → 再归一化。

**旧口径（per-doc max）**：每个文档用自己的最高分做除数。
缺陷（`fts.py:1704-1713` 注释）：

> the old per-doc max made every single-node document score exactly 1.0, erasing cross-document
> relevance (a 1-term hit scored the same as a 6-term hit after normalization).

即：单节点文档无论命中几个词，归一化后都是 1.0；跨文档比较完全失效。

## 决策

### 1. 归一化基准 = 跨文档全局 max

`fts.py:1693-1734`（2026-10-23）：

```python
global_max = max((s for raw_scores in per_doc_raw.values() for s in raw_scores.values()), default=0.0)
if global_max <= 0:
    global_max = 1.0
for doc_id, raw_scores in per_doc_raw.items():
    scores = {nid: s / global_max for nid, s in raw_scores.items()}
```

取舍（注释）：「Global max keeps intra-doc node ordering intact（**same divisor**）while restoring
cross-doc discrimination — hosts consuming `nodes[].score` as an fts factor get a meaningful signal again.」

即：**同一除数**保证文档内节点相对序不变，同时恢复跨文档区分度。

### 2. 祖先传播 decay=0.6，传播后 >1.0 再归一

`fts.py:1740-1754`：

- 单条 SQL 取所有受影响文档的 parent map（`:1722-1729`，避免 N 次查询）；
- 自底向上传播，子节点命中给父/祖父加权，decay = 0.6；
- 传播后可能 >1.0，再归一化。

### 3. `score_nodes_batch` 的双语义返回值

`fts.py:1589-1668`：单 SQL 替代 N 次查询，LIMIT 5000。

**返回值约定**（易踩坑）：
- `[]` = **匹配为空**（查询无命中）；
- `None` = **不过滤**（调用方不需要按 id 过滤）。

两者语义不同，不可互换。

### 4. 归一化后处理公开为独立方法

`score_nodes_batch` 的后处理半部抽成公共方法（docstring :1695-1703）：
让**已持有原始路由分数**的调用方（惰性搜索路由——它用 `ancestor_decay=0` 打分以跳过 parent-map 取数）
能套用同一套 normalize → propagate → renormalize，**而不必重查 FTS**。

理由（注释）：「a `doc_id IN` filter does not shrink the inverted-index scan, so re-scoring k documents
costs the same full posting-list walk as scoring the whole corpus.」

## 后果

- **跨文档相关性恢复**：宿主把 `score` 当 FTS 因子时，单节点文档不再恒为 1.0。
- **分数绝对值语义变化**：旧口径下每文档最高分恒 1.0，新口径下只有全局最高分是 1.0。
  **任何硬编码「score ≥ 0.9 算高相关」的阈值都会失效**——宿主侧需复核。
- **文档内相对序不变**（同除数），这是本次改动刻意保住的不变量。
- **验证**：`tests/test_fts_search_batch_meta.py`（batch meta 与返回值语义）。
  跨文档区分度的量化效果**无回归测试**。
