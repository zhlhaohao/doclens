# 派活唯一入口收敛为编排技能；可数要求由编排者理解并经用户确认，宿主不再解析任务文本

---
status: accepted
---

数字员工的派活入口**只保留主会话编排技能**（`employee-orchestrator` 加载后注入的 `dispatch_employee` 工具）。任务明示要求（字数 / 章节 / 检索量 / 图数）的**语义理解搬到编排者**（主会话模型，按技能规则提取），经 `ask_user_question` **与用户确认**后，以结构化 `requirements` **必填**入参传给宿主；宿主**不再解析任务文本**——ADR-0072 的正则层、ADR-0072 宲 LLM 语义复核层全部移除，宿主只做结构校验、确定性度量与封顶兜底。前端「选择员工…」直派入口、HTTP 兼容派活端点、`python -m doclens.employees` MCP stdio server（ADR-0069）整体移除。

## 背景

ADR-0072 让宿主解析任务原文里的可数要求。实现是「正则快路径 + 可疑语境交 LLM 复核」，复核触发与否由**另一组正则**判定。2026-12-11 实测（9 条编排者会写出的真实派活文本，GLM-5.4-pro / GLM-5.3-Flash 真机）：

- 正则误提 5 条，LLM 复核能纠正其中 4 条；但「别超过 200 字」被正则读成「不少于 200 字」，且**不触发复核**——零保护路径，员工越遵守要求离达标越远，93 分被封顶到 89。
- 正则判对的 4 条，LLM 也全部判对。正则没有提供任何 LLM 提供不了的判断。
- 宿主解析的是**整段 task**：背景里「参考附件里的 3 张图」「附录 A 的 5 节」同样被提为产出要求。
- 出图规则触发（`build_system_extra`）与度量（`_TurnRunner`）各自解析一遍，口径可以不一致。
- 工作模型为 MiniMax-M3.1-Flash 时，解析调用固定 `thinking_depth="off"` 被 400 拒绝，LLM 层**必然失败并静默回退正则**。

根因不是「正则写得不够多」，而是**让不擅长语义的组件去判断自己是否可靠**。同时，主会话编排者本来就在读用户原话、做语义理解，还有员工没有的 `ask_user_question`（`FORBIDDEN_TOOLS` 禁止员工提问）——语义理解与确认放在编排者处，是职责归位。

## 决策

### 1. 派活唯一入口 = 编排技能

`dispatch_employee` 只在主会话且编排技能激活时注入（`employee_tools.py`，ADR-0067 既有机制），其余入口全部移除：

| 移除的入口 | 位置 |
|---|---|
| 前端「选择员工…」直派 | `chat-employees-controller.ts`、`employee-picker-dialog.ts`、`input-box` 员工菜单段、`api/employees.ts` 的 `dispatchEmployee` |
| HTTP 兼容派活 | `POST /api/employees/{id}/dispatch`（`api/employees.py`） |
| MCP stdio server | `doclens/employees/`（`python -m doclens.employees`）及其内部落点 `POST /api/internal/employees/{id}/dispatch` |

查询与停止保留（前端按派活 ID / 员工查询与停止，`get_assignment` / `wait_assignment` / `stop_assignment` 编排工具不变）。ADR-0069 的 stdio 暴露面决议**整体作废**：没有用户在场的外部客户端无法承担「确认」义务。

### 2. `requirements` 必填，宿主不再解析 task

```json
"requirements": [
  {"kind": "length|sections|sources|figures", "tier": "strict|flex|vague",
   "min": 200, "max": null, "unit": "chars|words|arxiv|web|any|images|headings", "quote": "别超过 200 字"}
]
```

- **必填**；空数组 = 「用户确认无可数要求」，显式区分于「没传」。缺失或结构不合法 → `REQUIREMENTS_INVALID`（400），**不建目录、不建会话、不派活**。
- 宿主只做 `_validate`（结构、枚举、边界、`quote` 非空、flex 容差展开、unit 归一化）——沿用既有校验函数，纯代码。
- `parse_requirements` / `_SUSPICIOUS` / `needs_llm_review` / 中文数字归一化 / `_TurnRunner._parse_requirements` 全部删除。`employee_requirements_llm.py` 删除。
- **出图规则与度量同源**：`build_system_extra` 读同一份 `requirements` 里的 `figures` 项，不再单独解析。
- `requirements` 随 `assignment_start` 事件与 `assignment_record.json` 留档（评审卡可见「用户已确认的要求」）。

### 3. 编排者承担语义理解与确认

写在 `employee-orchestrator/SKILL.md`：

- **口头禅对照表**：用户说法 → `{kind, tier, min, max, unit}`。
- **不是要求的情形**：位置引用、描述既有对象、输入材料数量、范围描述、估算陈述、编号。
- **确认纪律**：提取到可数要求时，用 `ask_user_question` 把「原话 → 理解」逐条展示；用户答复修改后重新确认；最终清单随 `dispatch_employee` 传入。无可数要求时传 `[]`，不打扰用户。

### 4. 失败语义

编排者理解错了 → 用户在确认时纠正。用户没纠正 → 以确认的清单为准（用户背书）。宿主不再有「解析失败回退」这一状态——没有解析就没有失败。

## 否决方案

- **删正则、宿主纯 LLM 解析**：仍有 LLM 失败兜底问题、每次派活多一次调用、MiniMax 类模型不兼容 `thinking_depth=off`；且解析结果用户看不到。
- **只改技能、宿主保留解析**：用户确认的清单与宿主实际度量的可能不是同一份（实测：背景里的数字会被宿主另提为要求），确认变成形式。
- **保留 HTTP / MCP 入口、要求调用方传 `requirements`**：没有用户在场的客户端无法确认；保留入口等于保留绕过确认的路径（用户裁决：移除）。

## 后果

- 正则层约 250 行连同「语境排除补丁」消失；后续新增说法只改技能文档，不改代码。
- 宿主与员工的 `thinking_depth` 兼容性问题随解析调用一起消失。
- 解析不再发生在 `_loop`（async）里构造 `_TurnRunner` 时，事件循环不再被阻塞调用卡住。
- **破坏性变更**：`python -m doclens.employees` 不复存在；已注册 `doclens-employees` MCP 的客户端需移除配置；前端不再能从输入框直派。
- 编排者漏提时用户看到的是空清单——确认卡片同时展示**用户原话**，供对照。
- `.json` / `.tex` 等不可计数产物格式的问题不在本决议范围（度量侧既有边界，技能文档已警示）。
- 验证：`tests/test_employee_runner.py`、`tests/test_employee_orchestration.py`、`tests/test_employees_api.py`、`tests/test_architecture.py`；前端 `employee-timeline.spec.ts`、`input-box` 相关 spec + `npm run build`。

## 补记（2026-12-11）：产物路径的来源

编排者**不需要也不应该**在正文里手写产物路径——路径由派活工具返回（`artifact_dir`、`deliverables[].path`）。
宿主侧参考资料策展（`skill_refs.py`）必须从**工具返回值**取路径，而不只是扫正文：真机上编排者只写
「`竞品分析.md`」，正文里没有路径，裸文件名命中知识库根的同名旧文件，参考资料指向它、点开是无关内容。

只认 `dispatch_employee` / `get_assignment` / `wait_assignment` 的输出；只列文档类产物（图片已内嵌正文）。
