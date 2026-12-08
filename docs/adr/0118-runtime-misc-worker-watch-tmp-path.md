# ADR-0118: 运行时杂项——worker 三态、watch 前沿节流、临时工作区、路径越权 404

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇汇总）
- 关联决议：ADR-0104（热切换并发——缺口 1 正是绕过了 worker 三态）、ADR-0115（file_watcher）、ADR-0049（文件页整机浏览）、ADR-0037（运行情况面板）

> **为什么补记**：四组互不相关但都**反直觉且带事故背景**的运行时决策，零 ADR：
> worker 停止的第三态（AP-43）、watch 的前沿节流无尾沿（AP-5）、
> 临时工作区只靠提示词引导、路径越权报 404 而非 403。

## 一、worker 生命周期三态（AP-43）

`doclens/worker_lifecycle.py:1-17` docstring 记着**常见错误**：

> 常见错误：`stop()` 里 `join(timeout)` 超时后无条件把 `_thread` 置 None 并 `_running = False`——
> 线程其实还在跑（**在途视觉调用 5-60s、git push 120s 必然超时**），随后 `start()` 又会起第二条线程：
> **新旧消费者并存**，旧线程把产物写回旧 `index_path`、两条 MCP loop 并发改同一张连接表。

### 决策

模块只做两件事，四个 worker（vision / diary / git_sync / translate）与 mcp_client 共用：

| 原语 | 作用 |
|---|---|
| `join_thread(thread, timeout)` | join 后**报告线程是否真的退出**（不假装停了） |
| `WorkerStopState` | 把「停止中」显式化为第三态：`running` / `stopping` / `stopped`；**`start()` 在 `stopping` 态必须拒绝**，而不是当已停止 |

**注意**：ADR-0104 的缺口 1 正是这个三态在热切换路径上**未被遵守**——
`deps.py:470-474` 调 `stop_*()` 时忽略返回值。

## 二、watch_broker 前沿节流，无尾沿补发（AP-5）

`doclens/web_v2/watch_broker.py:15-19,32-33,44`：

- `_THROTTLE_SEC = 0.2`——窗口内**同事件类型至多入队一次**；
- **仅前沿**：窗口内第一条放行，其余**直接丢弃，无尾沿补发**；
- `broadcast(..., immediate=True)` **跳过节流**——用于 reindex 完成、git 同步等状态机边沿（:19）；
- `_recent: deque(maxlen=_RECENT_MAX)`（:44）——近期变化缓冲，deque 自动淘汰最旧；
- `subscribe` / `unsubscribe` 必须在 **loop 线程**上调用（SSE 端点请求生命周期内，:9）。

### 取舍

**为什么无尾沿可行**：`status` 事件是**全量快照**——丢中间帧不丢信息（最后一帧即最新状态）；
状态机的**边沿**（「完成了」）靠调用方传 `immediate=True` 保证不丢。

**已知缺口**：客户端队列**无 maxsize**（`subscribe`），慢客户端无背压——队列会无限增长。

## 三、临时工作区：工具层不做硬重定向

`doclens/web_v2/tmp_workspace.py:1-27`：

- 目录 = `<workdir>/<数据目录>/tmp/<session_id>/`——位于**已被索引器/watcher 排除**的数据目录下；
- `SESSION_ID_RE = ^[\w.-]+$` + **不能是纯点号**（`.` / `..` / `...`）——防路径穿越；
- 启动时 / 会话删除时清理。

### 关键取舍（docstring :10-11）

> 注意：写文件行为的引导由 **system prompt 完成**（`planify/streaming/runner.py` 的 `run_stream` 注入 Temporary Files 段），
> **工具层不做硬重定向**。

即：AI 写临时文件靠提示词引导到 `tmp/`，而不是在 `write_file` 层强制重定向。
**为什么**：硬重定向会破坏「用户明确要求写到某处」的合法性；且工具层不知道「哪个是临时文件」。

## 四、路径越权报 404 而非 403

`doclens/web_v2/path_safety.py:25-44`：

```python
try:
    candidate.relative_to(base_abs)
except ValueError:
    raise CortexAPIError(404, "FILE_NOT_FOUND", "路径越权")
```

**为什么 404 而非 403**：403 会确认「该路径存在但无权限」——泄露目录结构；
404 让越权探测与「文件不存在」不可区分。

配套：

- 路径长度上限 `MAX_PATH_LEN`（255）→ 超限报 **400** `INVALID_PATH`；
- `is_protected`：任何路径组件以 `.` 开头即受保护（:38-44）；
- ADR-0049 修订后：`validate_name` **允许点文件**、`compute_writable` 回归纯 `os.access`、
  `base` 参数仅为签名兼容保留（:66-103）。

**潜在问题（未验证）**：`relative_to` 是**纯词法且大小写敏感**——Windows 上 `base` 与已解析路径
大小写不同时会误判越权（把合法路径当 404）。需真机确认。

## 五、runtime_vitals 错误计数

`doclens/web_v2/runtime_vitals.py`（ADR-0037 已覆盖面板，此处补计数口径）：

- 错误数 = **包装 logging 记录工厂**计数 ERROR+，随进程生灭；
- **否决「grep 日志文件」**——日志文件跨进程/跨重启，计数口径不一致；
- `psutil` 可选，缺失不 crash。

## 后果

- **worker 三态是并发正确性基础**：忽略 `join_thread` 返回值 = 允许新旧消费者并存（ADR-0104 缺口 1）。
- **watch 无尾沿是刻意**：依赖「status 是全量快照」这个前提；若将来新增增量事件类型，必须重新评估。
- **临时工作区靠提示词**：AI 可能不遵守（写到知识库根目录），需靠提示词质量与用户监督。
- **404 隐藏目录结构**：代价是用户看到「文件不存在」而实际是越权（排障时需看日志）。
- **验证**：`tests/test_worker_lifecycle.py`、`tests/test_watch_broker_throttle.py`、
  `tests/test_tmp_workspace.py`、`tests/test_runtime_info.py`、`tests/test_max_dir_files.py`。
  **`path_safety.py` 无对应测试**（CLAUDE.md:192 把它列入运行时回归行，但该行测试清单里没有它）。
