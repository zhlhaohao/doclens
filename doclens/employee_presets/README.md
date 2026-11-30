# employee_presets — 数字员工模板（未接线）

本目录是**只读的员工模板存档**，与现有任何模板/技能目录无引用关系。它不被任何代码加载：
没有加载器、没有路由、不进 package-data、不进 pyproject。放在这里只是为了保存改造成果，
「以后如何处理」（是否做「从模板创建」入口、是否接线）是下一步的事。

## 来源

源自废弃分支 `1123-1` 的 `planify/roles/`（Pi Bot 角色，Apache-2.0），见 `NOTICE` 与
`LICENSE-PiBot`。已完成的拆解与决策记录见对话中的分析；本目录是「哪些角色适合迁移」
结论的落地起点：**先做 researcher**，其余角色（code-reviewer / copywriter / data-analyst /
fullstack-dev / qa-engineer / personal-assistant / social-media 判定可迁；presentation-designer
暂缓；plugin-builder / general-assistant / default 不迁）尚未移植。

## 目录结构

```
employee_presets/
  NOTICE  LICENSE-PiBot  README.md
  researcher/
    employee.json                     # 员工字段（与 EmployeeBase 同形，见下「环境相关字段」）
    skills/
      source-notes/SKILL.md           # 工作技能：资料整理 → 资料卡片.md
      research-report/SKILL.md        # 工作技能：调研报告 → 调研报告.md
      competitive-analysis/SKILL.md   # 工作技能：竞品分析 → 竞品分析.md
      fact-check/SKILL.md             # 工作技能：事实核查 → 事实核查.md
      periodic-brief/SKILL.md         # 工作技能：周期简报 → 简报.md
      review-research/SKILL.md        # 评审技能（新写，非 Pi Bot 内容）
```

技能为**单层单语（zh）**，与内部技能库（`~/.doclens/employee_skills/<名>/SKILL.md`）同构，
日后接入时可整目录拷贝。评审技能与工作技能同层——内部技能库不区分两者，靠员工的
`skills_allow` / `review_skill` 字段区分。

## 环境相关字段（模板不能直接导入）

`employee.json` **不是合法的 `EmployeeCreate` 请求**：`model_preset_id` 为空字符串
（`min_length=1`），这是故意的——防止未经审视直接导入。

| 字段 | 模板值 | 创建时怎么处理 |
|---|---|---|
| `model_preset_id` | `""` | **必填**：用户从自己的 LLM 预设里选（kind=llm） |
| `artifact_root` | `员工产物/researcher` | 可改；相对知识库工作目录 |
| `review_model_presets` | `[]` | 空 = 工作模型自评（ADR-0065 §6） |
| `thinking_depth` | `low` | 照上游 `thinking_level` |
| `token_budget` | `6000000` | 真机验证可覆盖联网研究 + 评审；200 万默认值在两次调研中超支 |
| `max_tool_rounds` | `28` | 真机验证配置；工作技能内另有读取范围纪律 |
| `review_tool_rounds` | `7` | 真机验证配置；评审技能也限最多 7 次工具调用 |
| `review_criteria` | 跨产物的研究纪律 | 用户可改；分类型的检查清单在评审技能里，不在此 |
| `template_path` | `null` | 无模板 |

## 真机验证记录

2026-11-30 在开发版 1125-1 完成五个模拟派活，五种工作技能均跑通并由 `review-research`
正常提交评审：调研报告 / 竞品分析 / 事实核查各 97 分，周期简报 / 资料卡片各 90 分。
最后一轮稳定组合：**工作模型 Kimi-k3，评审模型 MiniMax-M3.1-Flash**；预算 600 万 token、
工作 28 轮、评审 7 轮。模型名称仅作选型参考，模板不绑定具体预设 id。

回归发现后已修订：资料卡片显式标注事实 / 推断 / 观点；周期简报允许「目录检索事实」
用检索范围与结果代替文档引文；来源编号实行「一编号 = 一个 URL 或本地文件」；竞品分析
增加搜索与抓取上限；anysearch 补授 `get_sub_domains` / `score` 配套工具。

## 改造要点（相对上游）

- **产物一律 Markdown**：删除 `office_*` 工具引用与 Word/Excel/PPT 操作节。不授 craft 工具。
- **产物固定专名**：上游 `source-notes` / `research-report` / `competitive-analysis` 都叫
  `报告.md`（一次派单只用一技能故不撞）；员工一员工多技能会撞，改为专名。评审技能按文件名
  判定产物类型。
- **去团队语境**：删 `group_plan` 拆批、程序账本、`task_update`、派单给其他角色、交给演示
  设计师、程序验收等句。员工是独立单元，协作工具在 `FORBIDDEN_TOOLS` 内。
- **合同 → 评审标准**：上游 `contract.acceptance` 的机器检查（exists / sections / minCitations /
  sectionsSourced / tableColumns）转写进评审技能的分类型检查表；`contract` 字段本身删除
  （员工模型无消费方）。
- **权限**：`tools_allow` = 上游原单 + 知识库四件（研究资料常是 pdf/docx，`read_file` 读不了）；
  `tools_deny` = `bash` / `powershell` / `background_run`（研究员不跑命令是身份边界）。
- **评审技能新写**：Pi Bot 没有 LLM 评审技能（验收是程序校验）。`review-research` 用三档扣分
  （硬性 −30 / 质量 −10 / 瑕疵 −3），内含 5 张分类型检查表，`submit_review` 结束。

## 使用（现在）

现在只能手工用：把 `skills/` 下需要的技能目录拷入内部技能库
（`~/.doclens/employee_skills/`），在设置页新建员工，照 `employee.json` 填字段并选好模型预设。
