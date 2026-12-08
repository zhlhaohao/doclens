# ADR-0101: 评审未交卷的独立交卷回合——收窄 ADR-0065 §3 的「否决催一次」

- 状态：已接受
- 日期：2026-12-08
- 关联决议：ADR-0065（§3 被本决议**收窄**）、ADR-0076（§5 交卷契约 `required_terminal_tool`）、ADR-0072（宿主度量）、ADR-0070（评审循环）

> **为什么写这篇**：代码里存在一个 ADR **明文否决**的机制（`employee_runner.py:1517-1547`），
> 注释自称「独立交卷兜底（ADR-0067 后续）」，但 **ADR-0067 全文未涉及交卷 / 催 / `submit_review`**
> ——出处不存在。2026-12-08 裁决：**以代码为准**，把 ADR-0065 §3 的否决收窄，
> 并为本机制补一篇正式决策。

## 背景

ADR-0065 §3（2026-11-26）原文：

> 模型调用它即评审结束；**回合结束却未调用 = 评审失败**，派活终止。
> **否决「催一次再给机会」**与「从文字里解析分数」。

当时 planify 尚无 `required_terminal_tool`（ADR-0076 §5 的交卷契约），「催一次」只能靠提示词实现——
即让模型再跑一遍评审。ADR 否决的是这个。

框架机制落地后（ADR-0076 §5：`required_terminal_tool` + `force_answer_keep_tools`，
「这是框架机制而非提示词愿望」），宿主可以在**不重新调查**的前提下给一次纯交卷机会。

## 决策

### 1. 否决范围收窄：否决「重跑完整评审」，允许「框架级交卷兜底」

| 形态 | 是否允许 | 理由 |
|---|---|---|
| 未交卷 → **重跑一遍完整评审**（重新调查、读文件、打分） | **否决**（ADR-0065 §3 不变） | 评审已做完调查，重跑是浪费且可能得出不同结论 |
| 未交卷 → **只含 `submit_review` 的独立回合** | **允许**（本 ADR） | 不重新调查、不重新打分，只是补上结束契约 |
| 未交卷 → 从文字里解析分数 | **否决**（ADR-0065 §3 不变） | 伪造通过 |

### 2. 独立交卷回合的形态（`employee_runner.py:1517-1547`）

触发条件——**三者同时满足**：

```python
if catcher.result is None and not outcome.error and not self.interrupt.is_set():
```

| 条件 | 不满足时 |
|---|---|
| 未收到 `submit_review` | 启动独立回合 |
| 评审回合**无 LLM 错误** | 有错则**直接失败**，不兜底（错误不是「忘了交卷」） |
| **未被用户停止** | 已停止则直接失败（用户意图优先） |

独立回合的参数（刻意最小化）：

- `tools=[{"name": "submit_review", ...}]`——**只有这一个工具**，无调查工具；
- `max_tool_rounds=1`——不允许任何工具循环；
- `skills_loader=None`——不加载技能（不重新进入评审方法）；
- `required_terminal_tool="submit_review"` + `keep_tools_on_force=("submit_review",)`；
- 指令为 `<review-submission-required>`：「评审调查已结束。禁止继续检索、修改文件或用文字总结代替交卷。
  请仅根据已获得的证据立即调用 submit_review；未能核实的项目写入 issues/checks。」

### 3. 仍不交卷才失败；独立回合报错则覆盖原 outcome

- `catcher.result is None`（含独立回合后）→ `ReviewResult(kind="failed")`（:1548-1555），
  error 文案带上原回合的 LLM 错误或员工最后说的前 300 字；
- 独立回合自身报错（`submit_outcome.error`）→ **用独立回合的 outcome 覆盖原 outcome**（:1546-1547），
  避免把「兜底失败」误记为「评审正常结束」。

### 4. 打标与留档：`recovered_by_submission`

经此路径恢复的评审必须**可识别**（:164、:181、:1559）：

- `ReviewResult.recovered_by_submission: bool`——「调查未交卷，经独立提交回合恢复」；
- `assignment_record.json` 记 `n_recovered_by_submission`，与 `n_review_failed` 并列（:268-269）。

**意义**：一次派活「评审通过」可能实际是「没交卷 → 补交卷通过」。这个计数让评审质量口径可审计，
而不是被兜底悄悄抹平。

### 5. 预检回合同样适用

`_run_review_turn` 同时服务 `PHASE_PRE_REVIEW`（先评后做，ADR-0071）与 `PHASE_REVIEW`，
两者共用同一兜底逻辑（`label = "预检" if phase == PHASE_PRE_REVIEW else "评审"`，:1514）。

## 后果

- **ADR-0065 §3 的否决未被推翻，而是被收窄**：原意（不许重跑评审、不许解析文字分数）全部保住，
  只放开了「框架级纯交卷兜底」这一种形态。
- **失败率下降但成功率口径变宽**：`n_recovered_by_submission` 是必看的质量指标——
  它高说明评审模型经常忘记交卷（提示词或模型问题），而非「评审质量差」。
- **成本极小**：独立回合最多 1 次工具调用、无技能加载、无调查。
- **兜底不做的事**：不重调查、不重打分、不解析文字、不伪造通过、不覆盖用户停止。
- **验证**：`tests/test_employee_runner.py`、`tests/test_employee_orchestration.py`
  （`test_required_terminal_tool.py` 覆盖框架侧状态机：空响应纠正一次后提交、反复拒绝按协议失败且不伪造分数）。
