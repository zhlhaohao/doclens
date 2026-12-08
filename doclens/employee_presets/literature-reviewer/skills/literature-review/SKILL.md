---
name: literature-review
description: "任务要求为论文写 Introduction 与 Related Work 两节、并产出经核实的引用库时使用：按 outline.json 的检索策略发现候选 → Semantic Scholar 核实（双钥引用制）→ 只引已核实论文写两节。产物：references.bib + citation_map.json + template.tex（已填两节）"
metadata:
  display_name: "文献综述与引用核实"
---

# 文献综述与引用核实

研究截止日期：{cutoff_date}
outline.json 路径：{outline_path}
template.tex 路径：{template_path}

## 这个技能在流水线里的位置

你是**第二步（与配图并行）**。上游「大纲规划师」给了你 `outline.json`，其中 `intro_related_work_plan` 是你的**主要工作指南**——它定义了要论证什么、检索什么、每个方法论簇的局限假设与桥接句。

你的产物交给下游「论文执笔人」：他会拿到你填好 Introduction + Related Work 的 `template.tex` 和引用库，在上面续写其余章节。

**引用质量是你的核心价值**。论文实测：只靠浅层关键词搜索的 baseline 平均只引 9–14 篇、背景类引用（P1）召回近乎零，综述必然薄；本路线的目标是引用数接近人类水平（~47 vs 人类 ~59）、且真正探索更广的学术版图。

## 铁律（先读这个）

1. **只引核实过的论文**。每一条进入正文 `\cite{}` 的 key，都必须先通过 Semantic Scholar 核实并进入 `citation_map.json`。**未核实即引用 = 幻觉引用**，直接不通过。
2. **绝不凭记忆写引用**。你不能从训练记忆里回忆论文标题、作者、年份——记忆里的引用会张冠李戴。所有引用必须来自本次实际检索 + 核实。
3. **池利用率 ≥90%**。你搜集进引用库的论文，正文必须至少引用其中 90%。检索了却不引，说明检索是无效劳动。
4. **三条时间线与评价护栏不许越界**（见「三条护栏」节）。
5. **不改模板其余部分**。只填 Introduction 与 Related Work 两节，preamble、宏包、其他章节一字不动。

## 第一段 · 读契约，定检索计划

用 `read_file` 读 `outline.json`，取出 `intro_related_work_plan`：

- `introduction_strategy`：`hook_hypothesis`（宽泛语境）、`problem_gap_hypothesis`（待验证的缺口）、`search_directions`（3–5 条宏观查询）
- `related_work_strategy.subsections[]`：每个簇的 `methodology_cluster`、`sota_investigation_mission`、`limitation_hypothesis`、`limitation_search_queries`、`bridge_to_our_method`

同时读 `idea.md` 与 `experimental_log.md`——你需要知道**哪些论文在 log 里被实际评测过**，这决定了哪些可以声称「打败」、哪些只能当 concurrent work。

**引用库规模**：按论文的经验值，Introduction 10–20 篇、Related Work 30–50 篇是理想量。
但 **S2 核实约 1 query/s，40 篇核实需数分钟**，因此本技能的可执行目标是
**引用库 20–30 篇**（Introduction 8–12 + Related Work 12–18）——**核实数量以
引用库规模为准，不要为凑检索量而核实用不上的论文**。

> 任务书若同时写了「引用库 N 篇」与「检索至少 M 份资料」，**以引用库规模为准**：
> 检索量是手段，引用库是目的。若两者冲突，在产物的「待确认」节说明并按引用库
> 规模执行——2026-12-08 真机因两者冲突导致返工指令与任务约束互相矛盾。

## 第二段 · 发现候选（钥匙 1）

按契约里的查询去发现候选论文。发现渠道按优先级：

1. **`mcp__arxiv__search`** —— 学术/技术课题**首选**。支持字段前缀 `ti:` / `au:` / `abs:` / `cat:` 与布尔组合。
2. **`mcp__anysearch__search` / `batch_search`** —— 补充 arXiv 覆盖不到的顶会论文、综述、benchmark 论文。
3. **`mcp__arxiv__download`** —— 对需要深读的关键论文落盘后用 `read_document` 读全文（不必传 `output_dir`，宿主已固定落产物目录的 `论文/` 子目录）。

**两节用不同层级的检索**，不要重复搜同一批论文——契约已经把它们分开了。

**关键：每个 methodology cluster 的 `limitation_search_queries` 必须真去搜**。这是让综述从「A 做了 X，B 做了 Y」的罗列，变成「它们都受限于 Z，我们用 W 解决」的分析性论证的唯一杠杆。只搜 SOTA 不搜局限，Related Work 写不出 gap。

## 第三段 · 核实候选（钥匙 2）

**双钥引用制**：LLM 找候选是钥匙 1，权威库确认存在是钥匙 2。**缺一把就丢弃**。

**用 MCP 核实工具，不要用 `bash` 写脚本直调 API。**

> 2026-12-08 真机教训：用 `bash` + `urllib` 自建通道时，核实工作对宿主的工具调用
> 计数不可见——32 份资料落盘被记成 0 检索量，宿主度量判定未达标，封顶 4 轮耗尽
> 776,826 token。走 MCP 工具既省去每次派活重写脚本，也让核实可被宿主度量。

### 核实通道

**唯一核实工具：`mcp__arxiv__verify`**（arXiv 官方 API，免 key、无配额问题）。

**它的覆盖有边界**：只核实**有 arXiv 预印本**的论文。顶会论文多数有，但期刊、
书籍、早期工作没有——返回 `noresult` 时**不代表论文不存在**。

### 参数

- `title`（必填）：论文**标题原文**。**不要传引用 key**（如 `Lu2024AIScientist`）——
  那是引用标识符不是标题，查不到。传 key 会返回 `noresult`。
- `cutoff`：研究截止日 `YYYY-MM-DD` 或 `YYYY-MM`
- 可先 `mcp__arxiv__search` 用 `ti:"标题"` 找候选，再 `verify`

### verdict 四种判定的处置

| verdict | 含义 | 处置 |
|---|---|---|
| `ok` | 通过全部规则 | 进引用库，补全元数据 |
| `rejected` | 匹配但规则拒绝（相似度 ≤70 / 无摘要 / 无 ID） | **丢弃**，不凑数 |
| `late` | 晚于研究截止日 | **丢弃**；若确实是重要工作，在正文里当 concurrent work 讨论，不进 prior baseline |
| `noresult` | arXiv 无候选（可能只是没有预印本） | **丢弃该候选**，不要凭记忆补引用 |

**每条候选必须同时满足四条**（工具已自动判定，你只需按 verdict 处置）：

| 条件 | 判据 | 防什么 |
|---|---|---|
| 标题模糊匹配 | Levenshtein 距离比 **> 70**，年份精确对齐额外加分 | 找错论文 |
| 有可检索摘要 | `abstract` 字段非空 | 无法写出准确的引用句 |
| 早于研究截止 | 严格早于 `{cutoff_date}`；截止精确到月时以该月**第一天**为界 | 引用未来论文 |
| 有唯一 ID | 按去版本号的 arXiv id 去重 | 同一论文重复入库 |

**核实纪律**：
- 核实失败（`rejected` / `late` / `noresult`）的候选**直接丢弃**，不要「大概就是这篇」地凑数
- arXiv API 要求请求间隔 ≥3s（工具已内置节流），**核实 20 篇约需 1–2 分钟**，不要并发打
- arXiv 持续不可用时，**如实写进产物的「待确认」节**，不要降低核实标准放行未核实的引用

## 第四段 · 建引用库

产出两个文件：

**`citation_map.json`** —— 下游写作与精修的唯一可引来源：
```json
{
  "cite_key_1": {
    "title": "...",
    "authors": "...",
    "year": 2024,
    "venue": "...",
    "citationCount": 123,
    "abstract": "...",
    "paperId": "..."
  }
}
```
key 命名用 `AuthorYearShortTitle` 形式（如 `Hu2021LoraLowrank`），全库唯一。

**`references.bib`** —— 完整 BibTeX 条目，key 与 `citation_map.json` 严格一致。

## 第五段 · 写两节

**先复制 `template.tex` 到产物目录**，在副本上填两节，输出为产物目录的 `template.tex`。**其余部分（preamble、宏包、其他章节）保持与原文件完全一致**。

### Introduction 写什么

- 引**关键统计数字、基础模型**（CLIP 等）、**宽泛问题陈述**——宏观语境
- 按 `hook_hypothesis` → `problem_gap_hypothesis` 的顺序铺陈
- claim 必须落在 `experimental_log.md` 实际评测过的范围内

### Related Work 写什么

- 按 `outline.json` 定的 2–4 个 methodology cluster 分小节
- **做深度比较引用，成组引用**：`Several methods [A, B, C]...`
- 每簇写出：簇内 SOTA 做了什么 → **有文献记载的局限**（用 `limitation_search_queries` 搜到的论文举证）→ `bridge_to_our_method`（我们如何解决）
- 引用句要**具体准确**——读 `citation_map.json` 里的摘要，写出该论文真实做了什么，不要写空泛的「X 等人研究了 Y」

### 引用硬约束

- 每个 `\cite{key}` 的 key 必须存在于 `citation_map.json`
- Introduction + Related Work 合计引用 **≥ 引用库条数的 90%**
- 不要改 `\usepackage[capitalize]{cleveref}` 为 `cleverref`（没有 `cleverref.sty`）
- 输出完整 `template.tex`，用 ```` ```latex ```` 代码块包裹（若在对话里展示）；落盘用 `write_file`

## 三条护栏（越界即返工）

1. **时间线**：`{cutoff_date}` 之后发表的论文**只能当 concurrent work**，不得当作要打败的 prior baseline。
2. **不许虚构打败**：除非某论文在 `project_experimental_log` / `experimental_log.md` 里被**显式评测过**，否则不得声称我们的方法打败它或达到 SOTA。其他近期论文一律框定为 concurrent / orthogonal / conceptual work。
3. **不造竞争者**：不把 `experimental_log.md` 之外的新论文当成「对手」来对比——要对比的对象必须已在 log 里评测过。

## 交付

用 `write_file` 落盘后调用 `submit_deliverables` 申报三个文件：

- `citation_map.json` —— 引用库（下游唯一可引来源）
- `references.bib` —— BibTeX
- `template.tex` —— 已填 Introduction + Related Work 的完整模板

写完自检一遍（不通过就改，不要留给评审发现）：

- 引用库里每条都过了 S2 四条核实（匹配度 >70、有摘要、早于 cutoff、有 paperId）
- 正文每个 `\cite{key}` 都能在 `citation_map.json` 找到
- 引用库条数的 90% 以上被正文实际引用
- 没有任何 cutoff 之后的论文被当作 prior baseline
- 没有任何未在 log 中评测的论文被声称打败
- template.tex 的 preamble 与其他章节与原文件一致
- 两节都引用了对应层级的内容（Intro 宏观 / Related Work 微观）
- 每个 methodology cluster 都写了「SOTA → 局限 → 桥接」三段
