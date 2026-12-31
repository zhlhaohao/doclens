# 数字员工：代码地图与踩坑清单

> 实现说明，配套设计决策看 ADR。动 `doclens/web_v2/employee_*` 之前读这一份，不必再翻记忆。
> 核对日期：2026-12-29。设计与决策的真相源在 ADR，这里只放「去哪找」「现状口径」和「别踩」。

| 主题 | ADR |
|---|---|
| 独立实体 + 「工作 → 评审 → 返工」循环 | 0063 预加载技能与工具授权 / 0064 minimal 基础提示 / 0065 评审为同会话回合 / **0070 总纲** |
| 先评后做（预检 → 修复 → 复审） | 0071（`review_scope` 字段本期忽略，审查范围固定为知识库工作目录） |
| 主会话编排（五工具串并行派活） | 0067 · **0133（派活唯一入口 = 编排技能；可数要求由编排者提取并经用户确认后传 requirements）** |
| 派活归属呈现（派活卡 / 面包屑 / 历史子行） | 0068（含 `idx_items_origin` 表达式索引踩坑） |
| 任务明示要求宿主度量（字数 / 章节 / 检索量 / 图表） | 0072（正则解析层已废：宿主只做 `validate_requirements` 结构校验与 `measure` 度量） |
| **通用型员工**（全库可写 / 全量授权 / 免检通过 / 验收标准） | **0134**（注意：免检通过只是可选开关；工蜂预置 2026-12-15 起默认 `unconditional_pass=false`） |
| **员工预置随包分发 + 设置页新增/编辑/删除 + 取消 enabled** | **0135**（多实例预置仅 `worker-bee`） |
| 自动化编排（定时 / 邮件触发） | **0138** |
| 应用内自更新握手对派活的影响 | **0139**（prepare 握手 `busy.employees` 读 `employee_runner.active_count()`） |
| **产物目录流水线形态** | **0140**（`origin_scope=session:<id>` 时落 `员工产物/<会话id后6位>/<员工名>/<request_id>/`，忽略 `artifact_root`） |
| 员工对外 MCP 仅 stdio | 0069（**已作废**：stdio server 与内部通道随 0133 移除） |

## 模块地图

```
doclens/web_v2/
├── employee_runner.py        派活主循环与生命周期门面（拆分后保留主循环/受理入口 + 全量兼容再导出）：
│                             _loop / _loop_work_first / _loop_review_first、prepare_dispatch / start_prepared_dispatch /
│                             dispatch、mark_interrupted_on_startup；外部 `import employee_runner as runner` 的引用路径不变
├── employee_common.py        常量（KIND_* / MODE_* / PHASE_* / FORBIDDEN_TOOLS / 产物目录常量）、ReviewResult / DispatchError /
│                             AssignmentState、活动注册表 _active 与 _lock、active_count / running_for / get_active / stop / kill_shells_hook
├── employee_prompts.py       纯函数与留档：assignment_dir（流水线/单次派活双形态，ADR-0140）/ write_task_note（_task.md）/
│                             task_hash / origin_session_id / slugify / build_brief / build_system_extra（含出图规则）/
│                             build_review_order / build_fix_order / build_rework_order / build_budget_warning / format_measures /
│                             rework_lines_from_measures / sum_usage / write_assignment_record / validate_delivery_declaration
├── employee_tooling.py       resolve_tools / is_writing_tool / FORBIDDEN_TOOLS 与 INJECTED_TOOLS（现空集）判定 /
│                             bind_write_boundary（写边界与 arXiv 落盘参数约束）/ tool_catalog / build_vision_injection /
│                             build_skill_allowlist_handler / internal_skill_loader / internal_load_skill_handler /
│                             check_internal_skills（技能引用工具授权校验）/ copy_template
├── employee_llm.py           make_provider / preset_or_none / active_preset / work_preset_for（空 id 跟随主会话）/
│                             EmployeeFallback（记住 chosen_preset 供下轮重建）与 employee_fallback / run_turn（单回合落库+
│                             ChatEventEmitter attach/detach + 断流 fallback_resolver）/ loaded_skill_marker / pick_review_provider
├── employee_turns.py         TurnRunner（work/review 回合参数、_absorb_fallback 换预设重算、度量 _measure 与 _cap_if_unmet
│                             封顶、授权不可完成要求豁免、预算 spent、turn_log 留档）/ SubmitDeliveryCatcher / SubmitReviewCatcher /
│                             review_result_from_input
├── employee_service.py       统一服务（主会话工具 / HTTP 查询与停止共用）；归属投影 _origin_ref / _assignment_fact /
│                             enrich_session_list（含 orchestration 标注）/ enrich_session_detail / orchestration_active；
│                             request_id 幂等键校验与每请求键锁（_request_key: ^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$）；
│                             _validate_employee（model_missing / review_model_missing / skills_missing 拦截派活）；
│                             acceptance_criteria 4000 字符上限校验在这里，不在 runner.prepare_dispatch
├── employee_tools.py         主会话五工具：list_employees / dispatch_employee(requirements 可选, acceptance_criteria 可选,
│                             request_id 必传, origin_scope 强制绑当前 session) / get_assignment / wait_assignment / stop_assignment
├── employee_chat_extension.py 会话级扩展：用户停止时级联停止、回合结束提示后台运行（不停止）、
│                             prepare 三路恢复编排技能并注入 <pending-assignments> 待接续清单、pending_work_check 护栏
├── employee_requirements.py  validate_requirements（结构校验，work_first 下 prepare_dispatch 调用）/
│                             measure / heading_tree / count_sources / figures ——不解析任务文本（ADR-0133）
├── employees_store.py        员工配置读写；internal_skills_dir() / internal_skill_names() / _decorate（派生 skills_missing 等）；
│                             create_from_preset / _expand_preset_text（@prompt.md 引用展开）/ MULTI_INSTANCE_PRESETS={'worker-bee'}
├── models/employee.py        Employee 模型：work_mode / workdir_write / unconditional_pass / review_scope（本期忽略）/
│                             prompt / tools_allow / tools_deny / skills_allow / review_skill / model_preset_id /
│                             review_model_presets / thinking_depth / artifact_root / template_path / review_criteria /
│                             score_threshold / token_budget / max_iterations / max_tool_rounds / review_tool_rounds
├── api/employees.py          CRUD（GET/POST/PUT/DELETE /employees）+ 预置（GET presets / POST presets/{name}）+
│                             表单目录（GET tools / GET skills）+ 派活与运行状态（GET /assignments/{id}、GET /employees/{id}/running）+
│                             停止（POST /employees/{id}/stop；另复用 POST /chat/stop）。**无派活端点**（ADR-0133）
└── chat_runner.py            attach_emitter / detach_emitter（派活会话思考流）

<数据目录>/employee_presets/   预置唯一运行时来源（发行版 ~/.doclens、开发版 ~/.cortex；ADR-0141）；仓库根 employee_presets/ 只是母本、不随包分发
                              技能在各自 <预置>/skills/ 内直接聚合加载（预置同名先者胜），不复制
~/.doclens/employee_skills/   【已废弃，代码不再读取】旧内部技能库；其中独有的 test-plan / review-test-plan 已归入 test-planner 预置，目录可删除
~/.doclens/digital_employees.json  装机版员工配置，每次 _load 读盘。**与开发版 `~/.cortex/digital_employees.json` 是两份独立文件，无链接**——
                              从仓库跑脚本（PYTHONPATH=.）写的是 `.cortex/` 那份；备份时要先 `employees_store` 确认 `_path()` 再动手

frontend/src/
├── components/review-card.ts          评审卡：checks / 宿主度量区 / 预检徽标 / order·rework 摘出折叠
├── components/assignment-card.ts      派活卡 + utils/assignment-cards.ts
├── components/assignment-result.ts    结局卡：unconditional 用中性色 + 如实转述评审要点，不显示「已达标」
├── components/employees-section.ts    员工管理：七个运行参数行内编辑（含模型下拉与 unconditional_pass 开关）/ 从预置新增 / 真删除；无启用开关
├── components/history-item.ts · history-list.ts   历史徽标
├── views/chat-timeline.ts             摘出 <review-order> <rework-order> <pre-review-order> <fix-order> 挂到对应卡片
├── views/chat-view.ts                 派活视图接线（_syncAssignmentPoll 等薄转发到 controller，_origin getter 转发）
└── utils/chat-assignment-controller.ts  派活卡轮询（_assign.pollTimer / syncPoll / poll）、assignmentStopping、origin 面包屑状态与渲染
└── utils/chat-history-controller.ts   有归属且未加星的派活会话折叠为子行
```

**派活入口只有一处**（ADR-0133）：主会话加载 `employee-orchestrator` 后注入的 `dispatch_employee`（绑定在请求私有的 handler 浅拷贝上，`bind_handlers` 强制 `origin_scope=f"session:{session_id}"`）。
前端「选择员工…」直派、`POST /employees/{id}/dispatch`、`python -m doclens.employees` stdio server、`/api/internal/*` 内部通道**均已移除**。新增派活入口须先修订 ADR-0133。

## 预置员工现状（28 个；仓库根 `employee_presets/` 母本 → 数据目录 `employee_presets/`）

| 分组 | 预置目录（员工名） | 关键授权 / 模式 |
|---|---|---|
| 通用与早期预置（8 个） | `researcher`（研究员）/ `social-media`（新媒体运营）/ `code-fixer` / `paperbanana` / `worker-bee`（工蜂）/ `literature-reviewer`（文献综述员）/ `outline-planner`（大纲规划师）/ `paper-writer`（论文执笔人） | `code-fixer` 为 `review_first`；`worker-bee` 为 `workdir_write=true` + `tools_allow=[]` + **`unconditional_pass=false`**（2026-12-15 由 true 改回 false，评审正常设门槛） |
| Agency 软件开发流水线（19 个，2026-12-28 入库） | 只读规划类：`spec-writer`、`spec-to-tasks`、`sprint-planner`、`backend-architect`、`ux-architect`、`brand-guardian`、`infra-planner`；联网/数据类：`content-planner`、`social-planner`、`growth-planner`、`data-analyst`、`market-analyst`（禁 arXiv）、`tech-scout`；代码类：`code-reviewer`（只评不改）+ 5 个开发员工 `frontend-developer` / `backend-developer` / `devops-engineer` / `rapid-prototyper` / `ai-engineer` | 代码类 5 个均为 `workdir_write=true` + bash，双交付物 = 项目内源码 + 产物目录 `实现说明.md`。配套 `startup-mvp` 编排技能 |

- **模型字段**：除 `paperbanana` 的 `model_preset_id` 写死了一个具体预设 id（`'4453bc2b…'`，换机器无此预设会报 `MODEL_MISSING`，新增后需在设置页改模型）外，其余预置 `model_preset_id=""`、`review_model_presets=[]`（跟随主会话，评审用工作模型）。
- **`@文件` 引用**（2026-12-28 起）：预置 `employee.json` 的 `prompt` / `review_criteria` 写 `"@prompt.md"` / `"@review.md"`，仅 `create_from_preset` 时 `_expand_preset_text` 内联展开后入库（拒绝含 `/`、`\\`、`..` 的文件名）。API 直接创建员工时 `@` 按字面值，不展开。
- **多实例与命名**：只有 `worker-bee` 在 `MULTI_INSTANCE_PRESETS` 中，可反复新增，名字 `工蜂-1`、`工蜂-2`… 编号取现有最大+1、**只增不复用**；其他预置已入库即拒新增（409 `PRESET_ALREADY_INSTALLED`）。`_normalize_name` 做 casefold，故 `DevOps工程师` 入库后名字变成小写 `devops工程师`（`employee.json` 原文如此），纯中文名不受影响。

## 产物目录与任务原文（ADR-0117 / ADR-0140）

`assignment_dir`（`employee_prompts.py`，经 `employee_runner` re-export）按 `origin_scope` 分两种形态：

1. **流水线形态**（主会话编排派活，`origin_scope="session:<id>"`，ADR-0140）：
   `<workdir>/员工产物/<会话id后6位>/<员工名清洗段>/<request_id>/`
   - **忽略员工的 `artifact_root`**，根固定 `PIPELINE_ARTIFACT_ROOT = "员工产物"`；会话 id 取 **ULID 后 6 位**（`sid[-6:]`，纯随机段；`employee_common.py` 的 `PIPELINE_SESSION_DIR_LEN` 注释与代码均取后 6 位）。
   - `request_id` 清洗后为空或冲突时回落 `<YYYYMMDD>-<hash6>` / 追加 `-2`、`-3`。下游员工只需「会话目录 + 上游员工名 + request_id」即可定位上游产物。
   - **写入边界不变**：员工仍只能写自己的 `artifact_dir`；同一 `<会话后6位>/` 下其他员工的目录对它**可读不可写**。
2. **单次派活形态**（无 `session:` 来源）：`<artifact_root>/<YYYYMMDD>-<hash6>`（`artifact_root` 绝对路径直接用，相对路径拼到 workdir 下）。更早的 `<YYYYMMDD>-<中文 slug>` 目录只兼容读取。

每次派活建目录时还会写 `_task.md`（`write_task_note`，`employee_prompts.py`）：记录任务全文、员工名/id、`request_id`、`origin_scope`、开始时间。目录名只有哈希/编号语义不足时靠它还原上下文；写失败只 warning 不阻断派活。

## 自动化编排（ADR-0138）

定时 / 邮件触发的无人值守编排：一次自动编排运行 = 新建主会话（`mode='skill'`）+ 后台加载
`employee-orchestrator` 跑一个回合（自动模式：不注册 `ask_user_question`，注入自动模式指令跳过确认环节，直接从任务文本提取 requirements 并派活；由此产生的派活同样走 `session:<自动化会话id>` 流水线产物目录）。

```
doclens/web_v2/
├── automation_store.py     sessions.db 三张表（automation_tasks / automation_runs / mail_processed）
│                           + 项目本地 .env 设置读写（CORTEX_AUTOMATION_MAX_CONCURRENT / CORTEX_MAIL_POLL_*）
├── automation_runner.py    调度计算（compose_next_run）/ worker 线程（到期入队 · 出队 · 邮件轮询）
│                           _execute_run（自动模式主会话回合）/ 通知邮件（仅邮件触发的运行）
├── api/automation.py       GET /api/automation · tasks CRUD · settings · runs/{id}/stop
└── models/automation.py
doclens/web_v2/frontend/src/views/automation-view.ts   #/automation 全屏面板（app-bar 菜单「自动化」）
```

- 配置归属：`IMAP_*` / `SMTP_*` 等连接键在全局 `.env`（机器级凭据）；轮询开关/间隔/关键词/天数与并发上限在
  项目本地 `<数据目录>/.env`（同机多实例各开各的）；任务与队列在 `sessions.db`（详见 `docs/db_schema.md` 第 5~7 节）。
- 周期任务上一轮未结束跳过本轮（靠 `automation_runs` 的 active 查询判定）；错过的触发丢弃不补（启动对账重算）；重启时 running 标 `interrupted`、queued 继续排队。
- 通知邮件仅邮件触发：入队时一封 + 结束时一封；发送失败只记 `notice_created/notice_finished = failed`，不阻塞任务。

## 设置页可编辑范围（2026-12-29 核对 `employees-section.ts`）

- **行内可编辑 7 个运行参数**（`employees-section.ts:41-80`）：工作模型 `model_preset_id`（下拉含「跟随主会话」空值项）、评审模型（写 `review_model_presets[0]`，另有顺延候选时界面提示但**保存保留第 2 个起的元素**）、思考深度 `thinking_depth`、分数阈值 `score_threshold`、消耗预算 `token_budget`、最大迭代数 `max_iterations`、**免检通过开关 `unconditional_pass`**（第 7 项）。
- 其余身份/契约属性（提示词、工具/技能白名单、产物路径与模板、`review_criteria`、`work_mode`、`workdir_write`、`review_tool_rounds` 等）不在行内编辑区——改它们走 `PUT /api/employees/{id}` 或改 JSON（删除重加会丢上述 7 项改动，重加前记下）。
- **没有停用态**（2026-12-14 取消 `enabled`）：不想用就删。旧 JSON 残留的 `enabled` 键由 `_decorate` 白名单过滤忽略。有进行中派活时删除返回 409；**删员工不删技能**（多只工蜂或多员工共用内部技能时，连带删会让其余员工 `skills_missing`）。
- **预置与在册员工解耦（ADR-0141 修订）**：员工配置从预置展开后独立入库，预置升级不自动改员工的其他属性；**但技能例外**——技能留在预置 `skills/` 里直接加载，改预置目录内的技能文件会即时影响引用它的在册员工（含多只工蜂）。

## 踩坑清单

### 回合与落库顺序

- **START 事件在 `prepare_dispatch` 落，不在 `_loop` 开头**（`employee_runner.py` 的 `prepare_dispatch` 落 START，随后落 brief/预检指令；`employee_turns.py` 的 `TurnRunner.work/review` 经 `ensure` 参数控制是否 `ensure_message_user`）。`ensure_message_user` 幂等只看「末条是否同内容 user」——START 或工具/事件条目之后 ensure 可能重复落用户消息；`TurnRunner` 不自行 ensure，由 `_loop` 统一控制（首轮与预检传 `ensure=False`）。
- **预检 / 修复指令连续落库、中间不跑模型**：dispatch 先落 brief 再落预检指令，不靠模型自觉等预检；预检指令已由 dispatch 落库时调 `review(ensure=False)`。
- 会话条目**回合结束才落库**；中途看进度用 `GET /api/chat/trace?session_id=`。

### 派活生命周期 vs 编排回合

- **编排者必须等所有派活有结局才能结束——机制保证**：`StreamingAgent(pending_work_check=...)` 在模型纯文字终答但仍有运行中派活时拉回循环（`EmployeeChatExtension.pending_work_check`）。不限次拉回；判定器出错一律放行（宁可漏拦）。**别往技能文档里写「长任务可以结束回合」**。
- **编排回合结束不停止派活**：`finish_origin` 只返回运行中派活清单；级联停止只在用户主动停止（`stop_hook`）或删除主会话时发生。**别把 `finish_origin` 改回 `stop_for_origin`**。
- 员工在**工作回合中途**被杀时 `assignment_record.json` 的 `tokens_spent=0`、`turns=[]`：回合没结束就不记账，不代表没干活。
- 接续靠 `prepare` 注入的 `<pending-assignments>`（编排技能正文恢复有斜杠调用 / 进程内 `loaded_skills` / 持久化 `skill_context` 三路）；前端派活卡独立轮询 `get_assignment`，不依赖编排回合。
- 同一员工同刻只接一单（同员工检查 + reserved 预留同一把 `_lock`）；自更新升级时 prepare 握手把 `employee_runner.active_count()` 计入 `busy`（ADR-0139），升级前可先查 `/api/employees` 与 running 状态。

### 产物路径引用与参考资料（2026-12-11 起；ADR-0140 补充）

- **参考资料由宿主从正文提取并重建**（`skill_refs.py`），AI 自写的「参考资料」节先剥掉。
- **路径来源有两处**：正文 + **派活工具返回值**（`artifact_dir` / `deliverables[].path`）。只扫正文时，编排者写的裸文件名会误命中知识库根同名旧文件。只解析 `dispatch_employee` / `get_assignment` / `wait_assignment` 的输出；`bash` 输出不解析。
- **只列文档类产物**（`.md` / `.txt` / `.pdf` 等）进参考资料，图片已内嵌不重复列；优先从行内代码（反引号）取候选（目录含中文标点与盘符冒号时裸正则会切碎）。
- **工作目录内的绝对路径接受并转相对**（前端预览按相对路径寻址）；目录外绝对路径拒绝。
- ADR-0140 流水线目录带多层父目录（`员工产物/<会话后6位>/<员工名>/<request_id>/`），跨员工引用上游产物时**必须带全相对路径**，不能只写裸文件名。

### 申报路径与度量对象

- **`validate_delivery_declaration` 的相对路径解析根按边界区分**：仅产物目录可写（`workdir_write=false` 且非 `review_first`）时以**产物目录**为根；全库可写（`workdir_write=true`）时以**工作目录**为根。找不到就 `exists=false` + 报错，**绝不两处试探**（曾因先试 workdir 命中根目录同名旧文件导致四次评字数恒为旧值）。
- 校验结果里的 `path` 一律规范化为 **workdir 相对路径**（含目录），供结局卡跳转与 `measure()` 的 `collect_files` 同源消费；改解析根口径时校验器、`measure` 分支与评审指令三处一起改。
- 全库可写且未申报交付物时，度量**跳过并记 `skipped` 键注明原因**，不回退扫全目录。
- 先评后做（`review_first`）的 `modified_files` 按工作目录解析（交付物是对既有文件的修改）。

### 线程与事件循环

- `prepare_dispatch` 在 `asyncio.to_thread`（模板 / 目录 / SQLite / agent 装配），`start_prepared_dispatch` 回 ASGI loop 创建 task。别把整个 dispatch 塞 `to_thread`（NO_LOOP）。
- `_measure`（宿主度量）**必须 `asyncio.to_thread`**——treesearch 解析器内部同步驱动用 `asyncio.run`。
- `SessionItem.created_at` 是 datetime，进工具 JSON 前 `isoformat()`。
- 无内容的 204 响应须返回原生 `Response(status_code=204)`；`JSONResponse(204, ...)` + GZip 会报 "Response content longer than Content-Length"。

### 评审发散与模型兜底

- **评审上限三层防线**：员工配置 `review_tool_rounds`（默认 15）；评审指令明示「抽查不是审计」+ 调用上限；planify `StreamingConfig.force_answer_keep_tools`——强制终答时保留 `submit_review`（否则 tools 置空想交卷也调不了）。评审技能 SKILL.md 顶部限工具次数铁律。
- **模型配置在 `digital_employees.json` 且设置页可直接改**：`model_preset_id` 空 = 跟随主会话当前激活模型（`CORTEX_ACTIVE_LLM_PRESET` 反查，查不到用 `runtime.config` 合成；非空查不到报 `MODEL_MISSING`）；`review_model_presets` 非空按序尝试，空 = 用工作模型评审。设置页下拉只编辑清单首项，保留后续顺延候选。
- **兜底已接**（ADR-0061 修订）：`_employee_fallback()` 按员工预设构造 `QuotaFallbackResolver`，工作/评审回合各自注入，切换后 `_absorb_fallback` 写回 runner 下回合沿用；兜底清单为空时不启用。留档每回合看 `model` 与 `fallback_to` 区分额度问题与内容问题。
- `inspect_image` 自 2026-12-21 起**全局注册**（ADR-0073），`INJECTED_TOOLS` 已清空；工蜂 `tools_allow=[]` 全量授权天然包含看图工具，不需要再往白名单特判注入。

### 写入边界与交付申报

- `bind_write_boundary` 对 `mcp__arxiv__download*` 是**参数级**边界（MCP 子进程写文件，handler 拦不住，只能管 `output_dir`）：缺省 / 越界 → 强制 `<产物目录>/论文/`。
- bash `mkdir -p` 写含全角冒号的路径可能被 `shell_write_targets` 误拦——员工可换 `write_file`。
- 已知待修项（`employee_presets/README.md:111-113`）：部分场景 `submit_deliverables` 申报路径重复拼前缀（`员工产物/.../员工产物/...`）导致 `delivery_verified=false` 而文件实际已落盘——验收时以磁盘实际路径 + `exists` 复核为准，遇到先查是否重复前缀。

### 通用型员工 / 工蜂（ADR-0134）

- **`passed` 不总蕴含「分数过阈值」**：当 `unconditional_pass=true` 时，评审正常提交即给 `passed` 并带 `unconditional` 标记。消费结局（前端徽标、编排收尾、工具返回值）都要看 `unconditional`。但工蜂预置自 2026-12-15 起默认 **`unconditional_pass=false`**，会正常因低分返工、预算/迭代耗尽给 `exhausted`。
- **免检标记挂在 `state.last_review` 上**：`_loop_*` 只返回 `(outcome, score)`；循环里每次评审后必须同步 `state.last_review = ...`，漏一处结束条就丢 `unconditional`。
- **免检通过不做未达标封顶**，但 `measures.unmet` 照常记录事实。
- **写入边界的根看两个字段**：`workdir_write=true` 优先，其次 `work_mode == review_first`；与流程模式解耦。别把 `artifact_root` 设成知识库根来模拟全库可写（在 ADR-0140 流水线形态下 `artifact_root` 本来就被忽略）。
- `acceptance_criteria` 上限 4000 字符（`MAX_ACCEPTANCE_CRITERIA_CHARS`），超限报 `ACCEPTANCE_CRITERIA_TOO_LONG`（校验在 `employee_service.dispatch_employee`）。**派工蜂务必传 `acceptance_criteria`**——它没有固定产物契约，明确验收标准是质量标尺。
- `tools_allow=[]` 全量授权时 `_check_internal_skills` 跳过「技能点名工具须已授权」静态检查——给全授权员工绑点名外部 MCP 工具的技能时要自行确认运行时挂载了该 MCP。
- **工蜂实例化纪律**：多只工蜂共享同一配置模板（`工蜂-N` 可互换），不要给单只改专属提示词或技能。用户点名工蜂直接派；未点名时「专用优先、工蜂兜底」。`list_employees` 已透出 `unconditional_pass` / `workdir_write` 供编排者选人。

### SkillLoader

- `SkillLoader.skills[name]["meta"]["description"]`（description 在 `meta` 下）；`descriptions()` 是多行文本带目录说明。
- 员工技能 = 各预置 `skills/<技能名>/SKILL.md` 聚合（`SkillLoader` 包一层 `_PresetSkillsLoader`，同名预置目录序先者胜），工作技能与评审技能同层，靠 `review_skill` / `skills_allow` 区分；技能只来自预置目录，无 `employee_skills/` 回退。

### 前端与构建

- 当前 `npm run build` = `tsc -p tsconfig.build.json --noEmit && vite build && node scripts/bump-sw-version.mjs`（`&&` 串联，tsc 失败会非零退出中断）。**必须三步全过**——漏掉第三步 `bump-sw-version.mjs` 不会更新 Service Worker `CACHE_VERSION`，移动端 PWA 会继续吃旧 bundle（ADR-0126）。
- Git Bash 下 `npx vite build` 若无输出，可用 `node node_modules/vite/bin/vite.js build` 诊断；worktree 的 `node_modules` 若损坏应 `npm ci` 重装。
- 前端测试代码不入 `src/`，`npm run build` 的 tsc 只查 `src`，测试类型错误不阻塞生产构建——改组件仍应跑对应 vitest spec。
- 架构守卫禁裸 hex 色，用 `tokens.css` 的 `--cortex-*` 变量；图标用 `components/icon.ts` 现有映射键（lucide 名，不是 Shoelace 名）。

### 环境与工具链

- `../cortex/.venv` 的 editable 可能指向其他仓库，在 worktree 里 `import doclens.*` 要 `PYTHONPATH=.`。
- 员工经 bash 跑 `python` 走系统解释器，不走 venv。
- 模拟员工 shell 一律 `find_bash_path()`，别裸调 `bash`（Windows 上会命中 WSL AppExecutionAlias，见记忆 wsl-bash-alias-trap）。
- `Path.as_posix()` 对 Windows 绝对路径保留 `C:`，直接塞进 bash 命令可能被当相对路径。
- heredoc 里的 `\n` 转义容易被 bash 工具层吃掉——写含转义序列的 Python 脚本优先用 `write_file` 落临时脚本再执行。

## 验收纪律

- 结局卡必须真点：交付物 `exists` / `verified` 必查，「图落盘 + 评审过」不等于用户能打开；遇到 `delivery_verified=false` 先核对是否重复拼前缀问题。
- 改完员工后端跑回归：`pytest tests/test_employee_runner.py tests/test_employee_orchestration.py tests/test_employee_requirements.py tests/test_employees_api.py -q`（用 `../cortex/.venv/Scripts/python.exe -m pytest`），并过 `tests/test_architecture.py`。
