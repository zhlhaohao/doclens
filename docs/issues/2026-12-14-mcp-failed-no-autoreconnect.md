# Issue：MCP Streamable HTTP 连接意外断开后进入 failed 状态且永不自动重连，进行中的 agent 持旧工具快照反复撞墙

- **日期**：2026-12-14
- **状态**：已修复（2026-12-14，未提交）
- **组件**：`doclens/mcp_client.py`
- **严重度**：高（单次瞬时断流 = 该 MCP server 在进程生命周期内永久下线，需人工介入）

## 环境（已实测核实）

| 项 | 实测值 |
|---|---|
| doclens 版本 | 1.2.126.dev15 |
| 源码树 | `C:\Users\lianghao\github\1125-1\doclens\`（分支 `1125-1`，commit `3725b008`） |
| 运行进程 | PID 15856 = `Python313\python.exe -m doclens gui --port 7861 -C C:\Users\lianghao\test_work_dir` |
| 依赖 | mcp 2.3.0 · anyio 4.15.1 · httpx 0.28.1 |

`import doclens` 解析到 `C:\Users\lianghao\github\1125-1\doclens\__init__.py`，版本 `1.2.126.dev15`——即出事进程加载的正是本源码树。

## 现象

会话 `01M9SN2QV1YYZQQBJ9GQE6W2TC`（研究员派活）运行中，anysearch（Streamable HTTP MCP server，`https://api.anysearch.com/mcp`）连接在 14:54:30 意外断开。此后约 6 分 47 秒内该 agent **16 次**调用 `mcp__anysearch__*` 全部失败，LLM 不知工具已失效，持续重试并等待，**约 31.8 万非缓存 token**（另有 451 万 cache_read）白烧后被用户手动停止。

## 日志证据

**日志文件实际位置**：`C:\Users\lianghao\test_work_dir\.cortex\logs\debug_20261214.log`
（注意：**不是**仓库根的 `1125-1\.cortex\logs\`——该文件当日为 0 字节；出事实例的工作目录是 `test_work_dir`，端口 7861。）

```
L488  14:54:30,904 | WARNING | [mcp-client] 连接 anysearch 失败: unhandled errors in a TaskGroup (1 sub-exception)
L489  14:54:30,904 | INFO    | [mcp-client] runtime 工具表已同步（MCP 工具 9 个）   ← 14 → 9，anysearch 5 个工具被摘
L490  14:54:30,905 | WARNING | [mcp-client] 调用 anysearch/batch_search 失败: Connection closed
...
      14:54:46 – 15:00:28  期间 16 次 mcp__anysearch__* 执行（12 search / 2 batch_search / 2 extract）
      14:53:55 → 15:01:27  零 HTTP 请求发往 api.anysearch.com（断流后全部短路，未出网）
L740  15:01:17,914 | INFO    | [mcp-client] 已收割: anysearch
L755  15:01:28,800 | INFO    | [mcp-client] 已连接 anysearch（http），注册 5 个工具   ← 恢复
L756  15:01:28,800 | INFO    | [mcp-client] runtime 工具表已同步（MCP 工具 14 个）
```

关键点：**断流后只有 1 条 `调用 … 失败` 告警**，其余 15 次调用走的是 handler 短路分支（`session is None` 直接返回错误串，**不打日志**）——所以从日志里看不到 agent 在持续撞墙，这正是排障困难的原因。

用量实测（14:54:31–15:01:17 窗口，41 次 LLM 调用）：
`input=299,813` + `output=17,864` ≈ **31.8 万非缓存 token**；`cache_read=4,513,920`。

## 根因（三处，均在 `doclens/mcp_client.py`，行号对 commit `3725b008` 核实）

1. **failed 状态无自动重连**（`:46`、`:376`）。
   状态机注释写明「failed 等下次变更或手动重连」；`_reconcile_once` 的重连分支只覆盖 `STATUS_DISABLED` 与配置指纹变化，对 `STATUS_FAILED` 不做任何处理。`RECONCILE_INTERVAL = 10.0`（`:44`）——断流后约 40 轮 reconcile 全部空转，一次瞬时断流即导致 server 永久下线。`_ServerConnection`（`:202-209`）也没有 `failed_at` / `retry_count` 之类字段可供退避判定。

2. **短路文案误导 LLM**（`:579-580`）。
   `_make_handler` 里 `session is None` 时返回 `Error: MCP server 'anysearch' 不可用（未连接或已停止）`。进行中对话持旧工具表快照（`:13-14` 模块 docstring，设计如此），看不到工具已被摘除（`build_tool_injections` 只取 `STATUS_OK`，`:543`），只收到一句「不可用」，自然选择重试——这是 token 白烧的直接原因。且该分支无日志。

3. **异常被吞**（`:489`）。
   `_run_connection` 的 `except Exception as e: logger.warning("[mcp-client] 连接 %s 失败: %s", name, e)` 用 `str(e)` 记 anyio ExceptionGroup，只打出「1 sub-exception」，子异常类型与堆栈全丢，无法定位断流原因（服务端关流 / 空闲超时 / 网络抖动）。失败分支同时清空 `conn.tools` 并 `_sync_runtime_tools()`（`:485-490`）。

## 建议修复

- `_reconcile_once` 对 `STATUS_FAILED` 增加退避自动重连（如 30s → 60s → 120s，上限 5 分钟；粒度受 `RECONCILE_INTERVAL=10s` 约束）。`_ServerConnection` 加 `failed_at` / `retry_count` 字段，`_run_connection` 失败处记时间戳，连接成功时清零。
- 短路文案改为明确告知「连接已断开，正在等待自动重连，重试本工具无效；请改用其他工具或等待」，让 LLM 停止重试；该分支补一条 warning 日志（含 server / tool 名），避免撞墙在日志里隐形。
- `:489` 改用 `traceback.format_exception(e)` 记录（Python 3.11+ 会展开 ExceptionGroup 子异常），或 `logging.exception`。

## 补充说明

- 手动重连入口已存在：`reconnect()`（`:669-686`）→ `_reconnect_async` 收割 → 下轮 reconcile 重建。日志中 15:01:17「已收割」+ 9 秒后重建即此路径。
  **注**：仅凭日志无法区分这次收割是手动 `reconnect` 还是配置指纹变更触发——两种路径日志相同。
- 前端轮询能从 `status_snapshot()`（`:617-652`）看到 `failed` 状态与 `error` 文案，但 agent 侧完全无感知。
- 回归位：`pytest tests/test_mcp_client.py tests/test_mcp_client_e2e.py tests/test_builtin_mcp_toggle.py -q`（原测试**未覆盖** failed 状态）+ `pytest tests/test_architecture.py -q`。

## 为何不是 MCP SDK 的问题

SDK 的 streamable-http 客户端在服务端关闭 SSE 流后抛 TaskGroup 异常并退出 transport 上下文，这是预期行为；问题在 doclens 侧没有恢复路径。（此判断为推断，未做 SDK 侧取证。）

## 修复记录（2026-12-14）

三处根因均已修复，另加一处排查时发现的隐蔽缺陷。

| # | 位置 | 修复 |
|---|---|---|
| 1 | `_reconcile_once` / `_ServerConnection` | failed 不再是终态：`RETRY_BACKOFF_BASE=30` → 60 → 120 → 240 → `RETRY_BACKOFF_CAP=300`（秒）退避自动重连。`_ServerConnection` 加 `failed_at` / `retry_count`；失败处记时间戳并计数，连接成功清零；计数跨重建继承（`_spawn(retry_count=)`），重连前走 `_reap` 兜底避免同 id 叠两条连接 |
| 2 | `_make_handler` | 短路文案按状态分派（`_unavailable_text`），一律明确「重试本工具无效」；**每个短路分支补 warning 日志**（旧实现完全静默，是排障困难主因） |
| 3 | `_run_connection` | 异常改用 `_describe_error()` 展开 ExceptionGroup 子异常类型与消息（写入 `conn.error`，前端可见），并附 `traceback.format_exception` 完整堆栈 |
| 4 | `_make_handler`（额外） | handler 改为**按 server_id 现查连接表**，不再闭包绑死建表时的 conn——自动重连会为同一 id 换新连接对象，旧 handler 若绑死旧对象，重连成功后仍会永远短路。连接已从表中摘除时返回「已下线」，绝不向失效 session 投递调用 |

超出 issue 范围的调整：调用超时与调用失败（连接仍 ok 时）的返回文案也补上「请勿原样重试」，同类撞墙模式一并堵住。

### 验证

- `tests/test_mcp_client.py`：新增 11 个用例（退避序列 / ExceptionGroup 展开 / 文案 / 退避未到期不重连 / 到期重连并继承计数 / 计数增长拉长退避 / 时间戳缺失兜底 / handler 四种短路 / 现查连接表）。36 → **47 passed**。
- `tests/test_mcp_client_e2e.py`：新增 `test_failed_server_auto_reconnects_after_backoff`，配新 fixture `tests/fixtures/mcp_flaky_server_fixture.py`（首次启动故意失败、第二次正常）——真实子进程验证「failed → 退避到期自动重连 → 工具恢复 → 计数清零 → 旧 handler 可正常调用」全链路。
- **守卫有效性已反向验证**：临时还原 HEAD 版 `mcp_client.py` 后该 e2e 即失败（无 `RETRY_BACKOFF_BASE`），随后恢复修复版。
- 三个 MCP 相关测试文件合计 **51 passed**。
- `tests/test_architecture.py` 有 1 个**既有**失败，与本次改动无关：`employees-section.ts:151` 注释里的 `#f7b928` 硬编码色（HEAD 已存在，改动前即失败）。

### 未做 / 遗留

- 未提交（用户未要求）；未重启应用——后端改动需重启才生效。
- 退避粒度受 `RECONCILE_INTERVAL=10s` 约束：30s 退避实际最坏 40s 后才重连。
- 未做 SDK 侧取证（issue 原文即标注为推断）。
