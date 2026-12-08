---
name: paper-writing-pipeline
description: 用户要把写前材料（想法 + 实验日志 + 模板 + 会议指南）写成可投稿论文、或要求多个数字员工协作完成论文写作时使用：定义论文写作的四段式流水线（大纲 → 并行[文献 ∥ 配图] → 续写 → 精修）、各阶段产物交接与 task 合同模板、失败处置。需与 employee-orchestrator 同用。
---

# 论文写作流水线

本技能是**领域层**：论文写作这条流水线的阶段划分、产物交接、task 合同。
**编排的通用纪律（选人、串并行、等待、核验、交接、路径传递）见 `employee-orchestrator`，本技能只补领域知识。**

## 为什么不能压进一个员工

论文的五步里，**绘图与文献检索是并行的**（互不依赖），而数字员工之间**无法协作**——`dispatch_employee` 对员工是禁用工具，递归派活被宿主 fail-closed 拦截。所以并行只能由主会话发起多个派活实现。

## 流水线形态

```
① 串行  大纲规划师   → outline.json（下游三方的契约）
② 并行  文献综述员   → citation_map.json + references.bib + 已填 Intro/Related Work 的 template.tex
        配图设计师   → figures/ + 图注
③ 串行  论文执笔人   → 完整 template.tex（续写其余章节）
④ 串行  论文执笔人   → 修订稿 + worklog.json（Rebuttal via Revision）
```

| 阶段 | 为什么串/并行 |
|---|---|
| ① 独立成步 | `outline.json` 是下游三个执行者各自领取任务的契约，**规划错则全链路错**。它要跨四份材料综合、划分方法论簇、产出穷尽式引用提示，是重推理任务，且值得单独评审 |
| ② 并行 | 绘图只读 log 与 idea，文献检索只读 outline 与 log，**互不依赖** |
| ③④ 串行 | 执笔需要文献综述员的引用库与已填两节、以及配图设计师的图片文件 |

④ 是可选的：③ 达标后若用户要更高质量，再派一轮精修。

## 阶段 ① · 大纲规划师（串行）

```
dispatch_employee(
  employee_id=<大纲规划师 id>,
  request_id="paper-outline-1",
  task="""把以下写前材料转成论文写作大纲，产出 outline.json。

输入材料（绝对路径）：
- idea.md：<路径>
- experimental_log.md：<路径>
- template.tex：<路径>
- conference_guidelines.md：<路径>

研究截止日期：<YYYY-MM-DD，按目标会议投稿截止对齐；CVPR 2025 → 2024-11，ICLR 2025 → 2024-10>

产物：outline.json，写到你的产物目录。必须是合法 JSON 对象，恰好三个顶层 key：plotting_plan、intro_related_work_plan、section_plan。

要求：citation_hints 穷尽——experimental_log.md 与 idea.md 里出现的每个数据集、指标、优化器、基础架构、baseline 都要有 hint。"""
)
```

**核验要点**：取 `deliverables[]` 里 `outline.json` 的绝对路径，后续每个 task 都要传。确认三 key 齐全、citation_hints 覆盖了材料里的外部依赖。

## 阶段 ② · 文献综述员 ∥ 配图设计师（并行）

**同一轮发两个 `dispatch_employee`**，两个 `wait_assignment` 也可在同一轮并行调用。

文献综述员：

```
task="""按 outline.json 的 intro_related_work_plan 为论文写 Introduction 与 Related Work 两节。

输入（绝对路径）：
- outline.json：<① 的产物路径>
- idea.md：<路径>
- experimental_log.md：<路径>
- template.tex：<路径>

研究截止日期：<YYYY-MM-DD>

产物：citation_map.json + references.bib + template.tex（已填两节，其余部分与原模板一致）。

要求：只引经 Semantic Scholar 核实的论文（标题匹配度 > 70、有摘要、早于截止日、有 paperId）；正文每个 \\cite{key} 必须存在于 citation_map.json；引用库条数的 90% 以上要被正文实际引用。"""
```

配图设计师：

```
task="""按 outline.json 的 plotting_plan 为论文生成配图。

输入（绝对路径）：
- outline.json：<① 的产物路径>
- idea.md：<路径>
- experimental_log.md：<路径>

产物：图片文件放 figures/，加配套说明 Markdown。

要求：plotting_plan 里每条记录都要出图；plot_type=diagram 的走方法示意图路线，plot_type=plot 的走 matplotlib 数据图表路线；图上数字必须与 experimental_log.md 一致。"""
```

**核验要点**：文献综述员要拿到引用库条数与实际被引数的比例（≥90%）；配图设计师要核对出图数量与 `plotting_plan` 记录数一致。

## 阶段 ③ · 论文执笔人 · 续写（串行）

```
task="""在上游已填好 Introduction/Related Work 的模板上续写其余章节。

输入（绝对路径）：
- outline.json：<① 的产物路径>
- template.tex：<② 文献综述员的产物路径，已填两节>
- citation_map.json：<② 的产物路径>
- idea.md：<路径>
- experimental_log.md：<路径>
- figures_list：<② 配图设计师的图片文件清单与图注>

产物：完整可编译的 template.tex。

要求：不改已填的 Introduction / Related Work / preamble；所有数值只能来自 experimental_log.md，用 booktabs 建表；只引 citation_map.json 里的 key；用上 figures_list 的全部图片且不合并。"""
```

**核验要点**：抽 2–3 个表格数字对照 `experimental_log.md`；确认 `\cite{}` 的 key 都在引用库里；确认图片全部被引用。

## 阶段 ④ · 论文执笔人 · 精修（串行，可选）

```
task="""按评审反馈精修稿件。

输入（绝对路径）：
- template.tex：<③ 的产物路径>
- experimental_log.md：<路径>
- citation_map.json：<② 的产物路径>

产物：修订后的 template.tex + worklog.json（含 score_gate 字段记录分数门控判断）。

要求：答案融进正文不写回复信；评审要新实验/新 baseline 而日志里没有的直接忽略；绝不显式写 limitation；每轮改稿前备份，分数下降就回滚并终止。"""
```

**核验要点**：读 `worklog.json` 的 `score_gate`——`accepted: false` 说明员工已回滚，交付的应是上一版。

## 失败处置

| 情形 | 处置 |
|---|---|
| ① 未达标 | **不要往下走**。契约错则全链路错。看评审 issues 决定重派（换新 `request_id`）还是报告用户补材料 |
| ② 一路达标一路未达标 | 可以让 ③ 用达标那路的产物继续，但**必须披露**未达标那一路（如配图未达标 → 论文缺图） |
| ② 两路都未达标 | 停下报告，不要硬推 ③ |
| ③ 未达标 | 看是数值 / 引用 / 编译哪类问题，重派一次（换 `request_id`，task 写明上次产物与失败原因） |
| ④ 分数下降 | 员工应已回滚到 ③ 的版本；核对 `worklog.json` 的 `score_gate.accepted` |

## 交付清单

最终回答要列出：四个员工各自的结局与分数、`outline.json` / `citation_map.json` / `references.bib` / `template.tex` / 图片目录的绝对路径、以及任何未达标项（如「配图 3 张中 1 张未通过审图」「引用池利用率 87% 未达 90%」）。

**不要把未达标的稿件当最终成果交付**——只有 `outcome=passed` 是完整达标。

## 流水线的前提

本流水线假定四个员工已部署且技能就绪（大纲规划师 / 文献综述员 / 配图设计师 / 论文执笔人）。调 `list_employees` 确认可用状态：员工缺失或配置错误（模型预设缺失、内部技能缺失）时，先报告缺口，不要用单个员工硬跑全流程。
