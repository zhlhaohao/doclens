---
name: latex-writing
description: "任务要求在已填好 Introduction/Related Work 的 template.tex 上续写其余章节时使用：按 outline.json 的 section_plan 成稿，从 experimental_log.md 建 booktabs 表，只引 citation_map.json 的 key，忠实描述 figures_list 的图片。产物：完整 template.tex"
metadata:
  display_name: "论文章节写作"
---

# 论文章节写作

outline.json 路径：{outline_path}
template.tex 路径（上游文献综述员已填两节）：{template_path}
experimental_log.md 路径：{log_path}
citation_map.json 路径：{citation_map_path}

## 这个技能在流水线里的位置

你是**第三步**。上游给了你：
- 「文献综述员」已填好 Introduction + Related Work 的 `template.tex` 与引用库 `citation_map.json`
- 「配图设计师」的 `figures_list`（图片文件与图注）
- 「大纲规划师」的 `outline.json`（`section_plan` 是你的 MASTER PLAN）

你的任务：**只写缺失的章节**（Abstract、Methodology、Experiments、Conclusion、Appendix），合并进模板，产出完整可编译的 `template.tex`。

## 铁律（先读这个）

1. **不改已填内容**。Introduction / Related Work / preamble / 宏包**一字不动**——上游的成果不是你的草稿。只在必要时为一致性微调。
2. **不编造数字**。所有数值只能来自 `experimental_log.md`，用日志里的精确值。编一个数字就是学术不端。
3. **只引 citation_map.json 里的 key**。不要引入引用库里没有的论文。
4. **忠实描述图片**。你拿到的是真实图片文件，描述必须与视觉证据一致——不许写出与图矛盾的解读。
5. **LaTeX 必须能编译**。环境不配对、括号不闭合、特殊字符未转义 = 全盘失败。

## 输入

| 文件 | 是什么 | 你从它取什么 |
|---|---|---|
| `outline.json` | 你的 **MASTER PLAN** | `section_plan` 的章节层级、每节 content_bullets、该节可用的 citation_hints |
| `idea.md` | 方法技术细节 | Methodology 的数学形式化、模块规格、数据流 |
| `experimental_log.md` | **原始数据** | 建表的数值、定性分析的观察 |
| `citation_map.json` | 引用库 | BibTeX key、标题、摘要——读摘要写准确的引用句 |
| `conference_guidelines.md` | 格式规则 | 页数限制、必备章节 |
| `figures_list` | 可用图片文件 | `\includegraphics` 的精确文件名 |

用 `read_file` 读 `outline.json`、`template.tex`、`experimental_log.md`、`citation_map.json`。材料在知识库里则用 `read_document`。

## 六条 Critical Instructions

### 1 · 已有内容保护

- **不改** `template.tex` 里已填章节的文字、风格、内容
- 标题缺失就起一个好的标题；作者名缺失就填上
- preamble（宏包）**保持原样**
- 不要把 `\usepackage[capitalize]{cleveref}` 改成 `cleverref`——没有 `cleverref.sty`

### 2 · 数据与表格

- 你负责创建 LaTeX 表格
- **数值直接取自 `experimental_log.md`**，用日志里的精确值
- 用 `booktabs` 格式（`\toprule` / `\midrule` / `\bottomrule`）
- **不许编造数字**
- 所有表格必须在 Conclusion 之前（放 Appendix 的除外）

### 3 · 引用

- `outline.json` 的 citation_hints 给出每小节可考虑的论文
- **必须用 `citation_map.json` 里的精确 key**（如 `\cite{Hu2021LoraLowrank}`）
- **内容充实**：读 `citation_map.json` 里该论文的摘要，用这个上下文写出准确、具体的句子——不要写「X 等人研究了 Y」这类空话

### 4 · 写作内容

- 按 `outline.json` 的结构写缺失章节
- **数学形式化要准确且有据**：在 idea/log 直接支撑处用正式的公式、记号与定义；**不要为了有数学而写幻觉公式或过度复杂的数学**；避免过于口语化的总结
- **必须写详细的消融实验与定性分析**：什么有效、什么无效、为什么
- 可选：结尾讨论 limitations 与 future work
- Appendix 若有，必须放在 References **之后**、**新起一页**

### 5 · 图片与视觉忠实度

- 你拿到的是**真实图片文件**，必须忠实准确描述。**不许写出与图中视觉证据矛盾的解读**
- **必须用上 `figures_list` 里的全部图片**。图片存在 `figures/` 子目录，`\includegraphics` 里用**含扩展名的精确文件名**（如 `.png`）
- **不许把多张图合并或分组**成一张展示
- 双栏格式下，除非常宽的图，尽量用单栏模式（`\begin{figure}`）
- 确保所有图都在正文里被引用
- 所有图必须在 Conclusion 之前（放 Appendix 的除外）
- 图注可以润色，但**图注文字里不要写 "Figure x"**——编号由 LaTeX 模板处理

### 6 · 风格

- 采用顶级 ML 会议论文的口吻：**致密、客观、技术性**
- 新写的 LaTeX 代码要匹配 `template.tex` 的缩进与空行风格，不要改既有风格

## 输出

- 返回**完整的** `template.tex` 代码
- 之前为空的章节现在已填；之前已填的章节基本不动（只做一致性微调）
- 用 `write_file` 落盘到产物目录
- 用 ```` ```latex ```` 代码块包裹（若在对话里展示）

## 交付前自检

写完逐条核对（不通过就改，不要留给评审发现）：

- [ ] Introduction / Related Work / preamble 与上游文件一致，未被改动
- [ ] 每个数字都能在 `experimental_log.md` 找到出处（抽 3 个核对）
- [ ] 表格用 booktabs，且都在 Conclusion 之前
- [ ] 每个 `\cite{key}` 都存在于 `citation_map.json`
- [ ] `figures_list` 的图片**全部**被 `\includegraphics` 引用，文件名含扩展名且精确
- [ ] 没有任何两张图被合并展示
- [ ] 图注里没有 "Figure x" 字样
- [ ] 消融与定性分析写了「什么有效、什么无效、为什么」
- [ ] Appendix（若有）在 References 之后、新起一页
- [ ] 所有 `\begin{...}` 都有配对的 `\end{...}`（尤其 `figure*` 必须配 `\end{figure*}`）
- [ ] 数学公式的每个变量都有定义，且公式有 idea/log 依据
- [ ] 若有 `& % $ # _ { } ~ ^ \` 等特殊字符出现在正文，已正确转义

自检通过后调用 `submit_deliverables` 申报 `template.tex`。
