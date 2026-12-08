# ADR-0080: 只读工具并发——白名单制 gather，写/交互/shell 一律顺序

- 状态：已接受
- 日期：2026-12-08（**补记**——实现于 2026-10-03，本篇事后记录）
- 关联决议：ADR-0021（并发分支绕过门禁确认——只读无副作用故安全）、ADR-0076（轮次预算）、ADR-0082（子代理并发）

> **为什么补记**：这是 planify 唯一的工具级并发机制，有明确的白名单纪律（框架不认业务工具名）、
> 日志行为修正与未覆盖的测试缺口——但零 ADR。`tests/test_guard_pipeline.py:63-65` 甚至注明
> 「parallel_safe_tools：runner 并发检索分支读取——测试不测并发」。

## 背景

知识库检索是高频动作：模型一轮里同时发 `search_kb` × 3 + `read_document` × 2 + `file_info` × 2 是常态。
顺序执行时每个调用串行等待 I/O，一轮就要几秒到十几秒。

`task` 子代理同理：并发派 N 个（summarize-files 的并发模式）时串行等待不可接受。

但并发不能无条件——写工具、交互工具、shell 有顺序依赖与副作用，gather 会破坏语义。

## 决策

### 1. 白名单制：框架只认内置三个通用工具，业务工具由宿主注入

`_PARALLEL_SAFE_TOOLS = frozenset({"read_file", "grep", "glob"})`（`streaming/runner.py:76`）。

注释写死纪律：「宿主业务工具通过 `StreamingConfig.parallel_safe_tools` 注入；
**主循环不得按具体业务工具名特判**」（:74-75）——这条由
`tests/test_architecture.py:177 test_framework_does_not_know_host_business_tools` 守卫。

`StreamingConfig.parallel_safe_tools: Optional[frozenset[str]] = None`（`types.py:468`），
注释：「由宿主按工具语义注入；框架不认识具体业务工具」（:466-467）。

### 2. gather 的两个触发点

| 场景 | 条件 | 位置 |
|---|---|---|
| `task` 子代理并发 | `len(task_calls) >= 2` | :2153-2164（`asyncio.gather` :2160-2162） |
| 只读检索并发 | `len(read_only_calls) >= 2` | :2176-2184（`asyncio.gather` :2180-2182） |

- 宿主名单并入：`parallel_safe_tools = _PARALLEL_SAFE_TOOLS | (self.config.parallel_safe_tools or frozenset())`（:2171）；
- 候选筛选：`p[1] in parallel_safe_tools and p[0] not in precomputed`（:2172-2175）——
  **排除已并发完成的 task**（否则重复执行）；
- 结果写入 `precomputed`，顺序兜底分支命中即取缓存（:2193-2196）；
- 候选**不区分工具名**：只要都在白名单内即可同批 gather（跨工具名混合）。

### 3. 排除规则：靠白名单排除，无显式黑名单

注释（:2166-2170）：「全部无副作用（KB 读 / 文件读 / glob），无顺序依赖；
KB 侧 SQLite 读-读在 RLock 粗锁下天然串行化（AP-3）；纯 CPU 段（scoring）在 to_thread 线程池重叠执行，
GIL 间隙 + I/O 等待重叠即收益来源。**写工具 / 交互工具 / bash 一律不进此集**」。

`task` 之外其余工具保持顺序——注释：「TodoWrite / ask_user_question 依赖顺序与阻塞语义」（:2154-2155）。

### 4. 并发分支绕过门禁确认

并发分支直接 `_run_handler`（:2153-2184），只有顺序路径走 `_run_guarded`（:2196）。
这是安全的：白名单内的工具全是只读，无外部写副作用；门禁（ADR-0021）保护的是**写**。
`task` 子代理调用亦不经 `_run_guarded`——子代理的工具面由 `registry.py:598-644` 构造时已带门禁 handler。

### 5. handler 执行：协程直接 await，同步走 `to_thread`

`_run_handler`（:2057-2086）：

- 协程 handler 直接 `await`（:2063-2064）；
- 同步 handler 走 `asyncio.to_thread`（:2069）——注释点明用 `to_thread` 是为**传播 contextvars**
  （门禁依赖 `get_current_session_id()`）（:2066-2068）；
- 缺参 `KeyError` 转为可行动提示（:2070-2083）；
- handler 内部已兜 `except Exception → "Error: ..."`（:2084-2086）。

### 6. 并发完成后不再逐条打「执行工具」日志

`precomputed` 内的结果不打日志（:2186-2191）。注释记着事故：
「否则并发完成后又逐条串行打日志，误导排查：**2026-10-03 实测 21 个 task 并发收齐后连打 21 行**」（:2187-2189）。

### 7. 工具输出不截断（`truncate_tool_output` 是死配置）

- `types.py:454` 仍有 `truncate_tool_output: int = 5000`；
- **runner 完全不读它**——全仓唯一命中就是这行定义；
- `runner.py:2198-2199` 注释：「不截断：LLM 上下文与前端 SSE 都需要工具的完整输出」，紧接 `output_str = str(output)`。

## 宿主注入口径（doclens）

- 主集合 `PARALLEL_SAFE_TOOLS = frozenset({"search_kb", "kb_grep", "read_document", "file_info", "manage_kb"})`
  （`agent_prompt.py:64-66`）；注释：「有副作用的写入、交互工具绝不列入；按需业务工具由对应 TurnExtension 激活时补充」（:62-63）。
  （注：`manage_kb` 的 `reindex` 是有副作用的——此处口径与注释有张力，实务上它只在用户明确要求重建时调用。）
- 注入链：`tool_round_limit_kwargs`（:82）→ `chat.py:330-333`（与扩展并集）→ `base_streaming_config`
  （`conversation_turn.py:17-25`）→ `StreamingConfig`。
- TUI/CLI：`agent_integration.py:749` 同一函数。
- 扩展追加：员工编排激活时 `{"get_assignment", "wait_assignment"}`
  （`employee_chat_extension.py:47`；合并逻辑 `turn_extensions.py:62-77`）。
- **数字员工 `_run_turn` 不注入**（`employee_runner.py:1033-1036`）——只走框架内置的 read_file/grep/glob。

## 后果

- **收益来源明确**：I/O 等待重叠 + GIL 间隙，不是真并行；KB 侧 SQLite 读-读在 RLock 粗锁下天然串行化。
- **风险面**：gather 无 `return_exceptions`——一个 handler 抛出会让整轮进 `except Exception`（:1235）→
  `emit_error(code="AGENT_ERROR")`。实际风险低：`_run_handler` 内部已兜底（:2084-2086）、
  门禁确认 `_guard_confirm` 亦自带兜底（:2129-2131）。
- **测试缺口（明确记录）**：
  - 无专门并发测试文件（`tests/` 下无 parallel / concurr 命名）；
  - `tests/test_guard_pipeline.py:63-65` 显式置 `frozenset()` 并注明「测试不测并发」；
  - `tests/test_turn_extensions.py:27,38,45,49` 只测 `parallel_safe_tools` 的**合并逻辑**；
  - gather 路径（task ≥2、只读 ≥2、日志不重复打印）目前**无直接单元测试覆盖**。
- **待清理**：`truncate_tool_output` 字段与行为矛盾（注释说截断、实际不截断），应删除或改注释。
