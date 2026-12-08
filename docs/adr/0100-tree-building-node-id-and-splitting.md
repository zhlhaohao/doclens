# ADR-0100: 建树基础——稳定 node_id、大节点拆分、总结生成、thinning

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0087（指纹 schema v2 引入稳定 node_id）、ADR-0019（惰性搜索只载 k 份树）、ADR-0031（PDF 页表）

> **为什么补记**：建树是索引质量的基础——node_id 稳定性、节点拆分粒度、总结长度直接决定
> 检索与预览行为。全部无 ADR（`tree.py` / `tokenizer.py` / `heuristics.py` / `indexer.py` 相关段）。

## 决策

### 1. 稳定 node_id = blake2b(`parent_path/normalized_title#ordinal`)

`treesearch/tree.py:203-259`：

- 输入 = 父路径 + **NFKC 归一 + casefold** 的标题 + 同名序号 `#ordinal`；
- 哈希算法 blake2b。

**为什么稳定**：node_id 跨重建不变 → 宿主的会话引用、书签、预览定位不会因重新索引而失效。
这是 ADR-0087 schema v2 的核心变更（「stable hash node_ids」，替代 v1 的顺序 int id）。

**为什么含 ordinal**：同一父节点下的同名标题（如多个「概述」小节）需要区分。

### 2. Document 构造时一次性建映射

`tree.py:36-56`：构造时一次遍历建立 node / parent / depth 映射，
避免查询时反复扫描（树搜索需要频繁取 parent map，见 ADR-0089）。

### 3. 大节点按段落拆分为 "Part N" 子节点

`treesearch/indexer.py:371-429`：`max_node_chars = 8000`。

- 节点文本超 8000 字符 → 按段落拆成多个 `Part N` 子节点；
- **父节点清空文本**（只留标题）——避免父子重复内容。

### 4. 总结生成：短节点全文 / 长节点头 250 + 尾 100

`indexer.py:99-111`：

- 短节点 → 全文作 summary；
- 长节点 → **头 250 字符 + 尾 100 字符** 拼接。

**为什么头尾而非开头**：文档节点的关键信息常在结尾（结论、表格）——
头尾拼接比纯开头截断保留更多信息。

### 5. thinning 默认关闭

`config.py:81`：`thinning`（节点稀疏化）默认关闭。

### 6. 通用章节识别与根节点降权

`heuristics.py:394-425`：

- 通用章节集合（abstract / introduction / conclusion 等）——检索时降权（ADR-0090 的 0.70 系数）；
- **depth 0 根节点一律降权**（根节点通常是文档标题，信息密度低）。

### 7. 分词器延迟加载

`tokenizer.py:49-69,171-174`：

- jieba / nltk **延迟加载**（首次使用时才 import）；
- stemmer **仅对非 CJK** 生效（中文不做词干提取）。

## 后果

- **node_id 稳定性是跨系统契约**：改动哈希输入（标题归一化规则、路径分隔符）会让所有 node_id 变化
  → 宿主引用失效 + 触发 ADR-0087 的 schema bump（全库重建）。
- **`max_node_chars = 8000` 是拆分粒度**：太小会产生大量碎片节点（检索噪声），
  太大会让单节点内容过长（预览截断、LLM 上下文浪费）。
- **父节点清空文本**：父节点在检索时只能靠标题与 summary 命中——
  这是有意的去重取舍。
- **总结头尾拼接可能不连贯**：中间内容缺失，summary 用于展示时需注意。
- **验证**：`tests/test_lazy_search.py`（载树）、`tests/test_pdf_page_starts.py`、
  `tests/test_md_table.py`。node_id 稳定性与节点拆分**无专门测试**。
