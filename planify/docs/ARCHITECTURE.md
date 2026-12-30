# planify 模块架构分析

> 重写日期：2026-12-08 · 基于仓库 `1125-1` 分支实际代码（66 个 `.py` / 约 1.93 万行，不含 `build/`、`dist/`）
>
> **本文件是手写文档（非构建产物）**。上一版生成于 2026-08-31（async 改造**之前**），
> 30 处描述与现行代码不符——尤其是「同步流式 + `create_task` fire-and-forget + `sleep(0.1)` 排空」这套
> 已整体不存在的模型。本次按现行代码重写，并把散落的决策指向 `docs/adr/`。
> 行号会随代码漂移，**判断请以 ADR 与代码为准，本文件的行号仅作定位辅助**。

## 决策索引（ADR）

| 主题 | ADR |
|---|---|
| 全 async 化 / 单 loop 直跑 | ADR-0074 |
| 进程自伤守卫 | ADR-0075 |
| 工具轮次预算 / 轮询退避 / 交卷契约 | ADR-0076 |
| LLM 可靠性层（重试 / 上游错误 / 超时 / 关流 / trace） | ADR-0077 |
| 技能发现与惰性热重载 | ADR-0078 |
| 工具面白/黑名单 / 外部去重 / GUI 过滤 | ADR-0079 |
| 只读工具并发 | ADR-0080 |
| prompt 前缀缓存保护 | ADR-0081 |
| 三种执行单元（lead / 子代理 / teammate） | ADR-0082 |
| token 估算口径与摘要预算 | ADR-0083 |
| 配置双通路 / AgentRuntime / 日志 / 编码 | ADR-0084 |
| 框架↔宿主纯注入（`.env` 与数据目录名） | ADR-0053 |
| 外部访问门禁（workdir 外读写确认） | ADR-0021 |
| read/edit 对齐 Claude Code | ADR-0024 |
| grep / glob 工具 | ADR-0022 / ADR-0023 |
| 压缩即事实 / 逐字骨架 / 回合末压缩 | ADR-0026 / ADR-0040 / ADR-0056 |
| 插话 / 对话式提问 / 兜底切换 / 精简提示词 | ADR-0048 / ADR-0033 / ADR-0061 / ADR-0064 |

## 一、定位

planify 是一个**仿 Claude Code 的单进程多代理 AI Agent 框架**，被 doclens 作为 AI 引擎集成——
`doclens/agent_integration.py` 的 `CortexAgent` 是组装根，KB 检索工具经 `register_external_tools()` 反向注入。

## 二、总体分层

```
入口层   planify/main.py(旧REPL,已废弃) | planify/cli.py(流式CLI) | doclens/web_v2/api/chat.py(Web SSE)
              ↓                              ↓                              ↓
装配层   planify/bootstrap.py → core/runtime_manager.py → core/runtime.py(AgentRuntime 组件容器)
                                        ↓ build_tool_registry
执行层   agent/runner.py(同步,旧)    streaming/runner.py(异步流式，主路径)    subagent/runner.py(同步,一次性)
              └──────────────── 三者共享同一 LLMProvider 协议与压缩管道 ────────────────┘
支撑层   core/llm/ · tools/ · skills/ · managers/ · messaging/ · context/compact.py · core/logging_*
```

无循环依赖：所有 manager 不反向引用 Agent；compact 与 prompts 位于最底层，仅依赖 `core/llm`。

### 三条入口链路

| 链路 | 入口 | 特点 |
|---|---|---|
| A 同步 REPL | `main.py` `repl()` | **已废弃不再维护**；`Agent.run()` + `provider.chat()` 整体返回 |
| B 流式 CLI | `cli.py:406-442` | `StreamingAgent` + 持久事件循环 + `run_stream()` |
| C Web SSE | `doclens/web_v2/api/chat.py` | **agent 直跑 ASGI 主 loop**（ADR-0074），`asyncio.Queue` 传事件 |

链路 C 的现行形态（`chat.py:5-7` docstring）：「StreamingAgent 直接跑在本 ASGI 事件循环上
（provider.astream 不阻塞 loop，无需生成线程/双 loop 桥接）」。
`_run_in_thread` / `new_event_loop` / `call_soon_threadsafe` / `_feed` 在 `chat.py` 中**零命中**。

### 装配与依赖注入（三种混合）

1. **注册表/回调注入**：`register_app_dependencies()` / `register_planify_config()`（`bootstrap.py:28,51`）——
   **注：二者在仓库内无调用方**，宿主注入通路目前未接线（ADR-0084 §1）。
2. **单例 Service Locator**：模块级 `_manager` + `get_manager()`（`bootstrap.py:103`）
3. **构造函数注入（主体）**：`AgentRuntime` 是组件属性包，显式拆传给 `Agent` / `StreamingAgent` 构造器

真正装配点在 `core/runtime_manager.py:277` `initialize_runtime_components()`。
doclens 以 `CortexAgent.initialize` 为官方装配根（ADR-0053）。

## 三、核心子系统

### 1. LLM Provider 层（`core/llm/`，15 文件 / 2797 行）

`LLMProvider` 协议（`provider.py`）**5 个方法**（ADR-0074 §1）：

| 方法 | 行号 | 服务对象 |
|---|---|---|
| `chat()` 同步非流式 | :32-43 | 旧 REPL、teammate、subagent |
| `stream()` 同步迭代器 | :45-56 | 同上 |
| `achat()` 异步非流式 | :58-69 | StreamingAgent |
| `astream()` async generator | :71-82 | StreamingAgent（**主路径**） |
| `count_tokens()` | :84-86 | 全体 |

共用参数：`messages, system, tools, max_tokens=8000, tracer, server_tools, thinking_depth`。

双后端：

- `AnthropicProvider`（508 行）—— prompt caching **三断点**（system / tools 表尾 / 末条 user 尾，:339-390）、
  thinking 块丢弃、`"Streaming is required"` 降级流式聚合、`verify=False`（:73-79，适配自签名证书）；
  `_sdk_httpx()` 探测 httpx / httpx2 两代 SDK（:43-59）。
- `OpenAICompatProvider`（554 行）—— `StreamTranslator` 一份状态机两处壳（:112-207）、
  usage 归一到 Anthropic 契约（:44-109）、**不传 http_client 不设 verify**（与 Anthropic 侧不对称）。

可靠性层（ADR-0077）六个模块：

| 模块 | 行数 | 职责 |
|---|---|---|
| `retry_policy.py` | 147 | **重试判定唯一真相源**；SDK 类名白名单 / 5xx / 上游业务码；未识别错误「最后机会」（`UNCLASSIFIED_ERROR_MAX_ATTEMPTS = 2`） |
| `upstream_errors.py` | 535 | provider **分表**（GLM `1000`=鉴权 vs MiniMax `1000`=未知）；`api_error` 仅 HTTP 200 算瞬时；额度耗尽独立分类 |
| `timeouts.py` | 74 | connect 10 / **read 300（空闲上限非总时长）** / write 60 / pool 10；`PLANIFY_LLM_TIMEOUT_*` |
| `stream_close.py` | 51 | 确定性 `aclose()` SDK 内部 `_iterator`（2026-11-06 约 40 次/天噪音） |
| `trace.py` | 410 | 按**会话**创建（不挂 provider 实例）；落盘在 `yield message_stop` **之前**；失败只 warning |
| `provider_context.py` | 39 | 异常上贴 `_planify_provider`（只写一次），供 retry_policy 取分表 |

`factory.create_provider()` 按 `protocol`（`anthropic` / `openai_compat`）选后端；ADR-0011 后 presets 不再选模型。
异常层级：`LLMError` 带 `retryable` 标志，派生 Auth / RateLimit / ContextLength / Network。

### 2. 执行层：三个 runner

| | `agent/runner.py` | `streaming/runner.py`（**主力**；主循环精简，按职责组合 5 个 Mixin） | `subagent/runner.py` |
|---|---|---|---|
| 模型 | 同步 | 全 asyncio | 同步、一次性 |
| LLM | `provider.chat()` | `provider.astream()`（`_astream_once` 在本类内消费流） | `client.chat()`，≤30 轮 |
| 工具 | 顺序，async handler 用 `asyncio.run` | 协程直接 await / 同步走 `asyncio.to_thread`（传播 contextvars） | 固定表 `bash`+`read_file`（+Explore 裁剪） |
| 并发 | 无 | `task` ≥2 gather / 只读 ≥2 gather（ADR-0080） | 由主代理并发调度 |
| 中断 | 无 | 循环顶 + 插话 + 每事件 + 退避唤醒 | 无 |
| 压缩 | **仍循环内 auto_compact（与 ADR-0056 冲突）** | microcompact（0.8 门控）+ **回合末** auto compact | 无 |
| 预算 | 无 | 三机制 + 轮询退避 + 交卷契约（ADR-0076） | 三机制，**同参 3 轮抑制执行** + `[round-limit-reached]` |

每轮循环（streaming）实际顺序：纯轮询退避（可唤醒）→ 中断检查 → 插话消费汇报 → microcompact 门控 →
后台通知 drain → lead 收件箱 → LLM 调用 → 结构化交卷/纯文字退出护栏与回合末压缩 → 工具执行 →
`CHAT_ASK_RESULT_PREFIX` 对话式提问终止检查 → 工具预算熔断检查 → tool_result 作为一条 user 消息进入下轮
（Anthropic 协议约定）。**子代理 `subagent/runner.py` 是独立精简循环，不继承/不复用 `StreamingAgent`**——改主循环不影响子代理。

#### `StreamingAgent` 代码地图（Mixin 组合，外部接口不变）

`StreamingAgent` 定义在 `streaming/runner.py`（含 `__init__`、`run_stream` 调度主循环、`_astream_once`、
`_stream_llm_call` 重试外循环），并继承以下 5 个 Mixin（均在 `planify/streaming/` 下）：

| 模块 / 类型 | 承载的方法 / 内容 |
|---|---|
| `runner.py`（`StreamingAgent` 本体） | `run_stream`（顺序调度主循环）、`_astream_once`（流事件消费 + `ProgressTicker` 心跳）、`_stream_llm_call`（首字节前退避重试与兜底外循环）；顶部 re-export 全部原模块级常量/纯函数 |
| `loop_steps.py`（`StreamLoopStepsMixin` + `ToolBudgetState` dataclass） | `_prepare_stream_turn`（轮首复位与头部注入）、`_append_user_message`、`_poll_backoff_wait`（退避与中断/插话/后台唤醒）、`_consume_interjection_turn`（插话 suppress_tools 汇报与 user ack）、`_run_loop_compact_and_bg`（microcompact + bg drain + inbox）、`_handle_tool_budget`（纯轮询免计/软硬阈值/同参提醒，返回 `next`/`enter_submission`/`done`） |
| `context_injection.py`（`ContextInjectionMixin`） | `get_system_prompt`、`_inject_head_context`、`_scratch_files_guidance`、`_inject_loaded_skill_bodies`、`_append_injection_ack` |
| `compaction_runner.py`（`RoundCompactionMixin`） | `_finalize_round_compaction`（回合末自动压缩与 `compact_phase` notice）、`_cleanup_messages`、`_log_request_payload`、`_make_serializable`、`_round_error_text` / `_user_facing_error` |
| `tool_executor.py`（`ToolExecutionMixin`） | `_execute_tools`（解析 tool_use、`asyncio.to_thread` 跑同步 handler、KeyError 缺参提示、外部访问门禁 confirm、`task`≥2 与只读≥2 并发 gather、`emit_tool_result`） |
| `fallback_handler.py`（`FallbackSwitchMixin`） | `_eval_pending_work_check`、`_try_fallback_switch`（resolver 查询、半截回复 `_take_partial_text` + `<model-switch>` 消息修补、provider/model 更新与 fallback notice）、`_emit_fallback_notice` |
| `runner_helpers.py` | `CONTEXT_MARKER`、`DIAGRAM_GUIDANCE`、`MODEL_SWITCH_TAG` / `model_switch_message`、`find_named_file`、`_poll_backoff_s` / `_is_pure_poll_round` / `_is_wait_round` / `_round_signature`、`is_retryable_llm_error` / `fallback_trigger_reason`、`_refresh_or_insert_context`、`ProgressTicker` |

**源码字面断言约束**：`tests/test_progress_heartbeat.py` 用 `inspect.getsource` 检查 `__init__`、`run_stream`
（含 `_round_progress_chars = 0` 两行重置）、`_astream_once`（含回合累计与 `thinking_depth=getattr(...)`），
这三处勿随意迁出 `StreamingAgent` 或抽成纯外部函数。

**旧 Agent 的两处冲突**（ADR-0082 §9）：循环内同步 auto_compact（:153-166）、
Todo nag 插在 tool_result **首位**（:296-299，违反「提醒在 tool_result 之后」的配对教训）。

### 3. streaming 事件系统（`streaming/`）

- `types.py`（580 行）：`EventEmitter` 协议 + **11 种事件类型**（TEXT / TOOL_CALL / TOOL_RESULT / ASK_USER /
  DONE / ERROR / HEARTBEAT / USAGE / **NOTICE / THINKING / PROGRESS**）+ `StreamingConfig`（预算 / 退避 /
  交卷 / 并发 / 超时全在此，见 ADR-0076）+ `ToolCallState` + `FallbackCandidate`（ADR-0061）。
- `emitter.py`（403 行）：`SSEEmitter`（`asyncio.Queue` + 30s 心跳 + `None` 哨兵）、`CLIEventEmitter`（`input()`）、
  `TUIEventEmitter`（回调字典）。**无 `create_task`、无 `call_soon_threadsafe`**——发射直接 `await`。
- `waiter.py`（374 行）：`GlobalResponseWaiter` 单例，**Deferred 模式**（`asyncio.Future` + `threading.Lock` +
  `loop.call_soon_threadsafe`）——不再依赖 GIL；`interrupt_session(session_id)` 按会话中断（补 ask 挂起期的中断缺口）；
  `submit_response` 保持同步签名供 CLI/宿主线程调用。
- `interjection.py`（136 行）：会话级**单槽位**插话（ADR-0048），写入不排队、槽位已占返回 False。
- 关键取舍：`provider.astream()` 是 **async 迭代器**，用 `async with aclosing(...)` + `async for` 消费
  （`runner.py` 的 `_astream_once`），每事件前查中断。

### 4. 工具系统（`tools/`，15 文件 / 5290 行）

`build_tool_registry()`（`registry.py:112-128`）静态组装，返回 `(定义列表, handler 字典)`；
工具定义是纯 dict `{"name", "description", "input_schema"}`（Anthropic 格式），handler 同步/async 皆可。

**七道工序**（ADR-0079）：内置装配 → 外部合并（同名覆盖内置并告警）→ 天气/webfetch →
白名单 → **黑名单（优先）** → 末尾同名去重（保首次）→ 门禁包装（仅 gui_mode）。

**约 30 个内置工具**：

| 类别 | 工具 | 实现要点 |
|---|---|---|
| 文件/命令 | `bash`、`powershell`、`read_file`、`write_file`、`edit_file` | `safe_path` 防逃逸、危险命令过滤、**120s 超时**（`PLANIFY_SHELL_TIMEOUT`）、50k 字符预算、read 行号 + offset/limit、edit 唯一性校验 + `replace_all`（ADR-0024）；powershell 仅 Windows |
| 检索 | `grep`、`glob` | **条件注册**（rg 缺失不注册，ADR-0022/0023） |
| 网页 | `webfetch` | trafilatura → Playwright 降级，含 SSRF 校验（`web_search` 已废弃不注册） |
| 用户交互 | `ask_user`、`user_confirm`、`ask_user_question` | Claude Code AskUserQuestion 复刻（每次 1-2 问 × 2-4 选项）；chat 模式哨兵 `[waiting-user-reply]`（ADR-0033） |
| 团队协作 | `spawn_teammate`、`list_teammates`、`send_message`、`read_inbox`、`broadcast` | 委托 TeammateManager + MessageBus |
| 协议 | `shutdown_request`、`plan_approval`、`idle` | MessageBus 转发；`idle` 恒返回 "Lead does not idle." |
| 任务板 | `task_create/get/update/list`、`claim_task` | 转发 TaskManager |
| registry 内联 | `TodoWrite`、`task`（子代理）、`load_skill`、`background_run`、`check_background`、`compress` | `compress` handler 恒返回「压缩中...」 |
| 天气农历 | `baidu_weather` | httpx 百度地图 API + borax 农历 |

三道防线：

- **进程自伤守卫**（`process_guard.py` 291 行，ADR-0075）：三层身份判定（自身 / 父链 / 同名）+
  动态投喂一律拒 + 裸词 kill 不算语义；**在 `_is_dangerous` 之后**执行；后台同样受检（不是绕行通道）。
- **外部访问门禁**（`guard.py` 635 行，ADR-0021）：三态 `ask|allow|block`，读写分账账本、
  引号感知分词、MSYS `/c/` 归一、`$env:NAME` 展开、`sed` 整词判写、确认超时 120s、fail-closed。
- **白/黑名单**（ADR-0079）：黑名单在合并外部工具后剔除，优先于白名单；子代理继承；MCP reconcile 新工具不过。

**定义与处理器分离**是用户交互工具的关键设计：registry 只注册定义不绑 handler，
运行时由宿主 `bind_user_interaction_handlers()` 注入 emitter + waiter，使同一工具适配 CLI/TUI/GUI 三种交互面。
阻塞等待全 async 不占线程：`create_request` → `emit_ask_user` → `wait_for_response(timeout=300)`。

### 5. 技能系统（`skills/`，3 文件 / 457 行）

SKILL.md 是 **prompt 注入而非可调用工具**，两段式（ADR-0078 / ADR-0081）：

- 稳定部分：`descriptions()` 清单包 `<system-reminder>` 注入（`runner.py:513-521`）——**只放 description 以护前缀缓存**；
- 按需部分：模型调 `load_skill(name)`，返回 `<skill>` XML **尾部**注入（`runner.py:588-619`），按 marker 去重、每轮重注。

`SkillLoader`（`skill_loader.py` 367 行）：

- `os.walk(followlinks=True)` + **realpath 集合防环**（:84-101）——`Path.rglob` 不跟随软链；
- 正则解析 YAML frontmatter（逐行 `split(":",1)`，非完整 YAML）；
- **惰性热重载**：`(mtime, size)` 签名 diff + 2s 节流，只在 `descriptions()` 触发；`load()` 纯内存读；轮内一致 = 轮首快照；
- **同名冲突先者胜** + 告警，败者不入签名；
- `${CLAUDE_SKILL_DIR}` 占位符（frontmatter 解析期 + body 加载期替换）+ `Base directory for this skill:` 首行注入；
- `user-invocable` **宽松 fail-open**（`{false,0,no,off}` 才算 false）；
- `disabled` **只做路由层隔断**：`descriptions()` 剔除、`load()` 不受影响（不是 frontmatter 字段）。

`SkillAccessState`（`access_state.py` 85 行）：按 `session_id`（ContextVar）记录已加载技能。
**消费者已迁移**——KB/grep 门禁已删（`doclens/kb_tools.py:166` 注明「历史参数，仅占位」），
实际用途是 skill body 跨轮重注入与 `/clear` 清理。

技能目录：运行时 `<全局数据目录>/skills`；发行包内置源 `Path(__file__).parent / "skills"`；
外部安装 `skills_dir/<repo>/<技能>/`；数字员工 `<全局数据目录>/employee_skills`（`auto_refresh=False`）；
planify 独立运行 `workdir/skills`（**`cli.py:265` 却用 `workdir/.planify/skills`，口径不一致**）。

### 6. 多代理协作（`managers/` 1166 行 + `messaging/` 191 行）

三种执行单元，**同进程、threading 并发**（ADR-0082）：

| 单元 | 位置 | 并发模型 | 生命周期 |
|---|---|---|---|
| lead | `streaming/runner.py` | ASGI 主 loop（async） | 跟随会话 |
| 子代理（`task`） | `subagent/runner.py` | 内联同步，可并发 | 一次性，返回摘要即销毁 |
| teammate | `teammate_manager.py`（485 行） | 每成员一个 daemon 线程 + 独立 agent loop | 持久，spawn→work(≤50轮)→idle 自动认领→shutdown |

- teammate 的 `_loop()`（:195-470）**完全独立**：自拼 system prompt（不走 `prompts.py`）、
  自维护消息列表、**固定 7 工具**（bash/read/write/edit/send_message/idle/claim_task）、
  **不过门禁/黑白名单**（`run_edit` 第 6 位传 `None`）、**无压缩管道**（上下文无界增长，已知缺口）、
  `max_tokens=8000` 硬编码、LLM 异常即 shutdown。IDLE 阶段扫 `.tasks/task_*.json` 认领无主无阻塞任务。
- `MessageBus`（186 行）是**文件级 per-recipient mailbox**（`.team/inbox/<name>.jsonl`），
  无 topic/pub-sub；`broadcast()` 遍历逐个 `send` 并跳过 sender；`read_inbox()` 持锁「读取并清空」（整文件覆写，
  **锁仅进程内有效**）。主 loop 每轮读 lead 收件箱注入 `<inbox>`。
- 任务两层粒度：
  - `TodoManager`（106 行）：内存、单 agent 私有、强校验（≤20 项、恰好一项 in_progress、`activeForm` 必填）；
  - `TaskManager`（178 行）：`.tasks/task_N.json` 持久化、跨 agent 认领、`blockedBy/blocks` 依赖图、
    completed 自动解除他人阻塞——**全文无锁、无原子写**（并发 create 可撞 id、claim 不检查是否已被认领）。
- `BackgroundManager`（389 行）：管长时 **shell 命令**（非 agent），daemon 线程执行，
  Windows 下 Git Bash → pwsh → powershell → cmd 四级回退；timeout 与同步 shell 同源 `PLANIFY_SHELL_TIMEOUT`（上限 3600）；
  **失联自愈**（timeout + 45s 宽限仍 running → error）；`RUNNING_PREFIX = "[running]"` 是 runner 轮询识别契约；
  完成后向 `notifications: Queue` 投递，主 loop 每轮 `drain()`。

**宿主 GUI 已把团队/协议 10 工具整组降级**（`doclens/agent_integration.py:55-68`）：回合制宿主容不下常驻队友
（收件箱只在下一回合顶 drain、进程退出全灭、与 `task` 重叠；「23 天日志仅 1 次调用且队友 55 秒内死亡」）。
planify 层保持注册不动，留作未来 Router/Worker 分层坯子。

### 7. 上下文压缩（`context/compact.py`，959 行）

- **token 估算**（ADR-0083）：`_estimate_text_tokens` —— ASCII ÷4、非 ASCII ≈1 token/字符（**取 1 略偏高估，安全方向**）；
  `_estimate_image_tokens` —— `(1600*1200)//750 + 200` ≈ 2780/张，**不数 base64**；
  `estimate_tokens_with_usage` —— usage 基线 + 增量（借鉴 Claude Code `tokenCountWithEstimation`）。
- **microcompact**（截断式，:735-817）：只保留最近 **10** 个 tool_result、其余置 `"[cleared]"`；
  豁免集 `{"task"}`（子代理摘要清掉会丢并发结果）；**0.8 门控**（`MICROCOMPACT_GATE_RATIO`）——
  未达 auto_compact 阈值 80% 时**完全不动历史**（整体前缀匹配端点上中段突变会使后续缓存全失效、双倍代价，ADR-0081）；
  **返回值 = 实际清理的 tool_use_id 列表**（宿主持久化以在回放侧重放同一清理）。
- **auto_compact**（LLM 摘要式）：先落盘 `.transcripts/transcript_<ts>.jsonl`，再无工具调用生成 continuity 摘要；
  产物 = **摘要对 + 逐字骨架对**（ADR-0040，骨架四节：问答 / edit 逐字 / 已读 / 已写）；
  **空摘要抛错拒绝落库**（:942-959）。
- **摘要输入预算**：`int((window − output_reserve) * 0.85)`，兜底 100K；摘要输出下限 **10000**
  （thinking 型模型 thinking 块共享输出预算，实测 4000 会正文 0 输出）；摘要调用显式 `thinking_depth="auto"` 剥离思考。
- **瘦身转录**：剥注入对、tool_use 入参截 200 / tool_result 截 400、头尾 1:3。
- 触发点：streaming runner 回合末 `_finalize_round_compaction`（ADR-0056）+ 模型手动 `compress` 工具 + 用户 `/compact`；
  旧 `agent/runner.py` 仍在循环内（与 ADR-0056 冲突）。
- **streaming runner 压缩打标**（ADR-0026 的框架侧契约）：`round_cleared_tool_use_ids` 累积清理 id；
  auto_compact 后打标 `last_compaction = {"messages", "pre_tokens"}`，**立即重注入**头部 context 与已加载 skill body
  （两者均可重入），最后把 `round_start_index` 重置到全部重注入完成之后。框架不落库，宿主轮末自行持久化。

### 8. prompts.py（454 行）

`build_system_prompt(workdir, agent_type, extra_prompt=None)`（:76）与
`build_minimal_system_prompt(...)`（:273，ADR-0064）两个模板入口；
`SystemPromptBuilder` 按 `(workdir, agent_type, extra_prompt, variant)` 缓存。
`extra_prompt` 是宿主注入扩展点——领域策略（如 doclens 的「Knowledge base first」）由宿主传入，
planify base prompt **不含任何宿主业务语义**。
门禁规则段与 `get_guard_mode()` **同源联动**（三态不同措辞）；grep/glob 引导条件化；chat 模式提示分支。
体系外 prompt 两处：teammate 内联拼接、compact 摘要 prompt。

### 9. 配置、运行时与编码

- **配置双通路**（ADR-0084）：`get_config()` dict（实际唯一生效）与 `register_config()` / `_PlanifySettings`
  （**无调用方**）。`get_config` 中仅 `protocol` 走 registered config 且 **env 优先**；
  `model_id` / `base_url` / `api_key` **只读 env**。
  **`.planify/.env` 存在时只加载它**，`.env.local` / `.env` 不加载（与 docstring 宣称的优先级链不符）。
  `token_threshold` / `poll_interval` / `idle_timeout` 是硬编码常量。
- `AgentRuntime`（`core/runtime.py` 279 行）：进程级组件容器，**不承载对话身份**——
  对话维度的 `session_id` 由宿主（doclens DB 会话）管理并经 `run_stream(session_id)` 穿透传入，
  `runtime_id` 仅作 CLI 单会话兜底标识。消息历史由 `threading.RLock` 保护，
  `get_messages` 返回 deepcopy、`replace_messages_in_place` 服务压缩后就地替换；
  `update_llm_config()` 是**官方配置热更新入口**（已构造的 Agent 不受影响；`protocol` 不回写 config）。
  原名 `Session`/`SessionManager`/`SessionConfig`（2026-09-03 改名——旧名误导读者以为承载对话状态）。
- `RuntimeManager`（472 行）：线程安全单例；**`get_or_create_runtime` 的 overrides 重建只传 8 个键，
  会丢 `compact_transcript_dir` / `planify_context_window` / `planify_max_tokens` /
  `planify_max_tool_rounds` / `planify_thinking_depth`**（:186-200）。
- `logging_config.py`（312 行）：`register_data_dirname` / `register_env_loader`（ADR-0053，未注入回退 `.planify`）、
  20MB×5 轮转、第三方 logger 压 WARNING（含 watchdog 自反馈风暴）、faulthandler → `crash_<pid>.log`。
- `logging_capture.py`（87 行）：`sys.unraisablehook` + `threading.excepthook` 兜底进文件、单飞抑制
  （2026-10-28 发行版事故：`async generator already executing` 只进 stderr）。
- `encoding.py`（140 行）：`PYTHONUTF8=1`、`SetConsoleCP(65001)`、stdio reconfigure、`safe_print/safe_input`；
  **不再自动包装 stdout**（避免与 debugpy 冲突）。

## 四、已知技术债与待修不一致

1. **双 runner 维护成本**：`agent/runner.py`（旧 REPL）与 `streaming/runner.py` 循环骨架刻意同构但需双写
   （压缩管道、工具执行、轮次机制各两份）。双装配器为已接受决策（ADR-0053）。
2. **teammate 无压缩管道**：`_loop` 未接 compact，上下文无界增长；:431 的「身份重注入（用于压缩后）」是**陈旧注释**。
3. **旧 Agent 与现行决策冲突**：循环内 auto_compact（ADR-0056）、Todo nag 插 tool_result 首位（配对教训）。
4. **死代码 / 死配置**：`core/client.py` 的 `init_anthropic_client` 无调用方（已被 `AnthropicProvider.__init__` 内联）；
   `truncate_tool_output` 字段（`types.py:454`）runner 完全不读——实际**不截断**（注释与行为矛盾）;
   `register_planify_config` / `register_app_dependencies` / `get_settings()` 无调用方。
5. **`transcript_dir` 语义混乱**：字段名是目录、值是文件路径 `.planify/transcript.json`，三个消费方各自绕开。
6. **配置 docstring 与实现不符**：`get_config` 声明的优先级链与 `.planify/.env` 互斥语义矛盾。
7. **`get_or_create_runtime` 丢字段**：workdir 热切换后 5 个字段静默回落默认值
   （其中 `compact_transcript_dir` 关联 FileWatcher 回路、`planify_max_tool_rounds` 关联轮次预算）。
8. **两家 Provider 不对称**：Anthropic `verify=False`（无开关），OpenAI 兼容侧不传 http_client。
9. **主/子代理退避封顶不同**（30s vs 60s）：子代理常并发派发、限流概率高，封顶放宽但未文档化。
10. **并发路径无直接测试**：gather 分支（task ≥2、只读 ≥2、日志不重复打印）无单元测试；
    `tests/test_guard_pipeline.py:63-65` 显式注明「测试不测并发」。
11. **`TaskManager` 无锁 / 无原子写**、**`MessageBus` 锁仅进程内有效**。
12. **命名易混**：`task` 是子代理、`task_create` 是任务板、`background_run` 才是后台执行；
    `tools/protocols.py` 不是 typing.Protocol 而是团队协议工具。
13. **子代理 docstring 与代码不符**（:178-179 称 Explore 含 grep/glob/TodoWrite，实际靠 `extra_tools` 补齐）。
14. **CLI skills 目录口径不一致**：`cli.py:265` 用 `workdir/.planify/skills`，config/runtime 用 `workdir/skills`。
15. **白/黑名单不在设置页**：`PLANIFY_ENABLED_TOOLS` / `PLANIFY_DISABLED_TOOLS` 不在宿主 `KNOWN_KEYS`，只能手工写 `.env`。
16. **`compact.py:804` 注释仍写「最近 3 个」**（实际 keep=10）。
