# ADR-0090: 搜索三模式（auto / tree / flat）与树重排的经验系数

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0019（惰性路由）、ADR-0089（评分归一化）、ADR-0012（搜索预设）

> **为什么补记**：「怎么决定走树搜索还是 flat 搜索」是检索质量的核心开关，
> 现行是「source_type 白名单 + 深度 + 比例」三条件判定，系数自称来自 FinanceBench/QASPER 经验。
> ADR-0019 只讲惰性路由（省内存），没讲模式选择。

## 决策

### 1. auto 模式：三条件判定

`treesearch/search.py:318-398`。

**条件 ① `_TREE_BENEFIT` 白名单**（:318-333）——显式映射 source_type → 树搜索是否有意义：

| True（有天然层级） | False（扁平，FTS5 足够） |
|---|---|
| `markdown`（标题层级）、`json`（嵌套键值） | `code`、`text`、`csv`、`pdf`、`doc`、`docx`、`excel`、`html`、`xml`、`jsonl` |

注释逐条给理由，如 `code`：「flat function/class list → FTS5 keyword match suffices」、
`html`：「parsed flat text (headings stripped by parser)」。

**条件 ② 最小深度**（:339-341）：深度 ≤ 1（扁平节点列表）的文档从 BFS walk 得不到收益。

**条件 ③ 比例阈值 `_TREE_RATIO_THRESHOLD = 0.3`**（:335-338）：

> 0.3 means: if ≥30% of docs benefit from tree, use tree for all.
> Rationale: tree mode is a superset of flat — it still returns FTS5 scores for non-hierarchical docs,
> but adds path-based retrieval for the rest.

**三条件合起来防的场景**（注释 :319）：「避免 1 个 md 混 50 个 code 全走 tree」。

### 2. 树模式快速路径：路由与打分合并

`search.py:619-665`：树模式下路由与打分合并为一次 `score_nodes_batch`——注释「saves ~2.5ms/query」。

### 3. flat 模式默认 batch（修 N+1 退化）

`search.py:916-921`：曾只对 `fts_expression` 走 batch，导致 flat 模式 N+1 退化 10 倍。
现行 flat 默认 batch。

### 4. `allowed_doc_ids` 在 SQL 内过滤

`search.py:114-118,149-154`——替代「后过滤 + 候选池膨胀」方案。
注释：「out-of-scope hits cannot crowd out in-scope」（范围外命中不能挤掉范围内命中）。

### 5. 树搜索规模上限与锚点预筛

`tree_searcher.py:232-233,291-300,337-341`：

- 最多走 **20 个文档**；
- 锚点预筛 **3 × anchor_top_k**；
- 锚点按**前 3 级祖先签名**去重（避免同一章节的多个节点重复当锚点）；
- IDF 仅对 **>20 节点且 ≥5 命中文档**计算（:240-246）。

### 6. flat_nodes 七阶段重排（经验系数）

`tree_searcher.py:603-976`，注释自称系数来自 **FinanceBench / QASPER** 评测经验：

| 阶段 | 系数 |
|---|---|
| 通用章节降权（abstract / introduction / …） | **0.70** |
| 叶子节点加权 | **1.08** |
| 父/祖父提升 | — |
| walk 注入 | — |
| top-N 随文档数缩放 | — |

通用章节集合定义在 `heuristics.py:394-425`，**depth 0 根节点一律降权**。

### 7. 结果字符预算：按节点均分，截断而非丢弃

`search.py:861-879`：`max_result_chars` 预算按节点均分——**截断**高分行而不是丢弃，
保证返回行数稳定。

### 8. 懒建索引

`search.py:612-617,1002-1018`：搜索时对未索引文档调 `index_document`（lazy 补录）。

### 9. GrepFilter：rg 可用则行号映射，否则 Python 扫描

`search.py:205-222`：有源文件且 rg 可用 → rg 行号映射到节点；否则 Python 扫描。
**rg 无结果会 fall through 到 native**（不是直接返回空）。

### 10. 语料旁路：grep 与 FTS 组合打分

`search.py:725-739` + `parsers/registry.py:116-135`：
source_type 的 `PREFILTER_ROUTING` 含 `grep` 时，用 `_CombinedScorer(grep, fts)` 组合打分。

## 后果

- **auto 模式是「全有或全无」**：≥30% 文档受益就全走 tree（tree 是 flat 的超集，所以不会更差）。
- **系数是经验值**，来自 FinanceBench/QASPER——换语料类型（如中文长文档）时可能需要重调，
  但**没有参数化入口**（系数硬编码）。
- **树搜索有硬上限（20 文档）**：超大规模语料下树模式只覆盖 top-20 文档，其余靠 flat。
- **验证**：`tests/test_lazy_search.py`、`tests/test_grep_corpus_bypass.py`、
  `tests/test_search_preset_params.py`、`tests/test_search_candidate_pool.py`。
  **auto 模式比例判定与七阶段重排系数无专门测试**。
