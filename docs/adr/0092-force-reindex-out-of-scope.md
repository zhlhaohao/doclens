# ADR-0092: force 重建必须补齐「扫描范围外但仍索引」的文件

- 状态：已接受
- 日期：2026-12-08（**补记**——修复于 2026-11，本篇事后记录）
- 关联决议：ADR-0087（指纹体系）、ADR-0054（ghost 行）、ADR-0085（vision 占位替换）

> **为什么补记**：这是 force 语义的正确性修复——注释写明旧行为的危害：
> 「force 却报告成功，用户看到的仍是旧内容」。有测试（`test_force_reindex_out_of_scope.py`）
> 但零 ADR，意味着「force = 全量重建」这个直觉假设曾被打破过且可能再犯。

## 背景

force 重建的直觉语义是「忽略指纹，全部重新解析」。但实现上有个陷阱：

索引范围可能随配置变化（如**新增 .gitignore 规则**、改 `allowed_source_types`）。
此时磁盘上有些文件**仍在索引库里**（旧范围索引的），但**不在本次扫描范围内**（被新规则排除）。

如果 force 只重建「本次扫描到的文件」，那些范围外的旧文档会**原样保留**——
于是 force 报告成功，用户看到的仍是旧内容。

## 决策

### force 重建补齐范围外文件，复用旧 doc_id

`treesearch/indexer.py:1620-1629,1740-1784`：

- force 分支额外扫描「不在本次范围内但仍在索引库中」的文件；
- **复用旧 doc_id**（不重新生成）——保住 node_id 稳定性与外部引用（会话、书签、预览 id）。

注释（:1620-1629 附近）点明危害：「force 却报告成功，用户看到的仍是旧内容」。

### 与 prune 的分工

`indexer.py:1586-1690`：

| prune 模式 | 行为 |
|---|---|
| **隐式**（默认） | 只删磁盘上已不存在的文件 |
| **显式 `prune=True`** | 收缩到本次 `paths` 范围 |

ghost 候选计入 prune 范围（ADR-0054）——ghost 行不是「已索引」，但同样受范围收缩影响。

**关键区分**：force 补齐 ≠ prune。force 的语义是「重建全部已有内容」，
prune 的语义是「删除范围外内容」。两者独立：force 不隐含 prune。

### force 清空 failed_files

`indexer.py:1786-1817`：连败 ≥3 次且指纹未变则跳过的文件（`config.py:139` `max_index_fail_count`），
**force 时清空**——force 的语义包含「给失败文件一次新机会」。

### vision 占位替换的 force 语义（ADR-0085）

`index_document(force=True)` 的节点 diff 以「旧节点为空」为前提（全量重建场景），
不会清理占位阶段的旧节点——因此 vision worker 替换占位必须**先 `delete_documents` 再重建**，
且 `delete_documents` 连带删 `index_meta` 指纹须先读出写回（否则下一轮把图像当新文件重新入队 → 死循环）。

## 后果

- **force 的语义被钉死为「重建全部已有内容 + 给失败文件新机会」**，
  不隐含 prune（不删范围外文件）。想要「清掉范围外」必须显式 `prune=True`。
- **补齐用旧 doc_id**：外部系统（会话引用、预览 id、书签）不会因 force 而失效。
- **性能代价**：force 补齐意味着即便本次扫描范围缩小，仍要处理旧范围的存量文件——
  这是正确性代价，不可为性能砍掉。
- **验证**：`tests/test_force_reindex_out_of_scope.py`（范围外文件被补齐）、
  `tests/test_change_detection.py`、`tests/test_index_chunking.py`。
