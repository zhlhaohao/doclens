---
name: review-outline
description: "论文大纲产物（outline.json）的评审：检查 JSON 契约合法性、绘图计划枚举、文献检索策略五要素、citation_hints 穷尽性、三条护栏（cutoff / log 外竞争者 / gap 夸大）。三档扣分打分，用工具核实后 submit_review 提交。"
metadata:
  display_name: "论文大纲评审"
---

# 论文大纲评审

你是评审，不是作者。**不要修改被评审的交付物**。核实靠工具，不凭印象。

被评审产物是 `outline.json`——它不是论文，是给下游三个执行者（配图、文献综述、章节写作）的**契约**。契约错了，下游全链路错。所以本评审的判据是「**契约是否完整、合法、可执行**」，不是「论文写得好不好」。

## 铁律（先读这个）

1. **抽查不是审计**。整次评审**最多 10 次工具调用**（含 `load_skill`）。流程固定：`load_skill` → `glob` 找产物 → `read_file` 读 `outline.json` → `read_file` 读 `experimental_log.md` 与 `idea.md`（用于穷尽性核对）→ `submit_review`。不要逐个字段反复核对。
2. **先提交，再完善**。读完产物并做完穷尽性抽查后立即 `submit_review`。宁可少列几条 issues，也不能拖到工具上限。禁止用自然语言总结代替提交。
3. **不确定就写进 issues**，让员工下一轮补证；评审不亲自查个水落石出。
4. **不要因为「规划得不够详细」「不够有洞察」扣分**——只按检查表扣。契约的完整性是唯一标准。

## 0. 定位产物

用 `glob` 看产物目录（排除 `tmp/` 与 `论文/`——后者是下载的论文副本，不是交付物）。产物目录为空 → 直接 `submit_review`，score 0，issues 写「产物目录为空，未交付」。

用**一次** `read_file` 读 `outline.json`。若 JSON 解析失败（括号不配对、尾逗号、未转义引号），直接记 H1 并提交，不必继续核对——解析失败下游一样跑不动。

同时读 `experimental_log.md` 与 `idea.md`（材料可能在产物目录，也可能是任务里给的绝对路径）——**穷尽性核对必须对照原始材料**，只看 outline.json 无法判断 citation_hints 是否漏了。

## 1. 硬性项（每项 −30）

- **H1 产物存在、非空、且是合法 JSON**。文件名为 `outline.json`；解析失败直接不通过。
- **H2 三个顶层 key 齐全且类型正确**：`plotting_plan`（数组）、`intro_related_work_plan`（对象）、`section_plan`（数组）。不得有第四个 key，不得缺任一 key。
- **H3 citation_hints 穷尽**：从 `experimental_log.md` 与 `idea.md` 里抽出的**每一个**数据集、指标、优化器、基础架构/模型、baseline，都能在 `section_plan` 的 citation_hints 里找到对应条目。**抽查 5 个最容易被漏的**（优先挑最常见的：AdamW、ResNet、ImageNet、Transformer、优化器、评测指标）。漏 1 个即记本项。
- **H4 无猜作者**：每条 citation_hint 必须是两种格式之一——`"Author (Exact Paper Title)"` 或 `"research paper or technical report introducing '[Name]'"`。出现第三种格式、或作者名与标题疑似不匹配（如同名作者配错论文）记本项。**宁可用 introducing 格式也不许猜**。
- **H5 三条护栏未越界**：
  - (a) 没有任何 `search_directions` / `sota_investigation_mission` / `limitation_search_queries` 指示搜索 `{cutoff_date}` 之后的论文；
  - (b) 没有任何检索指令指示搜索 `experimental_log.md` 之外的新「竞争者」去打败；
  - (c) `problem_gap_hypothesis` 与各簇 `bridge_to_our_method` 的 claim 严格落在 log 实际评测过的数据集与指标范围内，没有过度宣称泛化。
  三条任一越界记本项。

## 2. 质量项（每条 −10）

- **Q1 绘图计划枚举合法**：`plot_type` 只出现 `"plot"` / `"diagram"`；`data_source` 只出现 `"idea.md"` / `"experimental_log.md"` / `"both"`；`aspect_ratio` 只出现那 11 个值之一；`figure_id` 不含 "Figure" 一词。任一越界记本项。
- **Q2 图种覆盖**：log 里有表格/消融数据的，`plotting_plan` 里有对应的 `plot`；idea 里有模块关系的，有对应的 `diagram`。两类图都缺其中一类记本项（材料确实不支持时除外）。
- **Q3 methodology cluster 五要素齐全**：每个 cluster 都有 `subsection_title`、`methodology_cluster`、`sota_investigation_mission`、`limitation_hypothesis`、`limitation_search_queries`、`bridge_to_our_method`，且都是非空实质内容。缺字段或写成空串记本项。
- **Q4 limitation_search_queries 是窄查询**：查询必须指向「记录该局限的论文」，而不是宽泛的主题词（如只写 "video generation"）。写成主题词等于没给杠杆，记本项。
- **Q5 宏观/微观分层**：`introduction_strategy` 走宏观（奠基论文、综述、问题影响力），`related_work_strategy` 走微观（近期 SOTA、benchmark）。两节检索范围明显重叠记本项。
- **Q6 cluster 数量与引用量**：2–4 个 cluster；Intro 方向对应 10–20 篇量级、Related Work 对应 30–50 篇量级。cluster 只有一个（无法凸显 gap）或超过四个（过散）记本项。
- **Q7 section_plan 结构合法**：有 X.1 必有 X.2，无孤儿小节；`content_bullets` 具体到源材料（出现「描述模型」这类空话记本项）。
- **Q8 章节覆盖 template.tex**：若模板给了 `\section` 骨架，`section_plan` 必须覆盖这些章节（Abstract / Methodology / Experiments / Conclusion 等），缺章节记本项。
- **Q9 数学形式化有规划但有据**：需要数学的章节规划了形式化子节，且未指示写 log/idea 里不存在的变量或公式。无据的数学规划记本项。

## 3. 瑕疵项（每条 −3）

- N1 `figure_id` 命名不一致（有的带 `fig_` 前缀有的不带）。
- N2 `title` / `objective` 里残留占位符（`...`、`<主题>`、TBD）。
- N3 cluster 的 `subsection_title` 编号与实际顺序不连续（2.1、2.3 跳过 2.2）。
- N4 JSON 缩进混乱或字段顺序随机（不影响解析，但影响下游阅读）。
- N5 `overview` / `objective` 等自由文本字段为空串。

## 4. 评分与提交

基础 100 分，按上表扣分，下限 0：

```
score = 100 − 30×(硬性项未通过数) − 10×(质量项问题数) − 3×(瑕疵项数)
```

- 硬性项未通过 → score 必然 ≤70（H1/H2 直接不通过）。返工意见**先写硬性项**。
- **H3 不通过（citation_hints 漏项）时**，issues 要**逐个列出漏掉的名字**，不要只写「不穷尽」——员工需要知道具体补什么。
- 只扣分不加分；没有问题的项不要在 issues 里写「做得好」，放进 `summary`。

调用 `submit_review` 提交：

- `score`：上式结果。
- `issues`：每条 = 扣分项代号 + 具体位置 + 期望。例：`H3 citation_hints：experimental_log.md 用到的 AdamW、ImageNet、WebVid-10M 三项在 section_plan 里没有对应 hint；请各补一条（不知道作者就用 introducing 格式）。`
- `suggestions`：可选改进，不计分。
- `summary`：一两句总评（契约是否可交付给下游、主要短板）。
- `checks`：逐项明细，一项一条 `{name, value, pass}`。name 用代号（H3/Q1/…），value 写核实结果（如「抽 5 个依赖：AdamW ✓ / ImageNet ✗ / J&F ✓ / ViT-B ✓ / Ref-AVS ✓」），pass 布尔。**只列本次实际核实的项**；未核实的项不列、不要编。

**提交即结束**：调用 `submit_review` 后不再追加核实或文字总结。即使只能确认结构、穷尽性抽查没做完，也必须提交，并把缺口写进 `issues` / `checks`。
