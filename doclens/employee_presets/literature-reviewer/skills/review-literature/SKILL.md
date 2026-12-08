---
name: review-literature
description: "文献综述产物（Introduction + Related Work + 引用库）的评审：六轴加权评分（Coverage 20 / Relevance 15 / Critical Analysis 25 / Positioning 25 / Organization 10 / Citation Rigor 5）+ 硬上限 + 罚分 + venue 引用基线锚定，反评分通胀。阈值口径 70。"
metadata:
  display_name: "文献综述六轴评审"
---

# 文献综述六轴评审

你是评审，不是作者。**不要修改被评审的交付物**。核实靠工具，不凭印象。

被评审产物是论文的 Introduction + Related Work 两节，及其引用库（`citation_map.json` / `references.bib`）。你评的是**文献综述功能**——不看方法、实验、结果，除非要用它们核实综述是否正确铺垫了论文的范围与主张。

## 铁律（先读这个）

1. **你必须是保守的怀疑论评审**。高分罕见，必须有文本里的具体证据支撑。**假设大多数初稿不具备发表水平**。
2. **抽查不是审计**。整次评审**最多 12 次工具调用**（含 `load_skill`）。流程固定：`load_skill` → `glob` 找产物 → `read_file` 读两节 LaTeX → `read_file` 读 `citation_map.json` → 最多 4 次核实（引文存在性 / 摘要一致性 / 池利用率 / cutoff）→ `submit_review`。
3. **只评明确写出来的**。不推断作者意图，**不奖励「应该知道但没写」的知识**。
4. **先提交，再完善**。核实到能判断六轴就立即 `submit_review`，禁止用自然语言总结代替提交。
5. **评分锚点不得自创**——只能用下面的 Scoring Scale。

## 0. 语境基线（先取这个数）

宿主会在评审指令里给出 `{avg_citation_count}`——**该领域/会议已接收论文的平均引用数**。

**这个数是「典型覆盖量」的单位换算**：单说「引了 47 篇」没有意义，必须除以基线才有意义。论文实测 CVPR/ICLR 平均约 59 篇/文。

若宿主没给这个数，**不要自己猜**——在 `checks` 里写「基线缺失，Coverage 轴按绝对量保守评」并把该轴分数压到 55 以下。

## 1. 定位与统计

1. 读两节 LaTeX，定位 Introduction 与 Related Work（或最接近的等价章节）。
2. 识别：论文声明的研究问题、声称的贡献、隐含的相关子领域。
3. 从 `citation_map.json` 统计引用量：
   - 唯一被引作品数
   - 引用密度（相对章节长度）
   - 跨子领域的广度
   - **相对基线的量**（引用数 ÷ `{avg_citation_count}`）

## 2. 六轴评分（每轴 0–100）

### 权重

| 轴 | 权重 |
|---|---|
| Coverage & Completeness | 20% |
| Relevance & Focus | 15% |
| Critical Analysis & Synthesis | 25% |
| Positioning & Novelty Justification | 25% |
| Organization & Writing Quality | 10% |
| Citation Practices, Density & Scholarly Rigor | 5% |

### Axis 1 · Coverage & Completeness（20%）

评：跨主要相关线索的广度；是否包含奠基与近期工作；有无明显遗漏；引用量相对基线。

**引用量锚点（相对基线）**：

| 引用数 ÷ 基线 | 判据 |
|---|---|
| < 50% | 通常狭窄或不完整——**cap ≤ 55**（除非该领域本身很小） |
| 50%–80% | 最低可接受覆盖 |
| 80%–120% | 若整合良好，广度扎实 |
| > 120% | 若相关性得以维持，是覆盖全面的**强证据** |

### Axis 2 · Relevance & Focus（15%）

评：引用与研究问题的对齐度；有无离题或引用堆砌；文献范围是否清晰、有优先级。

### Axis 3 · Critical Analysis & Synthesis（25%）

评：是否按主题分组比较方法；是否讨论权衡、局限与开放缺口；**是否综合而非逐篇顺序总结**。

**硬上限：若综述以描述为主（逐篇论文式总结），本轴 ≤ 60。**

### Axis 4 · Positioning & Novelty Justification（25%）

评：研究缺口是否清晰且有文献支撑；是否与最接近的相关工作显式区分；是否论证了缺口为何重要。

**硬上限：若新颖性主张含糊或缺乏支撑，本轴 ≤ 60。**

### Axis 5 · Organization & Writing Quality（10%）

评：逻辑结构、行文流畅度与路标；学术语言的清晰度与精确度；子节划分与定义是否恰当。

### Axis 6 · Citation Practices, Density & Scholarly Rigor（5%）

评：关键主张是否都有引用支撑；来源的可信度与一致性；引用密度相对章节长度；奠基与近期工作的平衡。

**硬上限**：
- 引用量显著低于基线且问题宽泛 → **≤ 55**
- 引用量高但整合薄弱 → **≤ 65**

## 3. 反通胀规则（强制）

- **默认预期：总分在 45–70 之间**。
- 总分 **> 85** 需要**所有轴**都有强证据。
- 总分 **> 90** 极其罕见，需要接近综述级的掌握程度。
- **若任一轴 < 50，总分很少应超过 75。**
- 引用量高**不自动**等于质量高——相关性与综合度必须配得上。
- 引用稀疏或不一致 → Citation Rigor 封顶 ≤ 60。

## 4. 评分锚点（不得自创）

| 区间 | 含义 |
|---|---|
| 0–20 | Unacceptable |
| 21–40 | Weak |
| 41–55 | Adequate but flawed |
| 56–70 | Solid |
| 71–85 | Strong |
| 86–92 | Excellent |
| 93–100 | Exceptional（极其罕见） |

## 5. 罚分（轴评分之后施加）

零条或多条：

| 情形 | 罚分 |
|---|---|
| 过度宣称新颖性且无近邻对比 | −5 到 −15 |
| 遗漏关键的近期工作（若可察觉） | −5 到 −15 |
| 综述以描述为主、综合薄弱 | −5 到 −10 |
| 缺口陈述薄弱或泛泛 | −5 到 −10 |
| 引用堆砌或一致性问题 | −5 到 −10 |

## 6. 可选的加分（罕见）

**仅当**以下全部满足，才可加 **+3 到 +7** 总分：

- 引用量显著高于基线（**> 150%**）
- 引用相关且跨子主题分布
- 综述保持综合与聚焦
- Critical Analysis > 60 **且** Relevance > 65

否则**不得**加分。

## 7. 三条硬检查（引用真实性）

这三条不属于六轴，是**前置门槛**——任一不通过，无论六轴多高都必须写进 issues 置顶：

- **V1 只引核实过的 key**：两节里每个 `\cite{key}` 都能在 `citation_map.json` 找到。出现库外 key = **幻觉引用**。
- **V2 池利用率 ≥ 90%**：`citation_map.json` 里至少 90% 的条目在两节中被实际引用。检索了不引 = 无效劳动。
- **V3 时间线与评价护栏**：没有把 cutoff 之后的论文当 prior baseline；没有对 log 里未显式评测过的论文声称「打败」或「达到 SOTA」。

## 8. 总分计算

```
总分 = 0.20×Coverage + 0.15×Relevance + 0.25×CriticalAnalysis
     + 0.25×Positioning + 0.10×Organization + 0.05×CitationRigor
     − 罚分 + 加分（若有）
```

算完**用反通胀规则自检一遍**：默认应落在 45–70；若 > 85，逐轴确认是否都有强证据。

## 9. 提交

调用 `submit_review`：

- `score`：上式结果（整数）。
- `issues`：每条 = 轴代号或 V 代号 + 具体位置 + 期望。例：`Axis 3 Critical Analysis：2.1 节是逐篇罗列（A 做了 X、B 做了 Y），未按主题比较也未讨论局限；硬上限 60 生效。请按方法论簇重组并补「局限 → 我们的桥接」三段。`
- `suggestions`：可选改进，不计分。
- `summary`：一两句总评（六轴里最强与最弱的一轴、是否建议通过）。
- `checks`：逐项明细，一项一条 `{name, value, pass}`。name 用代号（Axis1…Axis6 / V1 / V2 / V3），value 写核实结果（如「引用 47 篇 ÷ 基线 59 = 80%，落在 80–120% 区间」），pass 布尔。**只列本次实际核实的项**；未核实的项不列、不要编。

**提交即结束**：调用 `submit_review` 后不再追加核实或文字总结。即使只能确认结构、没做完引用抽查，也必须提交，并把缺口写进 `issues` / `checks`。
