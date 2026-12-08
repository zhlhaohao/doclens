# Conference Guidelines

本文件是论文写作的格式与内容规范。写作 agent 必须遵守；评审按此核查。

## 目标会议

**主投**：NeurIPS 2026（双栏、10pt、letterpaper）
**备投**：ICML 2027、ACL 2027

若改投其他会议，需重新核对页数限制与必备章节。

## 格式要求

| 项 | 要求 |
|---|---|
| 版式 | 双栏（`twocolumn`）、10pt、letterpaper |
| 页边距 | 1in |
| 正文页数上限 | **9 页**（不含 references 与 appendix） |
| 附录 | 不限页数，必须在 References 之后、新起一页 |
| 参考文献 | `references.bib` + BibTeX，key 必须精确一致 |
| 引用命令 | `\cite{}`，用 `cleveref` 的 `\cref{}` 做交叉引用 |
| 表格 | 统一 `booktabs`（`\toprule` / `\midrule` / `\bottomrule`），不用竖线 |
| 图片 | 优先单栏 `figure`，仅超宽图用 `figure*`；全部在 Conclusion 之前（Appendix 除外） |
| 公式 | 编号公式用 `equation`，变量必须定义 |

## 必备章节（缺一不可）

1. Abstract（150–250 词）
2. Introduction
3. Related Work
4. Task Formulation（或 Method 开头）
5. Design / Method
6. Experiments
7. Limitations
8. Conclusion
9. Ethics Statement
10. References
11. Appendix（可选，但在 References 之后）

## 研究截止日期

**2026-06-30**

- 截止日之后发表的论文只能作为 concurrent work 讨论，**不得**当作要打败的 prior baseline。
- 不得引用截止日之后的论文作为方法依据。

## 引用规范

- **只引经核实的论文**。每条引用必须先通过 Semantic Scholar 核实（标题 Levenshtein 距离比 > 70、有可检索摘要、早于研究截止日、有唯一 paperId）。
- 正文每个 `\cite{key}` 必须在 `references.bib` 中存在。
- 引用库条数的 **90% 以上**要被正文实际引用。
- 不得凭记忆写引用——记忆里的作者与标题会张冠李戴。
- 不知道确切作者时，用检索格式而非猜测。

## 内容纪律（本论文特有，最高优先级）

### 事实来源

1. **所有数值只能来自 `experimental_log.md`**，用日志里的精确值，不得编造、推算或估算。
2. 日志第 4 节「未验证的假设」列出的 6 条，**不得作为结论陈述**，只能在 Limitations 里说明未验证。
3. 日志第 5 节「实验设计的诚实边界」明确列出可主张与不可主张的范围，写作时严格遵守：
   - **可主张**：已实现并通过 164 个回归测试；四类任务在真实模型上跑通并有分数与 token 记录；三个负面结果有实测观测与对策。
   - **不可主张**：各组件的边际贡献（无消融）；与外部系统的优劣（无对比）；跨领域性能一致（无横向评测）；未交卷率、刷分率等比率指标（无统计）。
4. 数字的出处必须可追溯：本次实测的（164 passed）与历史文档记录的（97/97/97/90/90、721 万 token）要区分开，Reproduction 附录里写明。

### 写作要求

- Abstract 与 Conclusion **不得**引入正文未论证的主张。
- Introduction 的 gap 必须有日志第 3 节的实测观测支撑（评审做成审计、承认局限刷分、检索量盲区、返工烧七倍预算）。
- Related Work 的每个 methodology cluster 必须写出「簇内 SOTA → 有文献记载的局限 → 我们的桥接」三段，不得逐篇罗列。
- **不得声称打败任何未在 `experimental_log.md` 中显式评测过的系统**——本文没有与任何外部系统对比。
- Limitations 每条都要有具体后果与补救方向，不得写成空泛的「未来工作」。

### 术语一致性

全文统一使用以下译名/术语，不得混用：

| 中文 | 英文 |
|---|---|
| 数字员工 | digital employee |
| 派活 | dispatch |
| 产物目录 | artifact directory |
| 工作回合 | work turn |
| 评审回合 | review turn |
| 返工 | rework |
| 宿主度量 | host-side measurement |
| 封顶 | capping |
| 强制交卷 | required terminal tool submission |
| 写入边界 | write boundary |
| 结局 | outcome |
| 先做后评 | work-first |
| 先评后做 | review-first |

### 禁止事项

- 不得使用绝对化表述（「最」「第一」「完全」「彻底」「唯一」）——本文无对比实验，无法支撑此类主张。
- 不得在正文里写「我们首次」这类新颖性断言，除非 Related Work 有充分文献支撑。
- 不得把 Limitations 写成「把缺失的 baseline 列为局限」式的刷分——这是本文明确反对的 reward hacking 行为。
- 不得匿名性泄露：作者名、机构、致谢、代码仓库 URL 一律不写（双盲评审）。

## 风格

- 顶级 ML 会议论文口吻：**致密、客观、技术性**。
- 避免口语化总结与防御性语言。
- 公式的每个变量都要定义；不得为了有数学而写无依据的复杂公式。
- 消融实验与定性分析（若补齐后有）必须写「什么有效、什么无效、为什么」。

## 提交前自检清单

- [ ] 正文 ≤ 9 页（不含 references 与 appendix）
- [ ] 必备章节齐全
- [ ] 所有数字都能在 `experimental_log.md` 找到出处（抽 5 个核对）
- [ ] 日志第 4 节的 6 条未验证假设没有出现在 Abstract / Introduction / Conclusion 的主张中
- [ ] 每个 `\cite{key}` 在 `references.bib` 中存在，且经过核实
- [ ] 引用库利用率 ≥ 90%
- [ ] 没有 cutoff（2026-06-30）之后的论文被当作 prior baseline
- [ ] 没有声称打败未在日志中评测过的系统
- [ ] 没有绝对化表述与「首次」类断言
- [ ] Limitations 每条有具体后果
- [ ] 术语全文一致
- [ ] 匿名性完整（无作者、机构、仓库 URL）
- [ ] 所有 `\begin{...}` 配对 `\end{...}`
- [ ] 表格用 booktabs 且在 Conclusion 之前
- [ ] 图片全部被正文引用，图注不含 "Figure x"
