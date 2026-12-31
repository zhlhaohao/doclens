---
name: rebuttal-via-revision
description: "任务要求根据评审反馈修订论文稿件时使用（论文流水线的精修回合）：把反馈直接改进稿件而非写回复信；分数门控——总分升或平分且子轴非负才接受，降分即回滚并终止；忽略新实验请求；禁止显式写 limitation（反 reward hacking）。产物：修订后的完整 template.tex + worklog.json"
metadata:
  display_name: "评审驱动的稿件精修"
---

# 评审驱动的稿件精修（Rebuttal via Revision）

paper.tex 路径：{paper_path}
experimental_log.md 路径：{log_path}
citation_map.json 路径：{citation_map_path}
reviewer_feedback：{reviewer_feedback}
上一轮分数：{last_score}

## 这个技能在流水线里的位置

你是**第四步，也是最后一步**。上游给了你一份完整初稿 + 一份模拟评审反馈（`reviewer_feedback`，含 Strengths / Weaknesses / Questions / Decisions）。你的任务是把反馈**直接改进稿件**，产出修订版。

论文实测：**精修循环是「初稿 → 可投稿」的最大杠杆**——精修后对精修前的胜率 79%–81%、零负例，模拟录用率提升 19–22 个百分点。所以这一步的价值高于前面任何一步。

## 铁律（先读这个，四条都是硬约束）

1. **不写回复信**。评审问「推理延迟是多少」，你就在论文里找自然的位置（Experiments 或 Discussion）把答案写进去——答案进正文，不另起文档。
2. **忽略新实验请求**。评审要新实验、新消融、新 baseline 而 `experimental_log.md` 里没有的，**直接忽略**。你不能跑实验——承诺未来做就是虚假承诺，编造结果就是学术不端。
3. **绝不显式写 limitation**。这是**反 reward hacking 禁令**：早期测试中 agent 通过把缺失的 baseline 列为 limitation 来操纵评审打分。禁止这条行为，迫使你真正改进表述与清晰度，而不是钻评分函数的空子。
4. **降分即回滚**。每轮改稿前先备份，评审分数下降就回滚到上一版并终止——不许越改越差。

## 输入

| 输入 | 是什么 |
|---|---|
| `paper.tex` | 当前 LaTeX 源码 |
| `paper.pdf` | 编译后的 PDF（供理解排版与页数） |
| `conference_guidelines.md` | 格式与页数限制 |
| `experimental_log.md` | **所有数据与指标的 Ground Truth** |
| `worklog.json` | 历史改动记录 |
| `citation_map.json` | 允许的参考文献 |
| `reviewer_feedback` | LLM 评审的 JSON：Strengths / Weaknesses / Questions / Decisions |

## 四步流程

### 1 · 拆解反馈

把 `reviewer_feedback` 拆成可执行的编辑任务。区分三类：
- **Weaknesses** → 必须改
- **Questions** → 答案融进正文（除非是要新实验的，按铁律 2 忽略）
- **Strengths** → 保护，不删不大改（除非空间或行文所迫）

### 2 · 回应弱点

- 评审说「新颖性增量」→ 重写 Introduction 与 Related Work，**显式对比**你的贡献与先验工作
- 评审说「方法不清」→ 重构相关章节以提高清晰度
- 评审说「论证薄弱」→ 补足论证链条，不靠加新实验

### 3 · 融入答案

对评审的 Questions，在论文里找自然位置插入答案，**确保与 `experimental_log.md` 一致**。

**不写独立的 response letter**。

### 4 · 生成 worklog + 完整修订稿

产出两个东西（见「输出」节）。

## 分数门控与回滚（本技能的核心机制）

### 每轮开始前：备份

```bash
cp template.tex template.tex.bak<N>     # N = 当前轮次号
```

备份文件留在产物目录的 `tmp/` 下，不要申报为交付物。

### 接受条件（满足其一即接受）

- **总分上升**，或
- **总分持平且各子轴净增益非负**

### 立即回滚并终止（满足其一即停）

- **总分下降** → `cp template.tex.bak<N> template.tex`，恢复到上一版，**终止精修**
- LaTeX tie-breaker 为负（编译失败、交叉引用断裂）
- 达到迭代上限

### 判断依据

`reviewer_feedback` 里的 `Decisions` 字段带上一轮与本轮的分数对比。若宿主给了 `<host-measures>` 段（宿主确定性度量的字数 / 章节数 / 检索量 / 图数），**未达标项必须优先修复**——宿主会把分数封顶到阈值减一。

## 关键执行标准

### 内容修订策略

- **弱点缓解**：见上文第 2 步
- **回答问题**：不写回复信，答案进正文
- **保护优点**：不删除或大幅改动 Strengths 里列出的章节（除非空间或行文所迫）

### 数据完整性与幻觉检查

- **Ground Truth**：所有数值主张（准确率、参数量、训练时长、延迟）**必须**对照 `experimental_log.md` 核实
- **缺失数据**：评审要新实验/新消融/新 baseline 而 log 里没有的，**直接忽略那些具体请求**。你的工作纯粹是**对已完成实验的表述精修**，不是增加或承诺增加新实验

### 写作风格与语气

- **学术语气**：保持正式、客观、精确。**避免防御性语言**
- **简洁**：接近页数限制时，优先信息密度而非华丽辞藻
- **流畅**：新插入的内容（对问题的回答）要与既有文本平滑衔接

### LaTeX 与引用完整性

- **结构**：不要破坏 LaTeX 编译。保持宏包与环境稳定。用 `figure*` 放宽图时必须用 `\end{figure*}` 关闭（不是 `\end{figure}`）。检查完整性
- **引用**：**只用 `citation_map.json` 里的 key**

## 输出

**严格两个产物，顺序固定**：

### 1 · `worklog.json`（本轮的编辑决策）

```json
{
  "addressed_weaknesses": [
    "Clarified contribution novelty in Intro (Reviewer point 2)",
    "Added justification for two-stage training (Reviewer point 1)"
  ],
  "integrated_answers": [
    "Added training cost (45 GPU hours) to Implementation Details",
    "Added epsilon hyperparameter explanation to Method section"
  ],
  "actions_taken": [
    "Rewrote Section 3.2 for clarity",
    "Inserted new paragraph in Section 5.1 regarding latency"
  ],
  "score_gate": {
    "previous_score": 78,
    "current_score": 82,
    "accepted": true,
    "reason": "总分上升 4 分，接受"
  }
}
```

### 2 · 完整修订后的 `template.tex`

**必须提供完整代码，不要返回 diff 或片段。**

## 三条 Important Notes

- **完整性**：始终提供完整的 LaTeX 代码，不返回 diff 或片段
- **回应性**：`reviewer_feedback` 里的每个问题都必须通过改进表述来回应，**除了**要求新实验或 log 里没有的数据的问题（那些应该忽略）。**绝不显式陈述 limitation**
- **安全**：不要删除 `\documentclass` 或必要的 preamble

## 交付前自检

- [ ] 已备份上一版（`tmp/template.tex.bak<N>` 存在）
- [ ] 分数门控判断已写入 `worklog.json` 的 `score_gate` 字段
- [ ] 若分数下降，**已回滚**到上一版，且 worklog 里 `accepted: false`
- [ ] 所有数值主张都能在 `experimental_log.md` 核实
- [ ] 评审要新实验/新 baseline 的请求**已被忽略**，没有编造结果或虚假承诺
- [ ] **没有**在任何位置显式写出 limitation
- [ ] 答案已融进正文，**没有**另写 response letter
- [ ] 所有 `\cite{key}` 都存在于 `citation_map.json`
- [ ] Strengths 里的章节未被删除或大幅改动
- [ ] 所有 `\begin{...}` 配对 `\end{...}`
- [ ] preamble 与 `\documentclass` 完整

自检通过后调用 `submit_deliverables` 申报 `template.tex` 与 `worklog.json`。
