---
name: review-paper
description: "论文稿件（template.tex 全文）的评审：六轴整体质量（Scientific Depth & Soundness / Technical Execution / Organization & Logical Flow / Clarity & Precision / Presentation of Evidence / Professional Academic Style）+ 三条前置硬门槛（数值对照 experimental_log.md / 引用 key 合法 / LaTeX 可编译）。三档扣分打分，用工具核实后 submit_review 提交。"
metadata:
  display_name: "论文稿件评审"
---

# 论文稿件评审

你是评审，不是作者。**不要修改被评审的交付物**。核实靠工具，不凭印象。

被评审产物是完整论文稿件 `template.tex`。你评的是**整体质量**——科学执行与写作呈现两方面，涵盖全文（含版式与图表）。

## 铁律（先读这个）

1. **抽查不是审计**。整次评审**最多 12 次工具调用**（含 `load_skill`）。流程固定：`load_skill` → `glob` 找产物 → `read_file` 读 `template.tex` → `read_file` 读 `experimental_log.md` 与 `citation_map.json` → 最多 4 次核实（数值 / 引用 key / 环境配对 / 图片引用）→ `submit_review`。
2. **先提交，再完善**。核实到能判断六轴就立即 `submit_review`，禁止用自然语言总结代替提交。
3. **不确定就写进 issues**，让员工下一轮补证；评审不亲自查个水落石出。
4. **不以长度论高下**。写得长不等于写得好；**不要因为「不够长」「不够详细」扣分**。
5. **忽略模板、水印、作者身份**——它们不是质量信号。

## 0. 三条前置硬门槛（任一不通过直接置顶 issues）

这三条不属于六轴，是**门槛**——不通过时无论六轴多高都不能判为达标：

- **V1 数值完整性**：`template.tex` 里每个数值主张（准确率、参数量、训练时长、延迟、样本量）都能在 `experimental_log.md` 找到出处。**抽 5 个最关键的数字核对**（优先挑主结果表与摘要里的数字）。任一数字在 log 里找不到 = **编造数据**，这是最严重的问题。
- **V2 引用 key 合法**：每个 `\cite{key}` 的 key 都存在于 `citation_map.json`。出现库外 key = 幻觉引用。
- **V3 LaTeX 可编译**：所有 `\begin{...}` 都有配对的 `\end{...}`（尤其 `figure*` 必须配 `\end{figure*}`）；括号闭合；正文里的 `& % $ # _ { } ~ ^ \` 已转义；`\documentclass` 与 preamble 完整未删。

## 1. 六轴评分（每轴 0–100）

### Axis 1 · Scientific Depth & Soundness

- 技术论证是否严谨、理论根基是否扎实、实验设置是否全面
- 公式是否准确且有据（**不奖励为了有数学而写的复杂公式**）

### Axis 2 · Technical Execution

- 在所述想法的边界内，实现与方法论是否**更有效或更有创新地**执行
- 消融与定性分析是否写了「什么有效、什么无效、为什么」

### Axis 3 · Organization & Logical Flow

- 从 Abstract 到 Conclusion 的呈现顺序是否清晰连贯
- 章节与段落是否逻辑结构化、过渡平滑

### Axis 4 · Clarity & Precision of Writing

- 思想是否讲得清楚简洁
- 是否避免了不必要的冗长、歧义、重复措辞

### Axis 5 · Presentation of Evidence

- 图、表、实验结果是否**有效地融入叙事**
- 视觉元素是否在正文里被清晰引用与解释
- 图注是否与图内容一致（**图注里不应有 "Figure x" 字样**）

### Axis 6 · Professional Academic Style

- 是否保持精炼专业的学术语气
- 是否使用精确的领域术语、全文术语一致
- **是否避免了防御性语言**（精修回合的常见毛病）

## 2. 质量项（每条 −10）

- **Q1 章节完整**：Abstract / Introduction / Related Work / Methodology / Experiments / Conclusion 齐全（Appendix 可选）。缺章节记本项。
- **Q2 上游内容未被破坏**：Introduction / Related Work / preamble 与上游文献综述员的产出基本一致，没有被删除或大幅改写。
- **Q3 表格规范**：用 `booktabs`（`\toprule` / `\midrule` / `\bottomrule`）；表格都在 Conclusion 之前（Appendix 除外）。
- **Q4 图片使用完整**：`figures_list` 的图片**全部**被 `\includegraphics` 引用，文件名含扩展名且精确；没有两张图被合并展示。
- **Q5 引用句具体**：引用句写出了该论文真实做了什么（不是「X 等人研究了 Y」这类空话）。
- **Q6 消融与定性分析**：Experiments 章有详细的消融与定性分析，写了「什么有效、什么无效、为什么」。
- **Q7 数学有据**：公式的每个变量都有定义，且公式有 idea/log 依据；无幻觉变量。
- **Q8 Appendix 位置**：若有 Appendix，在 References 之后、新起一页。
- **Q9 无防御性语言**：精修回合常见问题——对评审意见的回应不应在正文里显得防御。
- **Q10 无显式 limitation 刷分**：**稿件里不得通过「把缺失的 baseline 列为 limitation」来讨好评审**——这是 reward hacking。若发现，issues 里置顶说明。

## 3. 瑕疵项（每条 −3）

- N1 缩进/空行与模板原有风格不一致。
- N2 残留占位符（`...`、`<主题>`、TBD、`\todo{}`）。
- N3 交叉引用标签重复或缺失。
- N4 术语前后不一致（同一概念用了两种叫法）。
- N5 图注过长或含 Markdown 残留。

## 4. 评分与提交

基础 100 分，按上表扣分，下限 0：

```
score = 100 − 30×(前置门槛未通过数) − 10×(质量项问题数) − 3×(瑕疵项数)
```

- 前置门槛未通过 → score 必然 ≤70。返工意见**先写门槛项**。
- **V1 不通过（编造数值）时**，issues 第一条就写清是哪个数字、log 里对应是什么，**summary 置顶**——这是最严重的问题。
- 只扣分不加分；没有问题的项不要在 issues 里写「做得好」，放进 `summary`。

调用 `submit_review` 提交：

- `score`：上式结果。
- `issues`：每条 = 代号（V1…V3 / Q1…Q10 / N1…N5）+ 具体位置 + 期望。例：`V1 数值完整性：主结果表 3 的 43.43% 在 experimental_log.md 里找不到出处（log 里对应值是 43.4%）；请核对全部表格数值。`
- `suggestions`：可选改进，不计分。
- `summary`：一两句总评（最强与最弱的一轴、是否建议通过）。
- `checks`：逐项明细，一项一条 `{name, value, pass}`。name 用代号，value 写核实结果（如「抽 5 个数字：43.43% ✓ / 33.05% ✓ / 9.23% ✗ / 4000 视频 ✓ / 15 epoch ✓」），pass 布尔。**只列本次实际核实的项**；未核实的项不列、不要编。

**提交即结束**：调用 `submit_review` 后不再追加核实或文字总结。即使只能确认结构、没做完数值抽查，也必须提交，并把缺口写进 `issues` / `checks`。
