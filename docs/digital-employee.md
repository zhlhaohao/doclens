# 数字员工：代码地图与踩坑清单

> 实现说明，配套设计决策看 ADR。动 `doclens/web_v2/employee_*` 之前读这一份，
> 不必再翻记忆。设计与决策的真相源在 ADR，这里只放「去哪找」和「别踩」。

| 主题 | ADR |
|---|---|
| 独立实体 + 「工作 → 评审 → 返工」循环 | 0063 预加载技能与工具授权 / 0064 minimal 基础提示 / 0065 评审为同会话回合 / **0070 总纲** |
| 先评后做（预检 → 修复 → 复审） | 0071 |
| 主会话编排（五工具串并行派活） | 0067 · **0133（派活唯一入口 = 编排技能；可数要求由编排者提取并经用户确认）** |
| 派活归属呈现（派活卡 / 面包屑 / 历史子行） | 0068（含表达式索引踩坑） |
| 任务明示要求宿主度量（字数 / 章节 / 检索量 / 图表） | 0072（解析层已被 0133 取代：宿主只校验与度量） |
| **通用型员工**（免检通过 / 全库可写 / 全量授权 / 验收标准 / 交付物线索） | **0134** |
| **员工预置随包分发 + 设置页新增/编辑/删除 + 取消 enabled** | **0135** |
| 员工对外 MCP 仅 stdio | 0069（**已作废**：stdio server 与内部通道随 0133 移除） |

## 模块地图

```
doclens/web_v2/
├── employee_runner.py        派活执行：_TurnRunner（work/review 回合）/ _loop / dispatch / prepare_dispatch / start_prepared_dispatch
│                             兜底模型：_employee_fallback / _EmployeeFallback / _absorb_fallback（ADR-0061 修订）
│                             纯函数层：resolve_tools · build_brief · build_system_extra · build_review_order · build_fix_order
│                             build_rework_order · bind_write_boundary · internal_skill_loader
├── employee_service.py       统一服务（主会话工具 / HTTP 查询与停止共用）；归属投影 _origin_ref / _assignment_fact /
│                             enrich_session_list / enrich_session_detail
├── employee_tools.py         主会话五工具：list_employees / dispatch_employee(requirements 必填, acceptance_criteria 可选) / get_assignment / wait_assignment / stop_assignment
├── employee_chat_extension.py 会话级扩展：用户停止时级联停止、回合结束提示后台运行（不停止）、
│                                     prepare 注入 <pending-assignments> 待接续清单、_SubmitDeliveryCatcher
├── employee_requirements.py  任务明示要求：validate_requirements（结构校验）/ measure / heading_tree / count_sources / figures
│                             ——不解析任务文本（ADR-0133）；语义理解在 employee-orchestrator 技能
├── employees_store.py        员工配置读写；internal_skills_dir() / internal_skill_names() / _decorate（派生 skills_missing）
├── models/employee.py        Employee 模型：work_mode / workdir_write / unconditional_pass / review_scope / token_budget / review_tool_rounds / tools_allow / tools_deny / skills_allow
├── api/employees.py          CRUD + 预置（GET presets / POST presets/{name}，ADR-0135）+ 派活查询 / 停止（无派活端点，ADR-0133）
└── chat_runner.py            attach_emitter / detach_emitter（派活会话思考流）

doclens/employee_presets/     预置员工模板（researcher / code-fixer / paperbanana / … / worker-bee 工蜂）——**随包分发**，设置页「新增员工」的拷贝源（ADR-0135）；预置不自动入库
~/.doclens/employee_skills/   内部技能（开发版 ~/.cortex/employee_skills 是指向它的符号链接，只此一份）；独立 SkillLoader，用户调用面不可达
                              内含通用型员工的两份：general-work（通用工作法）/ review-general（通用评审）——仓库副本在 employee_presets/worker-bee/skills/
~/.doclens/digital_employees.json  装机版员工配置，每次 _load 读盘。**与开发版 `~/.cortex/digital_employees.json` 是两份独立文件，无链接**——
                              从仓库跑脚本（PYTHONPATH=.）写的是 `.cortex/` 那份；备份时要备对目录，别 cp 成另一处的旧文件

frontend/src/
├── components/review-card.ts          评审卡：checks / 宿主度量区 / 预检徽标 / order·rework 摘出折叠
├── components/assignment-card.ts      派活卡 + utils/assignment-cards.ts（unconditional → 「免检通过」徽标）
├── components/assignment-result.ts    结局卡：免检通过用中性色 + 如实转述评审要点，不显示「已达标」
├── components/employees-section.ts    员工管理：六个运行参数行内编辑 / 新增（从预置）/ 真删除；无启用开关（ADR-0135）
├── components/history-item.ts · history-list.ts   历史徽标：免检通过 · N 分
├── views/chat-timeline.ts             摘出 <review-order> <rework-order> <pre-review-order> <fix-order> 挂到对应卡片
├── views/chat-view.ts                 _assignmentPollTimer / _syncAssignmentPoll / _origin 面包屑
└── utils/chat-history-controller.ts   有归属且未加星的派活会话折叠为子行
```

**派活入口只有一处**（ADR-0133）：主会话加载 `employee-orchestrator` 后注入的 `dispatch_employee`。
前端「选择员工…」直派、`POST /employees/{id}/dispatch`、`python -m doclens.employees` stdio server、
`/api/internal/*` 内部通道**均已移除**。新增派活入口须先修订 ADR-0133。

## 自动化编排（ADR-0138）

定时 / 邮件触发的无人值守编排：一次自动编排运行 = 新建主会话 + 后台加载
`employee-orchestrator` 跑一个回合（自动模式：不注册 `ask_user_question`，注入
自动模式指令跳过确认环节，直接从任务文本提取 requirements 并派活）。

```
doclens/web_v2/
├── automation_store.py     sessions.db 三张表（automation_tasks / automation_runs / mail_processed）
│                           + 项目本地 .env 设置读写（CORTEX_AUTOMATION_* / CORTEX_MAIL_POLL_*）
├── automation_runner.py    调度计算（compose_next_run）/ worker 线程（到期入队 · 出队 · 邮件轮询）
│                           _execute_run（自动模式主会话回合）/ 通知邮件（仅邮件触发的运行）
├── api/automation.py       GET /api/automation（总览）· tasks CRUD · settings · runs/{id}/stop
└── models/automation.py
doclens/web_v2/frontend/src/views/automation-view.ts   #/automation 全屏面板（app-bar 菜单「自动化」）
```

- 配置归属：`IMAP_*` 在全局 `.env`（机器级凭据）；轮询开关/间隔/关键词/天数与并发上限在
  项目本地 `.env`（同机多实例各开各的）；任务与队列在 `sessions.db`。
- 周期任务上一轮未结束跳过本轮；错过的触发丢弃不补（启动对账重算）；重启时 running 标
  interrupted、queued 继续排队。
- 通知邮件仅邮件触发：入队时一封 + 结束时一封，含当前运行中/排队任务列表；发送失败只记
  `notice_created/notice_finished = failed`，不阻塞任务。

## 踩坑清单

### 回合与落库顺序

- **`ensure_message_user` 幂等只看末条**。`_loop` 开头 `append_event(START)` 后再 ensure 会重复落。约定：`_run_turn` 不 ensure，由 `_loop` 负责（首轮不落、返工/评审轮落）。重写时踩过两次。
- **`runner.review()` 的 ensure 幂等**：先评后做的预检指令已由 dispatch 落库，`_loop_review_first` 调 `review(ensure=False)`，否则 START 事件后 ensure 会重复落。
- **预检 / 修复指令连续落库、中间不跑模型**：dispatch 先落 brief 再落预检指令，不靠「说明里写等待预检」的模型自觉。
- 会话条目**回合结束才落库**；中途看进度用 `GET /api/chat/trace?session_id=`。

### 派活生命周期 vs 编排回合

- **编排者必须等所有派活有结局才能结束——机制保证**（2026-12-11 晚，ADR-0067 文末第二条修订）。
  `StreamingAgent(pending_work_check=...)`：模型纯文字终答时若仍有运行中的派活，拉回循环。
  策略在 `EmployeeChatExtension.pending_work_check`，`CompositeTurnExtension` 合并。
  不限次拉回（放行一次 = 没有护栏）；判定器出错一律放行（宁可漏拦）。
  **别再往技能文档里写「长任务可以结束回合」**——写过一次，模型照做，用户得自己回来问「继续」。
- **编排回合结束不停止派活**（2026-12-11 修订，ADR-0067 文末）。`finish_origin` 只返回运行中的派活；
  级联停止只在用户主动停止（`stop_hook`）或删除主会话（sessions API）时发生。
  **别把 `finish_origin` 改回 `stop_for_origin`**——真机上万字任务的派活（5 张图已画完）被回合结束钩子杀掉过。
- 员工在**工作回合中途**被杀时 `assignment_record.json` 的 `tokens_spent=0`、`turns=[]`：回合没结束就不记账，不代表没干活。
- 接续靠 `prepare` 注入的 `<pending-assignments>`；前端派活卡独立轮询 `get_assignment`，不依赖编排回合。

### 结论里产物路径的引用（2026-12-11）

- **参考资料由宿主从正文提取并重建**（`skill_refs.py`），不是编排者自己写的那一节；AI 自写的章节先剥掉。
- **路径来源有两处**：正文 + **派活工具返回值**（`artifact_dir` / `deliverables[].path`）。后者是必需的——
  编排者常常只写裸文件名（「`竞品分析.md`」），正文里根本没有产物路径，只有 `get_assignment` 的返回里才有。
  只扫正文时，裸文件名会命中知识库根的同名旧文件（真机两轮都栽在这里：根目录有 12-03 的旧竞品分析）。
- 只解析 `dispatch_employee` / `get_assignment` / `wait_assignment` 的输出；`bash` 等自由文本不解析，
  否则日志里的路径会被误当交付物。
- **只把文档类产物列入参考资料**（`.md` / `.txt` / `.pdf` …）；图片已按相对路径内嵌正文，不重复列。
- **优先从行内代码（`...`）取候选**：产物目录名含中文标点（：，（）「」）+ Windows 盘符冒号，裸文本正则会把它切碎。
- **工作目录内的绝对路径接受并转相对**（前端预览按相对路径寻址）；工作目录外的绝对路径仍拒绝，安全边界不变。
- **同名裸文件名剔除**：正文只有裸文件名、而工具给出了带目录的同一文件时，用后者顶替前者。
- 产物路径**不要用中文标点重命名目录**（slug 保留中文是既定决策，ADR-0117 §1）。

### 申报路径与度量对象（2026-12-11）

- **`validate_delivery_declaration` 的相对路径一律以产物目录为根**，找不到就 `exists=false` + 报错。
  2026-12-05 曾改成「先试工作目录再试产物目录」来救「路径不存在」，结果在根目录存在同名文件时静默指错对象——
  真机：四次评审字数恒为 4325（根目录的旧竞品分析.md），员工实测 9929 / 10027。**别再回退成两处试探**。
- 先评后做模式的 `modified_files` 仍按工作目录解析（员工改的是既有文件，不是工作台新文件）。
- 校验结果里的 `path` 一律是 **workdir 相对路径**（含目录），不是裸文件名：校验器以产物目录为根解析后规范化到 workdir 相对，`measure()` 的 `collect_files` 再按这份已规范化的路径以 workdir 为根解析（`artifact_root` 返回 workdir）。两处同源，改路径口径时**两处一起改**。

### 线程与事件循环

- `runner.prepare_dispatch` 在 `asyncio.to_thread`（模板 / 目录 / SQLite / agent 装配），`start_prepared_dispatch` 回 ASGI loop 创建 task。别把整个 dispatch 塞 to_thread（NO_LOOP）。
- 同员工检查 + reserved 预留在同一 `_lock`。
- `_measure`（宿主度量）**必须 `asyncio.to_thread`**——treesearch 解析器内部同步驱动用 `asyncio.run`。
- `SessionItem.created_at` 是 datetime，进工具 JSON 前 `isoformat()`。
- `GET /employees/{id}/running` 无任务须原生 `Response(204)`；`JSONResponse(204, None)` + GZip 会报 "Response content longer than Content-Length"。

### 评审发散

- MiniMax-M3 + thinking low 组合下评审把「抽查」做成「审计」（29 次 bash、80 万 token 仍未调 `submit_review`）。三层防线：员工配置 `review_tool_rounds`（默认 15）；评审指令明示上限 + 「抽查不是审计」；planify `StreamingConfig.force_answer_keep_tools`——强制终答时保留 `submit_review`，否则到阈值 tools 置空，想交卷也调不了。
- 评审技能 SKILL.md 顶部铁律：≤8 次调用、先提交再完善、不确定的写进 issues。
- 工作技能同样需要「范围纪律」。`week-report` 原技能 `git log --all` 在多 worktree 仓库上爆炸（40+ 分支），内部技能已改为当前分支 + 调用上限。
- 日志里没有 `[employee:]` 行不代表没在跑——它只在结束时写。

### 写入边界与交付申报

- 申报路径的解析基准：**先做后评的 `deliverables` 一律以产物目录为根**（找不到就报错，见上文「申报路径与度量对象」）；校验结果规范化为**工作目录相对路径**（与结局卡 reference-click、宿主度量 `collect_files` 同口径）。
- `validate_delivery_declaration` 不传 `artifact_dir` 时相对路径按工作目录解析（无产物上下文的调用方）；先评后做的 `modified_files` 也按工作目录解析。
- `_SubmitDeliveryCatcher` 以首次申报为准。
- `bind_write_boundary` 对 `mcp__arxiv__download*` 是**参数级**边界（MCP 在子进程写文件，handler 拦不住，只能管 `output_dir`）：缺省 / 越界 → 强制 `<产物目录>/论文/`。
- bash `mkdir -p` 写含全角冒号的路径会被 `shell_write_targets` 误拦——已知粗糙点，员工可换 `write_file`。

### 宿主度量

- Markdown 相对图片路径相对 **.md 所在目录**而非 workdir，`_norm_ref` 先按 `p.parent` 解析再回退。
- 中文数字「万」前有阿拉伯数字时是量级词（「2 万字」），`_RE_CN_NUM` 要加 `(?<![\d.])` 后顾，否则重复解析。
- 度量给评审员的事实必须**自解释**：「正文另引用 0 张」会让评审员怀疑正确数据并要求返工；改成分项明细 + 「不要因引用数产生疑问」。
- 提示词约束模型行为不可靠（「首轮写够」注入了没起作用）；真保险是不限预算。

### 通用型员工（ADR-0134）

- **`passed` 不再蕴含「分数过阈值」**。免检通过的派活结局也是 `passed`，读结局的地方（前端五处徽标、编排技能的收尾、`get_assignment` 的消费方）必须看 `unconditional` 标记。新增读结局的代码时先问「免检通过怎么显示」。
- **免检标记挂在 `state.last_review` 上，不是循环返回值**。`_loop_*` 只返回 `(outcome, score)`；`_loop` 的 finally 从 `state.last_review` 取评审要点写结束条。循环里每次评审后都要 `state.last_review = ...`，漏一处结束条就丢 `unconditional`（第一版实现漏过，被测试抓到）。
- **免检通过不封顶**：`_cap_if_unmet` 的前提是「明确要求未达标就不许达标」，免检通过下不以分数定去留，封顶没有意义；但 `measures.unmet` 照常记录——事实要报，只是不改分。
- **写入边界的根有两个来源**：`workdir_write` 优先，其次 `work_mode == review_first`。别再往 `work_mode` 上挂新的写入语义——两个概念解耦正是这次改动还的债。
- **别把 `artifact_root` 设成知识库根来「实现全库可写」**：边界包在派活时新建的子目录上，不包在前缀上；且每次派活在根下留子目录、未申报时度量扫全库。要全库可写就开 `workdir_write`。
- **全库可写下交付物线索是申报，不是产物目录**。评审指令、交付申报校验器、度量三处都按 `workdir_write` 分支：申报路径以**工作目录**为根解析（仅产物目录可写时以产物目录为根）；未申报时度量**跳过并注明**（`skipped` 键），不退回扫目录。
- **`acceptance_criteria` 有 4000 字符上限**（`MAX_ACCEPTANCE_CRITERIA_CHARS`），超限 `ACCEPTANCE_CRITERIA_TOO_LONG`。它原样进评审指令与派活说明，无上限会撑爆评审回合上下文。上限校验在 `employee_service.dispatch_employee`，不在 `prepare_dispatch`——测试直接调 runner 时不受此限。
- **全量授权（`tools_allow=[]`）下 `_check_internal_skills` 跳过「技能点名的工具必须已授权」校验**。通用员工绑的两份技能不点名具体工具，无害；但给全授权员工绑点名 MCP 工具的技能时要自己确认运行时注册了。
- **结局卡的免检文案要如实转述评审要点**（前 3 条 issues + 总评），不能只显示「免检通过」四个字——用户据此决定收不收，信息不够等于没评。
- **具名实例叫「工蜂」**（`工蜂-N`，多只同配置可互换）。用户点名工蜂时编排者直接派，不做选人判断；没点名时按「专用优先、工蜂兜底」——没有专用员工明确对应就派工蜂，**不是编排者自己做**。别给单只工蜂配不同的提示词或技能，那它就不是工蜂了。
- `list_employees` 透出 `unconditional_pass` / `workdir_write`——编排者派活前就知道这单有没有门槛。新增读能力摘要的地方别只看 `description`。
- 验证：`tests/test_employee_runner.py` 第 9 节（免检通过 / 边界根 / 交付物线索 / 度量跳过 / 申报解析）、`tests/test_employee_orchestration.py`（`acceptance_criteria` 透传与上限、`get_assignment` 新字段）。

### SkillLoader

- `SkillLoader.skills[name]["meta"]["description"]`（description 在 meta 下）；`descriptions()` 是多行文本带目录说明。
- 内部技能装机版是 CRLF，与 git HEAD 比对用 `diff --strip-trailing-cr`。

### 前端

- `npm run build` 是 `tsc && vite build`，tsc 报错时退出 0 短路、产物不更新但看起来像成功——验收产物要 `grep 新文案 static/assets/*.js`。
- Git Bash 下 `npx vite build` 零输出，用 `node node_modules/vite/bin/vite.js build`。
- worktree 的 `frontend/node_modules` 可能是坏的空占位（`.bin` 为空）——`npm ci` 重装；别去主仓库借。
- icon.ts 映射表用无引号键，grep 带引号查不到。icon 集无 `search-check` / `scan-search`，用 `search`。
- 架构守卫禁 hex 色；`rgba()` 没被抓但精神一致，用 tokens 变量。
- vitest 断言里 `encodeURIComponent` 不编码 `/`。

### 环境与工具链

- `../cortex/.venv` 的 editable 指向主仓库，在 worktree 里 `import doclens.*` 要 `PYTHONPATH=.`。
- 员工经 bash 跑 `python` 走系统解释器，不走 venv；matplotlib 装在系统 Python 3.13。
- 模拟员工 shell 一律 `find_bash_path()`，别裸调 `bash`（见记忆 wsl-bash-alias-trap）。
- `read_file` 读 PNG 会吐二进制垃圾；验证字体字形用 `findfont` + `FT2Font.get_charmap()`。
- `Path.as_posix()` 对 Windows 绝对路径保留 `C:`，塞进 bash 命令会被当相对路径。
- heredoc 里的 `\n` 会被 bash 工具层吃掉——写含 `\n` 的 Python 用 `write_file`。

## 验收纪律

- 结局卡必须真点：交付物 `exists` / `verified` 是必查项，「图落盘 + 评审过」不等于用户能打开。
- 员工配置在设置页「数字员工」tab 改（六个运行参数：工作模型 / 评审模型 / 思考深度 / 分数阈值 / 消耗预算 / 最大迭代数），
  其余属性不显示——它们是预置定义的身份，要改就改预置、删了重加。也可走 API（`PUT /api/employees/{id}`）或直接改 JSON。
- 预置（`employee_presets/`）**不会自动同步**到装机版 `digital_employees.json`：要同步就删员工再从预置新增。
  重加会丢六个运行参数的改动（它们不在预置里），改前记一下。新增会把预置技能**覆盖**进内部库（手改会被冲掉）。
- **没有停用态**（2026-12-14 取消 `enabled`）：不想用就删。旧 JSON 里残留的 `enabled` 键读时忽略。
  删员工**不删技能**——六只工蜂共用一份 `general-work`，连带删会让其余的 `skills_missing`。

### 员工的模型与兜底（2026-12-11）

- **模型在员工配置 `digital_employees.json`**：`model_preset_id`（工作模型）、
  `review_model_presets`（评审模型清单，按序试，空 = 用工作模型）、`thinking_depth`。
  前端**没有编辑入口**，改 JSON 或 `PUT /api/employees/{id}`。
- **兜底已接**（ADR-0061 修订）：`_employee_fallback()` 按员工预设构造
  `QuotaFallbackResolver`，工作/评审回合各自注入；切换后 `_absorb_fallback` 把它写回
  runner，下回合用新预设。兜底清单为空时完全不启用（行为同改造前）。
- **别再写成 `_make_provider(preset)` 一锤子**：真机上 GLM 5h 额度耗尽后员工派活直接
  `review_failed`，而主会话同时段自动切换后照常作答——差别只在有没有注入 resolver。
- 留档里每回合有 `model` 与 `fallback_to`，复盘时先看这两个字段判断是额度还是内容问题。

### 员工的模型来源（2026-12-11 用户决策）

- `model_preset_id` **留空 = 跟随主会话当前激活模型**（`CORTEX_ACTIVE_LLM_PRESET` 按名反查；
  查不到则用 `runtime.config` 合成——「跟随」指的是用主会话正在用的模型，不是找得到同名预设）。
- 非空则按 id 解析，查不到即 `MODEL_MISSING`（配置错误，不静默回退）。
- `review_model_presets` 为空 = 评审用工作模型（含跟随来的那个）。
- 解析入口 `_work_preset_for(cfg) -> (preset, follows_main)`；`_active_preset()` 负责反查。
- 8 个员工当前全部留空，跟随主会话；改动前备份在 `~/.cortex/digital_employees.json.bak-*`。
