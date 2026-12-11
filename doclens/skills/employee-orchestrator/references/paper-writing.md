# 论文写作场景指导

> 附件（`references/paper-writing.md`）。用户要「把写前材料写成论文」「让多个员工协作完成论文写作」时，
> 按本附件的编排要点执行。
>
> **为什么本附件存在**：四段式 DAG 的阶段划分、入参自检、失败处置属于**领域知识**，
> 不该写进 `employee-orchestrator` 的通用编排纪律（编排层必须保持中立）。
> 本附件把这条流水线的编排契约完整给出。

## 场景识别

用户意图命中以下任一即用本附件：

- 把写前材料（想法 + 实验日志）写成论文
- 让员工协作完成论文写作 / 分工写论文
- 论文的 Introduction / Related Work / 配图 / 精修

## 流水线形态

```
① 串行  大纲规划师   → outline.json（下游三方的契约）
② 并行  文献综述员   → citation_map.json + references.bib + 已填两节的 template.tex
        配图设计师   → figures/ + 图注
③ 串行  论文执笔人   → 完整 template.tex（续写其余章节）
④ 串行  论文执笔人   → 修订稿 + worklog.json（精修，可选）
```

**为什么不能压进一个员工**：② 的两路互不依赖可并行，而员工之间无法协作——
`dispatch_employee` 对员工是禁用工具，递归派活被宿主 fail-closed 拦截。
并行只能由你在主会话发起多个派活。

**为什么 ① 必须独立成步**：`outline.json` 是下游三个执行者各自领取任务的契约，
**规划错则全链路错**。它要跨四份材料综合、划分方法论簇、产出穷尽式引用提示，
是重推理任务，且值得单独评审。

## 入参（开跑前必须先落实）

**不要写死任何路径**。派活前从用户处确认或自行探测，缺失则先问：

| 入参 | 说明 | 怎么定 |
|---|---|---|
| `{materials_dir}` | 四份写前材料所在目录 | 用户指定；或按知识库相对路径探测 |
| `idea.md` | 方法、核心贡献、理论框架（**不含实验结果**） | `{materials_dir}/idea.md` |
| `experimental_log.md` | 原始数值与观察（**下游唯一数值真相源**） | `{materials_dir}/experimental_log.md` |
| `template.tex` | 目标结构（`\section` 骨架） | `{materials_dir}/template.tex` |
| `conference_guidelines.md` | 格式、页数、必备章节、研究截止日 | `{materials_dir}/conference_guidelines.md` |
| `{cutoff_date}` | 研究截止日 `YYYY-MM-DD` 或 `YYYY-MM` | 从 guidelines 读；未写则问用户 |

### 开跑前自检（不通过就先报告，不要盲派）

1. 四份材料都存在且非空——用 `glob` 或 `read_file` 确认。
2. `idea.md` **不含实验结果**（含则材料违反基准纪律，产物会自相矛盾）。
3. `experimental_log.md` 是唯一真相源——与 `idea.md` 的 claim 冲突时**以 log 为准**，并在 task 里注明。
4. `template.tex` 有 `\section` 骨架，`conference_guidelines.md` 有页数与必备章节。
5. **单次上下文别过大**：`experimental_log.md` 若超 40 KB，考虑先压缩（删元指令与重复表述，
   保留全部数值表）——实测 40 KB 级单轮输入会让部分模型长时间无响应。

## 编排要点

### 产物路径必须显式传绝对路径

每次派活的产物目录互相独立（`员工产物/<员工>/<日期>-<slug>/`），员工的写入被宿主
硬限制在自己的产物目录内——**上游产物不会自动出现在下游目录**。

路径从 `dispatch_employee` 返回的 `artifact_dir` 或 `get_assignment` 的 `deliverables[]` 取，
写进 task 让下游用 `read_file` 读（读不受写入边界限制）。

### 每步核验后再进下一步

`get_assignment` 确认 `outcome=passed` 才进下一阶段。① 未达标**不要往下走**——
契约错则全链路错。

### 可数要求：提取并向用户确认，传 `requirements`

宿主只按你传入的 `requirements` 度量，不读 task 文本。下面三张表合起来是一件事：
**用口头禅表提取 → 对照「不是要求」剔除 → 按确认纪律问用户 → 传 `requirements`**。
论文流水线的关键约束：**只有产 Markdown / 可计数格式的派活才能带字数与章节数要求**——
本流水线产物多为 `.json` / `.tex` / `.bib`，宿主**不可计数**（见下文）。

#### 论文口头禅对照表

| 用户说 | kind | tier | min | max | unit | 备注 |
|---|---|---|---|---|---|---|
| 正文不少于 / 至少 N 字、N 字以上 | `length` | strict | N | — | 省略 | 仅当该步产物是可计数格式 |
| 控制在 N 字以内 / 不超过 N 字 | `length` | strict | — | N | 省略 | |
| N words、N 词 | `length` | strict | N | — | `words` | 英文投稿按词数 |
| N 字左右 | `length` | flex | N | — | 省略 | |
| 正文分 N 节、至少 N 个章节 | `sections` | strict | N | — | 省略 | 同上，仅可计数格式 |
| 至少 N 张图 / 配 N 张配图 / 画 N 个示意图 | `figures` | strict | N | — | 省略 | 配图设计师的派活；同时触发出图规则 |
| 不超过 N 张图 | `figures` | strict | — | N | 省略 | |
| 至少 N 张表 | — | — | — | — | — | **宿主不度量表格数**；写进 task 交给评审技能 |
| 下载至少 N 篇论文 | `sources` | strict | N | — | `arxiv` | 仅在用户明确要求检索量时 |
| 引用 N 篇参考文献 | — | — | — | — | — | **不度量**（产物是 `.bib`）；见下 |

#### 论文场景里这些不是要求（均为历次真机误判）

| 用户说 / 任务书里出现 | 为什么不是 | 怎么处理 |
|---|---|---|
| 「引用库规模以 20–30 篇为准」「参考文献 10–15 篇」 | **范围描述**，且是引用库规模不是检索量 | 不提取；交给评审技能按 `review_criteria` 核验 |
| 「见 §2.7」「第 3 章」「2.7 节」「Section 4」「the 3rd section」 | **位置引用 / 编号** | 不提取 |
| 「Section 1字不改」「Figure 2词说明」 | 英文标识符紧邻的数字 | 不提取 |
| 「template.tex 已填两节」「写 Introduction 与 Related Work 两节」 | **描述既有产物的状态** | 不提取 |
| 「plotting_plan 共 13 张图」「已有 6 张图」 | 描述既有计划 | 不提取 |
| 「正文估算约 5.0 万字符」「预计 8000 字」 | 估算陈述 | 归 flex，不当硬下限 |
| 「系统包含 3 个模块」「日志第 4 节的 6 条假设」 | 描述对象 / 位置引用 | 不提取 |
| 「实验要做 3 组消融」「跑 5 个基线」 | 实验设计，不是产物数量 | 不提取 |
| 会议页数限制（「8 页」「12 页」） | 页数不是字数，宿主不度量页 | 不提取；写进 task，由评审技能对照 guidelines 核验 |

#### 确认纪律（论文）

1. **先看这一步的产物格式**。`.json` / `.tex` / `.bib` 产物的派活（本流水线的四个阶段都是）`requirements=[]`，
   不必为可数要求逐条确认——提了也度量不了，只会封顶返工。**但派活本身仍要用户同意**：
   每个阶段派发前，把「这一步派给谁、做什么、用哪些上游产物」复述给用户，确认后再调用（SKILL.md 第三步；
   四个阶段可在开跑前**一次性**取得同意，见下方「多步流程的同意」）。
2. 产物是可计数格式且用户提了要求时才确认：**一次最多问 2 个问题**（工具硬上限），每问最多 4 个选项，
   **每轮只确认 2 条**，一条要求一个问题，展示「原话 → 我的理解」，
   选项 `对` / `方向反了`（上限 ↔ 下限）/ `这不是要求，删掉` / Other；附上用户原话。多于 2 条分多轮。
3. **英文稿要问清按字还是按词**：`N words` → `unit=words`；「N 字」→ `unit=chars`。两者不互相折算。
4. **宿主不度量的要明说**：页数、表格数、参考文献条数、消融/基线组数**不走宿主度量**，由评审技能对照
   `conference_guidelines.md` 与 `review_criteria` 核验。用户以为提了就会被强制执行时，纠正这个预期。
5. **「引用库 N 篇」与「检索 N 篇」分开**：前者是范围描述不提取；用户明确要求检索量时才建
   `sources/unit=arxiv`，并说明只算 arXiv 下载与核实、搜索不算。

##### 反复确认，直到用户明确认可

提问后本回合即结束，用户的下一条消息才是回答——**收到答复后不要直接派活**：

```
收到用户答复
  → 按答复更新清单（改数值 / 换方向 / 增删条目 / 字 ↔ 词）
  → 把更新后的完整清单再复述一遍
  → 用户还有修改、或答复含糊？
       是 → 再问一轮（只问变了的部分 + 一句「其余不变」）
       否 → 用户明确认可清单后，按 SKILL.md 第三步发出派活卡、取得同意，才调用 dispatch_employee
```

- **轮数不设上限**。每轮复述完整清单，避免改了后面、忘了前面。
- **答复引出的新可数要求同样要确认**（如「对了，正文别超过 6000 字」），不要因为已经确认过一轮就直接采纳。
- **用户说「按会议要求来」时**：页数与格式是评审技能对照 guidelines 核验的，不进 `requirements`；
  把这一点复述给用户，并确认他认可「不走宿主度量」。
- 用户明确说「就这样」「可以了」才算认可清单；**沉默、转移话题、只回答了一部分都不算**。
- **认可清单 ≠ 同意派活**：还要把「派给谁、做什么、可数要求、产物」复述一遍，用户说「确认派活」才调用。
- 确认后的清单原样传入 `requirements`，并用规范写法写进 task。

##### 多步流程的同意

四个阶段串并行、共 5 次派活，**不必每一步都单独问**——否则用户要答 5 次。做法：

- **开跑前一次问全**：把四段流水线整体写进**派活卡的正文**（哪些员工、各做什么、顺序、可数要求为空的原因），
  仍只占 1 个问题；用户同意后，**按这个已同意的流程依次派发**，不在每一步再问。
- **偏离已同意的流程时必须重新问**：换员工、改任务内容、增加或删掉一个阶段、某步未达标后要重派——
  这些都不在原来的同意范围内。
- ② 的两路并行：已在开跑前的同意里，可以同一轮发出。

### 任务书不要写「检索至少 N 份」，也不要把它放进 requirements

文献综述员的引用库规模是**目的**，检索量是手段。任务书同时写两者会冲突：
2026-12-08 真机因此被宿主度量封顶 4 轮耗尽 776,826 token。
按本附件的 ② 模板写「引用库 20–30 篇」即可；「引用库规模以 20–30 篇为准」是范围描述，
**不是可数要求**——不要列入 `requirements`。

### 不要对 `.json` / `.tex` / `.bib` 产物的派活提字数与章节数

本流水线的产物多为**结构化文件**：`outline.json`、`citation_map.json`、`references.bib`、`template.tex`。
宿主度量的可计数扩展名是 `.md` / `.txt` / `.rst` 与 `.docx` / `.pdf` / `.html` / `.pptx`
——**`.json` / `.tex` / `.bib` 不在其中**，会被标记「不可计数」直接跳过。

若 `requirements` 对这类产物提「至少 N 个节」「不少于 N 字」，宿主会基于空数据判未达标，
把分数封顶到阈值−1，而**员工无法通过修改产物满足**（文件根本不被读）。
用户提了这类要求时，按上面的确认纪律说明「此产物格式无法由宿主度量」，建议改为评审技能核验的格式要求。

2026-12-08 真机：大纲规划师产出 `outline.json`，任务书被写入「至少 4 个节」，
宿主 `headings` 为空 → 判未达标 → 评审 94 分封顶到 84 → 返工且无法满足。

**正确写法**：对结构化产物只提**格式与字段完整性**要求（三个顶层 key 齐全、
枚举字段取值合法、citation_hints 穷尽）——这些由评审技能按 `review_criteria` 核实，
不走宿主度量。**四个阶段的派活（含论文执笔人，产物是 `template.tex`）一律 `requirements=[]`**，
除非某一步另产出 Markdown 稿。

### 配图数量要可控

`plotting_plan` 若超过 9 张图，配图回合的工具调用会超上限（单图约 5–8 次调用）。
任务书里写「**优先完成前 6 张**」，未完成的如实写进说明 Markdown 的「遗留问题」，
**不要为了凑数画内容重复的图，不要伪造已完成的图**。

## 各阶段 task 合同模板

下文 `{materials_dir}` / `{cutoff_date}` / `<① 的产物路径>` 都替换成**绝对路径**。

**四个阶段的 `dispatch_employee` 一律传 `requirements=[]`**：产物是 `outline.json` /
`citation_map.json` / `references.bib` / `template.tex` / 图片目录，宿主对这些格式**不可计数**
（见上「不要对 `.json` / `.tex` / `.bib` 产物的派活提字数与章节数」）。用户若提了正文字数、
章节数、页数、引用条数，在确认卡片里说明「这些由评审技能对照 guidelines 核验，不走宿主度量」，
不要列进 `requirements`。配图设计师的派活是唯一例外：产物含说明 Markdown，但图数以
`plotting_plan` 为准，**同样不提 `figures` 要求**——未画完的图按「遗留问题」交代，不靠封顶。

### ① 大纲规划师（串行）

```
dispatch_employee(
  employee_id=<大纲规划师 id>,
  request_id="paper-outline-1",
  requirements=[],
  task="""把以下写前材料转成论文写作大纲，产出 outline.json。

**重要：逐个读取文件。每轮只发起一个工具调用，不要在同一轮同时发起多个 read_file。**

输入材料（绝对路径）：
- idea.md：{materials_dir}/idea.md
- experimental_log.md：{materials_dir}/experimental_log.md
- template.tex：{materials_dir}/template.tex
- conference_guidelines.md：{materials_dir}/conference_guidelines.md

研究截止日期：{cutoff_date}

产物：outline.json，写到你的产物目录。必须是合法 JSON 对象，恰好三个顶层 key：
plotting_plan、intro_related_work_plan、section_plan。

要求：citation_hints 穷尽——experimental_log.md 与 idea.md 里出现的每个数据集、指标、
优化器、基础架构、baseline 都要有 hint。

**只提格式与字段完整性要求**——产物是 JSON，宿主度量不读 .json 文件；
字数与章节数由评审技能按 review_criteria 核验，不走宿主度量。"""
)
```

**核验要点**：取 `deliverables[]` 里 `outline.json` 的绝对路径，后续每个 task 都要传。
确认三 key 齐全、citation_hints 覆盖了材料里的外部依赖。

### ② 文献综述员 ∥ 配图设计师（并行）

**同一轮发两个 `dispatch_employee`**，两个 `wait_assignment` 也可在同一轮并行调用。

文献综述员：

```
task="""按 outline.json 的 intro_related_work_plan 为论文写 Introduction 与 Related Work 两节。

**重要：每轮只发起一个工具调用，逐个读取文件。**

输入（绝对路径）：
- outline.json：<① 的产物路径>
- idea.md：{materials_dir}/idea.md
- experimental_log.md：{materials_dir}/experimental_log.md
- template.tex：{materials_dir}/template.tex

研究截止日期：{cutoff_date}

产物：citation_map.json + references.bib + template.tex（已填两节，其余部分与原模板一致）。

要求：用 mcp__arxiv__verify 核实候选论文（标题匹配度 > 70、有摘要、早于截止日、有 arXiv ID）；
正文每个 \cite{key} 必须存在于 citation_map.json；引用库条数的 90% 以上要被正文实际引用。
**引用库规模以 20–30 篇为准**——检索量是手段、引用库是目的，任务书不要再写「检索至少 N 份」。"""
```

配图设计师：

```
task="""按 outline.json 的 plotting_plan 为论文生成配图。

**重要：每轮只发起一个工具调用，逐个读取文件。**

输入（绝对路径）：
- outline.json：<① 的产物路径>
- idea.md：{materials_dir}/idea.md
- experimental_log.md：{materials_dir}/experimental_log.md

产物：图片文件放 figures/，加配套说明 Markdown。

要求：plot_type=diagram 的走方法示意图路线，plot_type=plot 的走 matplotlib 数据图表路线；
图上数字必须与 experimental_log.md 一致。

**数量与优先级**：按 plotting_plan 的顺序出图，**优先完成前 6 张**（若 plan 有 11 张，全画会超
工具轮上限——单图约 5–8 次调用，11 张约 66 次 > 上限）。未完成的图**如实写进说明 Markdown 的
「遗留问题」**，写明哪些没画及原因；**不要为了凑数画内容重复的图，不要伪造已完成的图**。"""
```

**核验要点**：文献综述员要拿到引用库条数与实际被引数的比例（≥90%）；配图设计师要核对
**实际出图数 vs 计划数**，差额必须在说明 Markdown 里有交代。

### ③ 论文执笔人 · 续写（串行）

```
task="""在上游已填好 Introduction/Related Work 的模板上续写其余章节。

输入（绝对路径）：
- outline.json：<① 的产物路径>
- template.tex：<② 文献综述员的产物路径，已填两节>
- citation_map.json：<② 的产物路径>
- idea.md：{materials_dir}/idea.md
- experimental_log.md：{materials_dir}/experimental_log.md
- figures_list：<② 配图设计师的图片文件清单与图注>

产物：完整可编译的 template.tex。

要求：不改已填的 Introduction / Related Work / preamble；所有数值只能来自 experimental_log.md，
用 booktabs 建表；只引 citation_map.json 里的 key；用上 figures_list 的全部图片且不合并。"""
```

**核验要点**：抽 2–3 个表格数字对照 `experimental_log.md`；确认 `\cite{}` 的 key 都在引用库里；
确认图片全部被引用。

### ④ 论文执笔人 · 精修（串行，可选）

③ 达标后，若用户要更高质量或已跑过一轮评审，再派一次精修：

```
task="""按评审反馈精修稿件。

输入（绝对路径）：
- template.tex：<③ 的产物路径>
- experimental_log.md：{materials_dir}/experimental_log.md
- citation_map.json：<② 的产物路径>

产物：修订后的 template.tex + worklog.json（含 score_gate 字段记录分数门控判断）。

要求：答案融进正文不写回复信；评审要新实验/新 baseline 而日志里没有的直接忽略；
绝不显式写 limitation；每轮改稿前备份，分数下降就回滚并终止。"""
```

**核验要点**：读 `worklog.json` 的 `score_gate`——`accepted: false` 说明员工已回滚，交付的应是上一版。

## 失败处置

| 情形 | 处置 |
|---|---|
| ① 未达标 | **不要往下走**。看评审 issues 决定重派（换新 `request_id`）还是报告用户补材料 |
| ② 一路达标一路未达标 | 可让 ③ 用达标那路的产物继续，但**必须披露**未达标那一路（如配图未达标 → 论文缺图） |
| ② 两路都未达标 | 停下报告，不要硬推 ③ |
| ③ 未达标 | 看是数值 / 引用 / 编译哪类问题，重派一次（换 `request_id`，task 写明上次产物与失败原因） |
| ④ 分数下降 | 员工应已回滚到 ③ 的版本；核对 `worklog.json` 的 `score_gate.accepted` |

## 交付清单

最终回答要列出：各员工的结局与分数、`outline.json` / `citation_map.json` /
`references.bib` / `template.tex` / 图片目录的绝对路径、以及任何未达标项
（如「配图 11 张中只完成 6 张」「引用池利用率 87% 未达 90%」）。

**不要把未达标的稿件当最终成果交付**——只有 `outcome=passed` 是完整达标。

## 前提

四个员工须已部署且技能就绪。调 `list_employees` 确认可用状态：员工缺失或配置错误
（模型预设缺失、内部技能缺失）时，**先报告缺口，不要用单个员工硬跑全流程**。
