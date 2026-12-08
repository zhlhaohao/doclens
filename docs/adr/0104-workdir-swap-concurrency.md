# ADR-0104: 工作目录热切换的并发安全——无锁状态快照、两处已知缺口、空单例先发布

- 状态：已接受（**两处缺口已知且未消除**）
- 日期：2026-12-08（**补记**——ADR-0043 只讲流程，本篇补并发面）
- 关联决议：ADR-0043（工作目录热切换）、ADR-0102（swap 中间件 503 与豁免清单）、ADR-0088（索引咨询锁——reindex 撞锁语义）

> **为什么补记**：ADR-0043 描述热切换的**流程**（停组件 → 换单例 → 重建 → 起组件），
> 但**并发安全模型与两处已知缺口**零记录。其中一处（stop 返回值被忽略）恰好绕过了
> `worker_lifecycle` 专门防的「新旧消费者并存」。

## 决策

### 1. `_swap_state` 是 frozen dataclass 整体替换，读方无锁

`doclens/web_v2/deps.py:405-422`。

`_SwapState` 是 frozen dataclass，切换时**整体替换引用**（`_swap_state = _SwapState(swapping=True, target=target)`，:456）
而非改字段。读方（:418、:422）**不加锁**直接读引用——依赖「引用替换是原子的」+ frozen 保证读到的是一致快照。

**取舍**：读路径零开销（`/api/status` 等高频读），代价是写方必须整体替换、不能原地改字段。

### 2. 并发切换：非阻塞 acquire，撞上直接 409

`deps.py:454-455`：`if not _swap_lock.acquire(blocking=False): raise RuntimeError("切换进行中，请稍候")`。

**为什么不用阻塞等待**：切换可能持续数十秒（建索引），阻塞会让第二个请求挂住直到 HTTP 超时；
409 让前端能立即提示「稍候」。

### 3. 首次建库：先发布**空** IndexManager 单例，再后台建

`deps.py:504-543`。

冷启动时先发布一个空的 `IndexManager` 单例，建索引放后台线程。
期间请求看到空索引（`index_building=True`），而非挂起。

**取舍**：避免 POST 挂到 HTTP 超时；代价是切换/启动窗口内的请求可能看到空结果——
前端靠 `index_building` 标志提示。

### 4. 组件停止顺序与强引用保活

`deps.py:469-474`（切换路径）：

```python
stop_mcp_client()
stop_git_sync()
stop_diary_worker()
stop_vision_worker()
stop_watcher()
_reset_translate_service()   # AP-17：翻译单例冻结了 workdir，不重置则仍读写旧目录
```

注释（:469）：「在途生成/孤儿任务由强引用保活跑完」——**在途对话生成不停止**，
由 `chat_runner` 持强引用跑完（否则中途杀会丢已生成的回合）。

### 5. 回滚尽力而为

`deps.py:579-608`：切换失败尝试回滚；**回滚也失败则留在切换态，要求重启**——
不假装成功。

## 已知缺口（记录，不修）

### 缺口 1：stop_* 返回 False 被忽略（最严重）

`deps.py:470-474` 调用 `stop_mcp_client()` / `stop_git_sync()` / `stop_diary_worker()` /
`stop_vision_worker()` / `stop_watcher()` 时**全部忽略返回值**。

这些函数返回 `bool` 表示「线程是否真的退出了」（`worker_lifecycle` 的三态语义，见 ADR-0118）。
返回 `False`（旧线程未退出）时，切换仍继续置空单例——

**后果**：旧线程可能继续扫旧工作目录、写旧 sessions.db，与新实例**并存**。
这正是 `worker_lifecycle` 专门防的「新旧消费者并存」，但在热切换路径上没有闭合。

**为什么没修**：热切换的幂等性优先——若因某个组件没停干净就拒绝切换，用户会卡在中间态；
当前选择「继续切换 + 依赖组件自身的幂等停止」。**风险未消除**。

### 缺口 2：`old_workdir` 无锁读

`deps.py:459`：`old_workdir = _idx_manager.search_path if _idx_manager is not None else old_cwd`——
在 `_swap_lock` 内，但读的是**模块级全局** `_idx_manager`，而该引用可能正被另一个线程的
`reset_singletons` 置空。Python 的引用读取本身原子，但「读到非 None 后 `.search_path` 属性访问」
与另一线程的置空之间存在窗口。

### 缺口 3：`reset_singletons` 的 global 列表靠人肉对齐

`deps.py:360-395`：需要重置的模块级全局列在一个显式列表里——
AP-23 曾漏掉 `_mcp_client`（新增单例时忘记登记 = 旧实例泄漏）。
无机制保证「新增全局必须登记」。

## 后果

- **读路径无锁是刻意**：`/api/status` 等高频端点零锁开销。
- **409 而非阻塞**：前端可立即反馈，代价是并发切换时第二个请求失败。
- **空单例先发布**：启动/切换窗口内可能返回空结果，靠 `index_building` 标志让前端提示。
- **缺口 1 是真实风险**：热切换后若某组件没停干净，会出现新旧消费者并存
  （旧线程写旧目录 / 旧 sessions.db）。已知、未修、需在改动 `deps.py` 时留意。
- **验证**：`tests/test_deps_locks.py`（`TestIndexBuildDoesNotBlockAuthPath`、`TestSwapStateSnapshot`、
  `TestResetSingletons`、`TestIndexInitFailureMemory`、`TestIndexInitErrorResponse`）、
  `tests/test_workdir_config.py`、`tests/test_index_reload_race.py`。
  **缺口 1（stop 返回 False 的并存场景）无测试覆盖**。
