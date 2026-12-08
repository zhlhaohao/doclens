# ADR-0115: file_watcher 可靠性清单——七项修复与「不回合并 treesearch/watch.py」

- 状态：已接受
- 日期：2026-12-08（**补记**——修复分批落地于 2026-10，本篇事后记录）
- 关联决议：ADR-0020（变更检测流式化）、ADR-0088（索引咨询锁——reindex 撞锁）、ADR-0077（llm_trace 副作用）、ADR-0097（treesearch/watch.py 双实现）

> **为什么补记**：`doclens/file_watcher.py` 的模块 docstring 列了**七项可靠性修复**，
> 每一项都对应一次真实事故（atime 伪事件、llm_trace 空跑、reindex 撞锁丢账），
> 且明言「`treesearch/watch.py` 未同步这些修复」——零 ADR。

## 背景

宿主 watcher 与引擎 watcher 是**两套实现、刻意不合并**（`file_watcher.py:9-11` docstring）：

> doclens 侧已修复的可靠性问题（atime 伪事件去重 / 回调异常防护 / reindex 撞锁补账 /
> on_moved 基线 / 防抖锁 / 大小写排除 / 启动基线跳过）**treesearch 未同步**——以通用形态使用时如遇同类问题，
> 参考 `doclens/file_watcher.py`。

分工：`treesearch/watch.py` 是引擎自带的通用 watcher（不认宿主概念）；
`doclens/file_watcher.py` 是宿主特化版（知道数据目录 / `.planify` / 索引回调）。

## 决策：七项可靠性修复

### 1. atime 伪事件去重

`file_watcher.py:47,76-81`：

> modified（典型为 **atime 更新被 ReadDirectoryChangesW 当作修改**）

用 `(mtime_ns, size)` 快照去重——`prev == cur` 则丢弃事件。
Windows 上读文件会更新 atime，`ReadDirectoryChangesW` 把它当修改上报，
不去重会导致「读文件触发重索引」。

### 2. 启动建基线

`_init_baseline(search_path)`（:121）——启动时用各文件当前 `(mtime, size)` 建基线，
使后续 `on_modified` 能用 `prev == cur` 去重（§1 的前提）。

### 3. 排除目录：数据目录 + `.planify`（2026-10-27 llm_trace 事故）

`file_watcher.py:39-40,60-64`：

> 排除口径与索引器一致：数据目录（`.cortex` / `.doclens`）+ planify 运行时目录
> （`.planify`，llm_trace/tasks/team 等**每次 LLM 调用都写**——2026-10-27 …）

> planify 每次 LLM 调用写 `.planify/llm_trace/*.md`，若在知识库内会触发 watcher …
> **planify 是框架固定目录名，任何形态下都不是知识库内容**。

事故：llm_trace 写入触发 watcher 空跑 reindex，**检索 3s → 15s+**（ADR-0077 §8）。
排除规则：**任意路径段命中即排除**（:89）。

### 4. `on_moved` 必须给 dest 登记基线

移动/改名时，watcher 对目标路径**登记基线**——否则下一次 dest 的修改会被当「无基线的新文件」，
而 `_is_real_modification` 的去重依赖基线。

### 5. reindex 撞锁补账（`_pending_rerun`）

`_do_reindex` / `_on_reindex_complete`：reindex 撞索引咨询锁（ADR-0088）时记 `_pending_rerun`，
锁释放后补跑——否则**撞锁期间的文件变更会永久丢失**（watcher 以为已处理）。

### 6. 回调异常吞没

`_invoke_callback`：回调抛异常只记日志，**保住派发线程**——
一个坏回调不能让整个 watcher 线程死掉。

### 7. 递归 schedule + handler 层排除（取舍）

`FileWatcher.start`：递归 schedule 监控 + **在 handler 层做排除**（而非监控树级排除）。

**取舍理由**：监控树级排除会让 emitter 线程/fd 膨胀——每个目录一个 watcher 句柄，
大库上句柄数不可接受；handler 层排除虽然每次事件都要判断，但句柄数恒定。

### 补充：防抖锁与大小写排除

docstring 提到的「防抖锁 / 大小写排除」同属这批修复（Windows 路径大小写不敏感，
同一文件可能以不同大小写上报）。

## 后果

- **两套 watcher 刻意不合并**：引擎保持宿主无关；代价是**修复不同步**——
  `treesearch/watch.py` 以通用形态使用时需自行移植这些修复。
- **`.planify` 排除是框架名硬编码**：因为 planify 目录名固定，任何形态下都不是知识库内容。
- **handler 层排除的代价**：每次事件都要判断是否在排除集（O(路径段数)），换取句柄数恒定。
- **验证**：`tests/test_file_watcher_exclude.py`、`tests/test_file_watcher_robustness.py`、
  `tests/test_change_detection.py`、`tests/test_index_reload_race.py`。
  **atime 伪事件去重（Windows 特有）与 `on_moved` 基线在非 Windows 环境难测，覆盖不完整**。
