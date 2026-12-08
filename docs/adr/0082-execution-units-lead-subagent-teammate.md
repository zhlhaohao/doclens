# ADR-0082: 三种执行单元的分工与预算——lead / 子代理 / teammate

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地于 2026-09~11，本篇事后记录）
- 关联决议：ADR-0074（async 化——只有 lead 走 async）、ADR-0076（主代理轮次预算）、ADR-0079（子代理工具面透传与黑名单继承）、ADR-0056（回合末压缩）

> **为什么补记**：planify 有三个执行单元，预算机制、工具面、压缩管道**三者各不相同**，
> 差异是刻意的但从未成篇。`planify/docs/ARCHITECTURE.md` 把「teammate 无压缩管道」列为技术债，
> 却没有决策记录说明为什么；旧 `agent/runner.py` 与 ADR-0056 的冲突也无人记录。

## 背景

planify 的三种执行单元：

| 单元 | 位置 | 并发模型 | 生命周期 |
|---|---|---|---|
| lead（主代理） | `streaming/runner.py`（async）/ `agent/runner.py`（旧同步） | 调用方线程 / ASGI loop | 跟随会话 |
| 子代理（`task` 工具） | `subagent/runner.py` | 内联同步，可并发 | 一次性，返回摘要即销毁 |
| teammate | `managers/teammate_manager.py` | 每成员一个 daemon 线程 + 独立 agent loop | 持久，spawn→work→idle→shutdown |

三者的约束完全不同：子代理要**便宜且收敛**（一次性、并发多个）；teammate 要**持久但简单**（不接压缩、不接门禁）；
lead 要**完整**（压缩、门禁、插话、兜底切换全接）。

## 决策

### 1. 子代理：预算三机制，比主代理更严

`subagent/runner.py` 常量：`max_rounds: int = 30`（:168，来源说明 :195-196「宿主可配置，
如 doclens 的 `PLANIFY_MAX_SUBAGENT_ROUNDS`」）、`_IDENTICAL_ROUNDS_LIMIT = 3`（:44）、
`_SOFT_REMIND_DIVISOR = 6`（:46）、`ROUND_LIMIT_PREFIX = "[round-limit-reached]"`（:49）、
`_soft_remind_round(max_rounds) = max(1, max_rounds - ceil(max_rounds/6))`（:66-70）。

三机制总注释在 :40-43。**与主代理的两处关键差异**：

| | 主代理（ADR-0076） | 子代理 |
|---|---|---|
| 同参 3 轮 | 只注入提醒，**不抑制执行** | **抑制执行**——合成结果完成配对 |
| 轮次耗尽 | 硬阈值强制终答 | 返回前缀 `[round-limit-reached]` 标记 |

- **死循环压制**（:399-414）：注释「第 3+ 次同参调用不再真实执行，以合成结果完成配对
  （既省一次白跑，又不破坏消息序）」（:400-401）；合成 content 为 `[suppressed] …已抑制执行`。
- **轮次耗尽标记**（:470-477、:487-492）：for/else `limit_hit=True`，返回时拼前缀——
  让主代理能识别「这个子代理没跑完」而不是把半截摘要当完整结论。

### 2. 提醒一律追加在 tool_result 之后（保配对）

`subagent/runner.py:379-385` 记着事故：**2026-11-01 日志审计 P1**——旧版把提醒插在
assistant(tool_use) 与 user(tool_result) 之间、或顶替 tool_result，DeepSeek/Kimi 直接 400，26 轮报废。
现行顺序：tool_result 入 messages（:426）→ **之后**才追加提醒 user（:429-447 / :452-468）。
回执门控 `injection_ack_enabled()`（:446-447、:467-468，注释 :443-445 防 thinking 端点 400）。

### 3. `_round_signature` 复制而非 import（保单向依赖）

`subagent/runner.py:52-63`，注释（:55-56）：「与 `StreamingAgent._round_signature` 同构
（**复制而非 import**：subagent 侧不依赖 streaming 层，保持模块单向依赖）」。
streaming 侧对应 `runner.py:140-150`。

### 4. 子代理工具面：固定构造 + 宿主 extra_tools 补齐

`subagent/runner.py:206-239` 固定表只有 **`bash` + `read_file`**（**无 powershell、无 grep/glob/TodoWrite**）；
Explore 裁剪：`if agent_type != "Explore"` 才加 write_file/edit_file（:242-280）。

**docstring 与代码不符**：:178-179 仍称 Explore 含 grep/glob/TodoWrite——实际靠 `registry.py` 补齐：
- grep/glob 从主注册表透传（`registry.py:608-613`，注释 :599-603「handler 门禁同源」）；
- TodoWrite **每次调用新建私有 TodoManager**（:614-619，注释 :604-605「防并发子代理互相覆盖」）；
- `extra_tools` 宿主注入（`subagent/runner.py:290-295`，注释 :290-291「doclens 的 read_document/file_info——
  子代理读 PDF/DOCX 等二进制格式的唯一途径」）；
- 黑名单显式剔除（:297-302，docstring :190-192「子代理工具表是固定构造的，不跟随主注册表过滤，必须显式剔除」）。

### 5. teammate：独立 loop、自拼 prompt、固定 7 工具、不接门禁/压缩

`managers/teammate_manager.py` 的 `_loop`（:195-470）是**完全独立的 agent loop**（线程 daemon，:162）：

- **自拼 system prompt，不走 `prompts.py`**（:211-214）：`You are '{name}', role: {role}, team: {team_name}, at {workdir}. Use idle when done…`；
  模块只 import `to_tool_defs`，无 prompts 导入（:43-46）；
- `max_tokens=8000` **硬编码**（:321）；WORK PHASE `for _ in range(50)`（:306）；
- **固定 7 工具**（:226-301）：`bash`、`read_file`、`write_file`、`edit_file`、`send_message`、`idle`、`claim_task`；
- **不过门禁 / 黑白名单**：dispatch（:381-392）直接调 `self.run_bash/run_read/run_write/run_edit`，
  无 resolve/guard 参数；`run_edit` 第 6 位传 `None`（:388-391，对应 `basic.py:723-729` 签名
  `(path, old_text, new_text, workdir, resolve=None, replace_all=False)`）；`run_read` 不传 resolve（:383-386）；
- **无压缩管道**：全文无 microcompact / compact / estimate 调用。
  （**陈旧注释**：:431 写「身份重新注入（用于压缩后的上下文）」，但该 loop 从不压缩——与模块头 :21 的描述一起属残留。）
- tracer：`LLMTracer.create(label="teammate", session_key=f"teammate-{name}")`（:219-223），传入 chat（:322）；
- LLM 异常即 shutdown（:324-327）；
- 收件箱消息直接 append 无回执（:313、:418）。

**IDLE 阶段自动认领**（:422-460）：扫 `tasks_dir.glob("task_*.json")`，条件
`status=="pending" and not owner and not blockedBy`（:426），取第一个 `task_mgr.claim(task["id"], name)`（:429-430）；
`len(messages) <= 3` 时重注入 identity 对（:432-443）；追加 `<auto-claimed>` user 消息（:444-447）；
回执门控 `injection_ack_enabled()`（:448-458）。
IDLE 轮询次数 `idle_timeout // max(poll_interval, 1)`（:409），超时 shutdown（:462-464）。

装配点：`core/runtime_manager.py:316-330`；`doclens/agent_integration.py:355-368`。

### 6. 团队/协议工具只是 MessageBus 转发

- `tools/protocols.py:78-116` 三工具：`shutdown_request`（写模块级 `shutdown_requests` dict :12,:30 并 `bus.send("lead", teammate, …)` :31-37）、
  `plan_approval`（查模块级 `plan_requests` :15,:59，`bus.send(req["from"], req["from"], …)` :64-74）、
  `idle`（**恒返回 "Lead does not idle."** :134）；
- `tools/team_tools.py:9-68` 五工具：`spawn_teammate`、`list_teammates`（转 `team_mgr`）、
  `send_message`、`read_inbox`、`broadcast`（MessageBus 直转，sender 恒 `"lead"` :86-90）；
- 注册点 `registry.py:370-378`。

### 7. MessageBus：per-recipient JSONL，读即清空

`.team/inbox/<name>.jsonl`（docstring :5-7），`send` 追加（:96-100），
`read_inbox` **持锁 read_text 后 `write_text("")`**（:102-127，清空在 :118-122），
per-file 锁 `_get_file_lock` 双重检查锁定（:43-62），`broadcast` 跳过 sender 自己（:129-146，:143）。

**局限**：清空是整文件覆写而非重命名，锁只在本进程内有效（跨进程不保证）。

### 8. 任务两层粒度

| | TodoManager | TaskManager |
|---|---|---|
| 存储 | 内存 | `.tasks/task_N.json`（:1-21、:55-59） |
| 作用域 | 单 agent 私有 | 跨 agent 认领 |
| 约束 | ≤20 项（:66-67）、**至多 1 个 in_progress**（:68-69）、`activeForm` 必填（:61-62）、content 必填（:57-58）、status 枚举（:59-60） | `blockedBy`/`blocks` 依赖图（:72-80、:131-135） |
| 特性 | `has_open_items`（:100-106） | completed **自动解除他人 blockedBy**（:120-126，只改别人的 blockedBy 不改自己的 blocks）、deleted 物理删文件（:128-130） |
| 并发 | — | **全文无锁、无原子写**（`write_text` 直写 :57-59）、`_next_id` 无锁（:40-46，并发 create 可撞 id）、`claim` 不检查是否已被认领（:161-178） |

### 9. 旧 Agent（`agent/runner.py`）与现行决策的两处冲突

| 冲突 | 位置 | 现行决策 |
|---|---|---|
| 仍**循环内** auto_compact | :153-166（`estimate > token_threshold` 即同步 `_auto_compact`） | ADR-0056「压缩搬到回合末」；streaming 侧对照 `runner.py:911-912,1303-1339` |
| Todo 3 轮 nag 插在 **tool_result 首位** | :296-299（`results.insert(0, {"type": "text", ...})`） | ADR-0082 §2 / subagent 侧「提醒在 tool_result 之后」的配对教训 |

其余现状：transcript_dir 固定 `<workdir>/.transcripts`（:154-157）；microcompact 带 0.8 门控但无 usage 基线（:147-152）、
返回的 cleared ids 直接丢弃（注释 :145-146）；工具 handler 用 `asyncio.run`（:264-265）；
`max_tokens=8000` 硬编码（:208）；injection_ack 门控（:183-187、:197-201）。

## 后果

- **三套预算/工具面/压缩管道需要双写维护**（lead 与子代理的轮次机制各自实现、刻意同构）。
- **teammate 是有意的能力收缩**：不接门禁（无交互渠道）、不接压缩（上下文无界增长）、
  不接黑白名单（固定 7 工具）——换来的是实现简单与行为可预测。上下文无界增长是**已知且未决策**的缺口。
- **宿主 GUI 已把团队/协议工具整组降级**：`GUI_FILTERED_TOOLS` 10 个工具
  （`doclens/agent_integration.py:55-68`）——回合制宿主容不下常驻队友，
  「23 天日志仅 1 次调用且队友 55 秒内死亡」（:56-63）。planify 层保持注册不动，留作未来 Router/Worker 分层坯子。
- **待修**：子代理 docstring（:178-179）与代码不符；teammate :431 陈旧注释；
  旧 Agent 的两处冲突（循环内压缩、nag 插首位）；MessageBus 跨进程不安全；TaskManager 无锁。
- **验证**：
  - `tests/test_subagent_round_budget.py`：默认无回执 / 开启有回执 / 耗尽标记 / 正常完成无标记 /
    同参注入提醒 / **tool_result 必紧跟 tool_use** / **死循环轮抑制执行** / 换参不提醒 / 常量值 / 软提醒数学 / 软提醒只注一次 / 签名语义;
  - `tests/test_subagent_tools.py`：grep/glob 透传、TodoWrite 私有实例、handler 校验与渲染、
    registry_tools=None 不注入、**白名单过滤 grep 后子代理不复活**、gui_mode 门禁透传、extra_tools 抵达循环、子代理 prompt 提 TodoWrite;
  - `tests/test_teammate_manager.py`：spawn→write→idle→自动 shutdown、edit 往返、bash 可用、
    同名 working 拒绝、收件箱唤醒 idle、**idle 自动认领无主任务**、blocked/owned 不认领、显式 shutdown、LLM 异常 shutdown、无队友列表。
    **未覆盖**：压缩、门禁、50 轮上限、tracer;
  - `tests/test_gui_tool_filter.py`：过滤集完整 / 定义与 handler 同步剔除。
