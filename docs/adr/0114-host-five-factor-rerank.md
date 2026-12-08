# ADR-0114: 宿主五因子重排——候选池 100、fts 因子取文档最大值、降级链

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0089（评分归一化改全局 max）、ADR-0090（搜索三模式）、ADR-0045（搜索结果按文件分组）、ADR-0012（搜索预设）、ADR-0095（查询语义）

> **为什么补记**：搜索链路是**引擎出候选、宿主做重排**的两段式，但宿主这一段
> （五因子、fts 因子取文档最大值、降级链、LIKE/ripgrep 固定分）零 ADR。
> ADR-0089/0090 讲的都是 treesearch 侧。

## 背景

分工（`doclens/scoring_pipeline.py:20-86`、`api/search.py::_do_search`）：

1. **treesearch 出候选池**：按 `top_k_docs`（默认 **100** 文档）路由 + 引擎节点分（ADR-0090）；
2. **宿主对池内节点做五因子字面重排**。

「池满就明说」（AP-47）——候选池有上限，超出部分不会被检索到，前端需知晓。

## 决策

### 1. 五因子（`scoring.py:127-190` 的 `compute_composite_score`）

| 因子 | 含义 | 权重来源 |
|---|---|---|
| `fts` | 引擎 BM25 节点分（**直传，不再 sigmoid**） | 预设（ADR-0012） |
| `title_match` | 标题中匹配的关键词数 / 总关键词数 | 预设 |
| `keyword_coverage` | 命中的关键词数 / 总关键词数 | 预设 |
| `proximity` | 关键词紧密度（`calc_proximity_score`） | 预设 |
| 文档名相关性 | 文档名与查询的相关度 | 预设 |

**fts 分数直传**（:136 注释）：「2026-10-23 前曾 sigmoid 二次压缩，区间 [0.46,1]」——
配合 ADR-0089 的全局 max 归一化，sigmoid 会再次压缩区分度，故移除。

### 2. fts 因子是**文档级最大值**，同文档所有节点共用（反直觉）

`scoring_pipeline.py:69-83` 的 `_build_doc_maps`：

```python
if doc_id not in doc_fts_best or score > doc_fts_best[doc_id]:
    doc_fts_best[doc_id] = score      # 取该文档所有节点的最高分
```

**含义**：一个文档内无论命中哪个节点，fts 因子都是该文档的最高分——
即 fts 因子**不区分文档内的节点**，它只表达「这个文档整体有多相关」；
文档内的节点排序靠 `title_match` / `proximity` / `keyword_coverage` 等字面因子。

**为什么**：fts 分数在文档内已归一化（ADR-0089 用全局 max），节点间差异小；
若按节点取分，会让「文档级相关性」被节点噪声淹没。

### 3. `title_match` 在标题是文件名子串时跳过

`scoring.py:181-190` 附近：若节点标题就是文件名的子串（很多解析器把文件名当根标题），
跳过 `title_match` 因子——**防文件名权重翻倍**（否则文件名命中会同时计入 title_match 与文档名相关性）。

### 4. 降级链与固定分

`scoring_pipeline.py::score_and_rank` / `_fallback_no_fts`：

```
FTS 命中 → 阈值过滤 → 放宽到 ≥1 命中 → LIKE → ripgrep
```

固定分（`api/search.py::_scored_to_group_items`）：

| 阶段 | 分数 |
|---|---|
| LIKE 命中 | **固定 0.5** |
| ripgrep 命中 | **固定 0.0** |

固定分表达「这不是语义相关，只是文本匹配」——让它们排在真实 FTS 命中之后。

### 5. 查询分词丢弃单字 token

`scoring.py:4-11` 的 `tokenize_query`：单字 token 丢弃（中文单字噪声大）。

### 6. 紧密度用「当量词」口径

`scoring.py:56-102`：`_word_distance` 用当量词计算距离（**CJK 每字算 0.5 词**），
让中英文的紧密度可比。2026-10-27 性能改造：一次 lower + 缓存编译正则，O(n+k)
（注释 :102：profile 实测 `_word_distance` 曾占累计耗时 >50%）。

### 7. 搜索与分组都放 `asyncio.to_thread`

`api/search.py`（AP-6）：防止宽查询冻结事件循环。

### 8. `IndexUnavailable` 与空结果区分

`api/search.py`（AP-45）：索引不可用时响应带 `error` 字段，与「搜不到」明确区分。

### 9. 分组分页（ADR-0045 已定，此处补常量）

`api/_grouping.py`（BUG-F7）：分页单位 = 文件；每文件命中行上限 **50**；
单行 **200 字符**以首命中为中心截断；越界 offset 返回空页。

### 10. `_pathutil` 的 path_map 未命中处理（BUG-G1）

`api/_pathutil.py`：path_map 未命中时，若绝对路径在 `search_path` 内则**相对化**
（ripgrep 合成节点没有 path_map 条目）。

## 后果

- **宿主重排只作用于池内 100 文档**：超出部分不会被检索到（AP-47「池满就明说」）。
- **fts 因子不区分文档内节点**：这是刻意取舍——文档内排序靠字面因子。
- **降级链的固定分让语义明确**：LIKE 0.5 / ripgrep 0.0 不会被误认为语义相关。
- **权重来自预设**（ADR-0012）：五因子权重可调，但「fts 取文档最大值」是硬编码逻辑。
- **验证**：`tests/test_web_search_api_matrix.py`、`tests/test_web_search_grouping.py`、
  `tests/test_search_targets.py`、`tests/test_search_candidate_pool.py`、
  `tests/test_search_preset_params.py`、`tests/test_rg_engine_status.py`。
  **降级链的固定分与「fts 取文档最大值」无专门测试**。
