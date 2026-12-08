# ADR-0095: 检索语义口径——查询分类、OR 拼接、短语加权、CJK 预分词

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0019（惰性搜索）、ADR-0089（评分归一化）、ADR-0090（搜索三模式）

> **为什么补记**：这些是**检索语义的核心口径**——查询词怎么拼、命中怎么加权、中文怎么分词。
> 全部无 ADR。改动任一条都会显著改变召回与排序，属高风险区。

## 决策

### 1. 查询分类三路

`treesearch/search.py:30-65`：

| 查询形态 | 路由 |
|---|---|
| `auth*`（尾缀通配） | FTS5 **前缀**查询 |
| `*auth*`（两端通配） | **regex contains** |
| 其余 | 普通 FTS5 查询 |

### 2. 查询词默认 **OR** 拼接（非 AND）

`treesearch/fts.py:1119-1120`。

**含义**：多词查询默认「任一命中即召回」——召回优先于精确。
AND 语义需要调用方显式构造。

### 3. 多词查询额外跑一次短语匹配，命中节点分数 ×1.5

`fts.py:1154-1176,1248`：

- 多词查询在 OR 召回之外，**额外跑一次短语（phrase）匹配**；
- 短语命中的节点分数 **× 1.5**。

即：OR 保证召回，短语加权保证精确——两全而非二选一。

### 4. CJK 预分词（jieba）后以空格存入

`fts.py:351-368,538-553`：

- **仅在检测到 CJK 时**用 jieba 分词（注释：「Only uses jieba segmentation when CJK detected」）；
- 分词结果以空格分隔存入 FTS 列；
- 英文交给 FTS5 `unicode61 remove_diacritics 2` tokenizer。

`tokenizer.py:49-69,171-174`：jieba / nltk **延迟加载**；stemmer **仅对非 CJK** 生效。

`cjk_tokenizer` 默认 `auto`（= jieba）。

### 5. FTS5 不可用 → 同列普通表 + LIKE 降级

`fts.py:256-276,554-570`：运行时探测 FTS5 可用性；不可用则建同结构普通表，走 LIKE 查询；
warning 只报一次（避免刷屏）。

### 6. `like_search` 两阶段 + regex 慢路径护栏

`fts.py:57,1361-1525`：

- 两阶段：先查 `nodes.title` / `nodes.summary` → 再查 `structure_json`；
- **regex 慢路径护栏 100k 节点**——注释：「宁可漏配不卡死」（超限则放弃 regex 扫描）；
- REGEXP **大小写不敏感**以对齐 rg 行为。

### 7. 正则路由 = `structure_json LIKE` 单段扫描

`fts.py:1952-1978`——**否决** nodes 两阶段方案。理由（注释）：
「nodes 行数多一个量级…summary 截断会漏正文」。

（与 ADR-0019 §2 一致。）

### 8. FTS5 删除必须先查 rowid 再按 rowid 删

`fts.py:1016-1025,2166-2177`：UNINDEXED 列不能做 `DELETE WHERE`，必须先查 rowid。
**删除文档必须同事务清 `index_meta`**（:2139-2193）——注释标为 CRITICAL：
「without it … silently skip re-indexing」。

## 后果

- **召回优先**：OR 拼接 + 短语加权——多词查询会返回部分匹配的文档（可能不精确但不会漏）。
- **中文检索依赖 jieba**：`cjk` 是可选依赖组，缺失时 CJK 检索质量显著下降
  （`pyproject.toml` 注释明写）。
  **注**：`tokenizer.py:150` 注释称 jieba 是「always available as a required dependency」，
  与 `pyproject.toml:43` 的 `[cjk]` 可选组**不符**（见 ADR-0096）。
- **regex 查询有硬护栏**：超 100k 节点直接放弃——大库上 regex 搜索可能「查不到」而非「查得慢」。
- **FTS5 缺失环境可工作**（LIKE 降级），但性能与排序质量下降。
- **验证**：`tests/test_grep_regex_snippet.py`、`tests/test_lazy_search.py`、
  `tests/test_search_preset_params.py`。OR/短语加权与 CJK 分词**无专门测试**。
