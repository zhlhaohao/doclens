---
name: paper-outline
description: "任务要求把论文写前材料（想法 + 实验日志 + 模板 + 会议指南）转成论文写作大纲时使用：产出 outline.json 契约，含绘图计划、文献检索策略、章节写作计划三部分。产物：outline.json"
metadata:
  display_name: "论文大纲规划"
---

# 论文大纲规划

研究截止日期：{cutoff_date}
输入材料路径：{materials}

## 这个技能在流水线里的位置

你是**第一步**。你的产物 `outline.json` 是下游三个执行者（配图、文献综述、章节写作）各自领取任务的**契约**——他们只执行契约里属于自己的那部分，**不重新解读原始材料**。

**规划错则全链路错**。你的 JSON 里少一个 citation_hint，下游就少引一篇该引的论文；methodology cluster 划分得不对，Related Work 就写不出「凸显 gap」的结构。所以宁可多花推理时间，不要草率产出。

## 铁律

1. **不要孤立分析输入**。每一步都必须跨四份材料综合——`section_plan` 的骨架取自 `template.tex` 的 `\section` 命令，`plotting_plan` 的证据取自 `experimental_log.md`，`intro_related_work_plan` 的 gap 必须与 log 里的数据集/评测对齐。
2. **不写论文正文**。你只产出规划与检索指令，不写 Introduction、不写 Method、不写结论。写正文是下游的事。
3. **不猜作者**。citation_hints 的格式只有两种（见 Directive 3），猜作者等于制造幻觉引用。
4. **三条护栏不许越界**（见「三条护栏」节）：不指示搜 cutoff 之后的论文；不指示搜 log 之外的新竞争者；gap 与 claim 不得超出 log 里的数据集与评测范围。
5. **产物是单个 JSON 文件**，文件名固定 `outline.json`，写到产物目录。不产出别的文件。

## 输入

| 文件 | 是什么 | 你从它取什么 |
|---|---|---|
| `idea.md` | 方法、核心贡献、理论框架（**不含实验结果**） | 方法模块、数学形式化、核心贡献 → `section_plan`；方法组件间关系 → `plotting_plan` 的 diagram |
| `experimental_log.md` | 原始数据点、消融、指标、baselines、数据集 | 数值证据 → `plotting_plan` 的 plot；baselines/数据集/指标 → citation_hints；评测范围 → gap 的边界 |
| `template.tex` | 目标结构 | `\section` / `\subsection` 命令 → `section_plan` 的骨架 |
| `conference_guidelines.md` | 格式规则、页数限制、必备章节 | 必备章节是否齐全、页数预算 |

输入可能是产物目录里的文件，也可能是主会话在任务里给的绝对路径——按任务原话定位。用 `read_file` 读；材料在知识库里则用 `read_document`。

## Directive 1 · 绘图计划（`plotting_plan`）

综合 `experimental_log.md` 与 `idea.md`，找出**最能证明假设的证据**，决定哪些图是必需的（如收敛曲线、定性视觉对比）。

每张图一个对象，字段与取值**严格枚举**：

| 字段 | 取值 | 说明 |
|---|---|---|
| `figure_id` | 语义化标识 | 如 `fig_framework_overview`、`fig_ablation_parameter_sensitivity`。**不得含 "Figure" 一词** |
| `title` | 图标题 | 人类可读，不含编号 |
| `plot_type` | 只能是 `"plot"` 或 `"diagram"` | `plot` = 数据图（有坐标轴）；`diagram` = 概念示意图（模块与逻辑关系）。若为 `plot`，在 `objective` 里写明具体图表类型（如 Radar Chart） |
| `data_source` | 只能是 `"idea.md"`、`"experimental_log.md"`、`"both"` | 这张图的数据从哪来 |
| `objective` | 自由文本 | 这张图要证明什么；`plot` 须写明图表类型 |
| `aspect_ratio` | 只能是 `"1:1"` `"1:4"` `"2:3"` `"3:2"` `"3:4"` `"4:1"` `"4:3"` `"4:5"` `"5:4"` `"9:16"` `"16:9"` `"21:9"` | 十一个值之一，不得自创 |

**两个图种都要规划**（若材料支持）：
- `diagram` —— 方法框架图。`data_source` 通常是 `idea.md`。
- `plot` —— 从 log 数值生成的统计图。`data_source` 通常是 `experimental_log.md`。

log 里有几张表、几组消融，就该有对应的 plot；不要把多组数据塞进一张图，也不要为凑数造图。

## Directive 2 · 文献检索策略（`intro_related_work_plan`）

**给下游文献综述执行者的检索任务书 + 论点骨架**。你产出的是「找什么」和「要论证什么」，不是论文正文，也不是论文清单——真正的检索与核实由下游做。

### 防止引用重叠

严格分开两节的检索范围，让下游搜**不同层级**的文献：

| | Introduction | Related Work |
|---|---|---|
| 层级 | 宏观语境 | 微观技术对比 |
| 找什么 | 奠基论文、综述 | 近期 SOTA baselines、benchmark |
| 目标量 | 10–20 篇 | 30–50 篇 |
| 组织方式 | 3–5 条 search_directions | 2–4 个 methodology cluster |

### Introduction 策略（宏观）

- **假设**：定义 `hook_hypothesis`（宽泛语境）与 `problem_gap_hypothesis`（待验证的问题缺口）。
- **检索方向**：给 3–5 条具体查询，用于找：① 确立问题现实影响或紧迫性的论文；② 该主题的好综述/评论；③ 3–5 篇确立该子领域的奠基论文。

### Related Work 策略（微观）

把领域划分成 **2–4 个 methodology cluster**——它们必须与我们的方法**直接竞争或构成先验**。每个簇定义五要素：

1. **`methodology_cluster`**（簇名）：技术类别，如 "Discrete Tokenization & Transformers"。
2. **`sota_investigation_mission`**（SOTA 调查指令）：告诉下游在这一簇里找什么。要具体到可执行，如「找出 2024–2025 的 SOTA 自回归模型，确定它们的最大稳定生成长度」。
3. **`limitation_hypothesis`**（局限假设）：这簇方法的**疑似失效点**，依据 `idea.md` 推断。这是**假设**，不是断言——要由下游检索文献来证实或推翻。
4. **`limitation_search_queries`**（局限检索查询）：高度具体、窄的查询，专门用于找**记录了这些局限**的论文。这是让综述从「描述性罗列」变成「分析性论证」的关键杠杆——只搜 SOTA 会写成「A 做了 X，B 做了 Y」，搜局限才能写出「它们都受限于 Z，我们用 W 解决」。
5. **`bridge_to_our_method`**（桥接）：**我们的方法如何解决这个具体局限**。这是 Related Work 定位的核心句。

每簇还带 `subsection_title`（如 `2.1 Autoregressive Video Generation`）。

### 完整结构

```json
"intro_related_work_plan": {
  "introduction_strategy": {
    "hook_hypothesis": "...",
    "problem_gap_hypothesis": "...",
    "search_directions": ["...", "...", "..."]
  },
  "related_work_strategy": {
    "overview": "一句话说明要调查哪几个范式、为了论证什么",
    "subsections": [
      {
        "subsection_title": "2.1 ...",
        "methodology_cluster": "...",
        "sota_investigation_mission": "...",
        "limitation_hypothesis": "...",
        "limitation_search_queries": ["...", "..."],
        "bridge_to_our_method": "..."
      }
    ]
  }
}
```

## Directive 3 · 章节写作计划（`section_plan`）

把剩余章节（Abstract、Methodology、Experiments、Conclusion、Appendix）规划成详细结构。

### 结构层级

**建了 X.1 就必须有 X.2**——不许留孤儿小节。某节不需要细分就整个不建子节。

### 内容具体性

每条 content_bullet 必须**指明源材料**。

- ✗ 避免：「描述模型」
- ✓ 要求：「用 `idea.md` 的 Eq.3 形式化 Temporal-Aware Attention 机制」

### 穷尽式 citation_hints

为**所有外部依赖**提供定向引用提示，每条指向**单篇、明确**的规范论文。

**必须穷尽**：对提到的**每一个**数据集、优化器、指标、基础架构/模型，都要显式建一条 citation_hint——**无论它多常见、多显然**（AdamW、ResNet、ImageNet、CLIP、Transformer、LLaMA、GPT、LLaVA 都算）。判断标准只有一条：**它出现在 `experimental_log.md` 或 `idea.md` 里，就必须有 hint**。

四类必覆盖：
1. 所有被对比的 baseline 方法
2. 所有评测用的数据集
3. 所有用到的标准指标
4. 所有基础算法、架构（如 ResNet、Transformer）、基础模型（LLM、VLM、Diffusion）、优化器（如 AdamW）、以及构建于其上的框架

### 引用格式与反幻觉规则

只有两种合法格式：

- **知道确切作者与标题** → `"Author (Exact Paper Title)"`，如 `"Vaswani et al. (Attention Is All You Need)"`
- **不知道确切作者** → `"research paper or technical report introducing '[Exact Model/Dataset/Metric Name]'"`，如 `"research paper or technical report introducing 'AdamW optimizer'"`

**绝不猜作者**。不确定就走第二种格式——猜错作者会污染下游的引用核实。

### 科学深度与数学严谨

为严谨的数学形式化（损失函数、核心算法、理论证明）**显式规划子节**。但必须严格基于 `idea.md` 与 `experimental_log.md`——**不许指示下游写幻觉变量或无支撑的数学**。

### 完整结构

```json
"section_plan": [
  {
    "section_title": "3. Methodology",
    "subsections": [
      {
        "subsection_title": "3.1 ...",
        "content_bullets": ["...", "..."],
        "citation_hints": ["...", "..."]
      }
    ]
  }
]
```

## 三条护栏（越界即返工）

1. **时间线**：不指示搜索 `{cutoff_date}` 之后发表的论文。
2. **不造竞争者**：不指示搜索 `experimental_log.md` 之外的新「竞争者」去打败。要对比的对象必须已在 log 里被评测过。
3. **不夸大 gap**：problem gap 与 claim 必须**严格对齐 log 里实际存在的数据集与评测**，不得过度宣称泛化性。

## 交付

**唯一产物**：`outline.json`，写到产物目录。

必须是一个**合法 JSON 对象**，恰好三个顶层 key：`plotting_plan`（数组）、`intro_related_work_plan`（对象）、`section_plan`（数组）。不得有第四个 key，不得有 JSON 之外的说明文字。

写完后自检一遍（不通过就改，不要留给评审发现）：

- 三个 key 齐全、JSON 能解析
- `plot_type` / `data_source` / `aspect_ratio` 全部落在枚举内
- `figure_id` 不含 "Figure"
- log 与 idea 里出现的每个数据集 / 指标 / 优化器 / 架构 / baseline 都有 citation_hint
- 没有任何 hint 猜作者
- 没有任何检索指令指向 cutoff 之后
- 没有任何检索指令指向 log 之外的竞争者
- 有 X.1 的地方都有 X.2

用 `write_file` 落盘后调用 `submit_deliverables` 申报 `outline.json`。
