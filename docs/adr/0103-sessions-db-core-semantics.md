# ADR-0103: sessions.db 核心语义——schema 演进、连接生命周期、锁共享、坐标不变量

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0025（加星）、ADR-0026（压缩即事实）、ADR-0027（回退即事实）、ADR-0038（导出导入）、ADR-0047（备份恢复）、ADR-0052（删除对话对）、ADR-0062（会话搜索）、ADR-0067/0068（派活事件）、ADR-0105（回放规则细则）

> **为什么补记**：会话库是宿主的核心状态，0025/0027/0038/0047/0052/0062 各覆盖一个功能面，
> 但**schema 演进策略、连接生命周期、锁共享模型、seq 坐标不变量**这四条基础设施决策零 ADR。
> 它们各自带 AP 编号（AP-44 / AP-7 / AP-30），只存在于代码注释。

## 决策

### 1. Schema：4 表 6 索引

`doclens/web_v2/sessions_store.py:246-296` 的 `_SCHEMA`：

| 表 | 用途 |
|---|---|
| `sessions` | 会话主表（列表页数据源） |
| `session_items` | append-only 内容明细（回放数据源） |
| `rewind_snapshots` | 回退快照（环形上限 100） |
| `auth_sessions` | 登录会话（**跟随 workdir**，见 ADR-0108） |

6 个索引（:258-295）：`idx_sessions_type_updated`、`idx_items_session`、
**`idx_items_origin`**（表达式索引 `json_extract(payload,'$.origin_scope')`，:273-277）、
**`idx_items_kind`**（:278）、`idx_rewind_snap_session`、`idx_auth_sessions_expires`。

后两个是数字员工派活引入的（ADR-0067/0068）：`idx_items_origin` 用于「有 start 无 end」的派活定位，
注释（:276）说明首列是 `origin_scope` 表达式——`docs/db_schema.md` 仍写「4 索引」，已过期。

### 2. 迁移策略：无版本号，只加不改

`sessions_store.py:346-358`：

- `CREATE TABLE IF NOT EXISTS`（:247-296）；
- 缺列用 `PRAGMA table_info(sessions)` 探测后 `ALTER TABLE ADD COLUMN`（:351-357）；
- 存量 `mode='skill'` 回填用窗口函数，**幂等**（:362-378）。

**无 schema 版本号、无 down 迁移**。取舍：会话库是单机状态、迁移只有「加列」一种形态，
引入版本号反而增加不一致风险；代价是**无法删除列或改类型**（真要做需重建表）。

### 3. 连接生命周期：每操作新开连接并保证 close（AP-44）

`sessions_store.py:321-344`。

**为什么不用长连接**：旧版 32 处把连接句柄留给 GC，WAL 模式下句柄缓慢上涨（Windows 上句柄泄漏更明显）。
现行：每次操作新开连接 + `try/finally` 保证 close。

### 4. 锁共享：四个协作类共用一把 RLock 与同一 `_SessionDB`（AP-7）

`sessions_store.py:309-319,381-397`。

`SessionsStore` 与其协作类（items / rewind / auth 三个访问面）共享**同一把 RLock 与同一个 `_SessionDB` 实例**——
不各自开连接、不各自加锁。这保证了「seq 分配 + 写入 + 坐标重映射」的跨表原子性。

### 5. seq 分配：锁内同事务 `MAX(seq)+1`

`sessions_store.py:1016-1030`。在 RLock 内、同一事务中取 `MAX(seq)+1`——
避免并发 append 撞 seq（ADR-0104 的 `append_item_auto_seq` 是同一机制的数字员工侧）。

### 6. 坐标不变量：任何 seq 重排必须同事务 `shift_anchors`（AP-30）

`sessions_store.py:586-617`（`shift_anchors`）、:1745-1748（调用点）。

**不变量**：`rewind_snapshots.anchor_seq` 与 `origin_scope` 等坐标指向 `session_items.seq`。
任何改 seq 的操作（重排、后移、删除）**必须在同一事务内调用 `shift_anchors`** 同步修正坐标，
否则回退锚点会指向错误条目（ADR-0027 的回退会恢复到错误时点）。

### 7. 并非严格 append-only——三处原地修改

文档常称「append-only」，实际有三处例外（均刻意）：

| 操作 | 行为 | 位置 |
|---|---|---|
| `upsert_skill_contexts` | 原地 UPDATE payload **并整体后移尾部 seq** | :1715-1759 |
| `backfill_rewind_snapshot` | 改最新快照的 payload | :553-584 |
| `delete_turn` / `set_starred` / `update_title` | 物理删除 / 改 sessions 行 | :1493-1578 / :1242-1255 / :1233-1240 |

### 8. kind 是开放集合

`append_event`（:1032-1040）允许**任意自定义 kind**——数字员工派活留档依赖此（`assignment_start` /
`review` / `assignment_end` / `delivery` / `orchestration_notice`）。
回放层对未知 kind 天然忽略，因此扩展 kind 不需要改回放代码。

### 9. `type` 与 `mode` 的闭集差异

- `type` 是闭集 `search` / `chat`（:41-44）；
- `mode` 是**开放**的：`keyword` / `grep` / `skill` / **`employee`**（后者由 `employee_runner.py:53,1759` 写入）——
  `docs/db_schema.md` 未列 `employee`。

## 后果

- **迁移只能加列**：需要删列/改类型时得重建表（当前无此需求）。
- **每操作新开连接有开销**：但避免了句柄泄漏，WAL 下连接建立成本可接受。
- **RLock 粗锁**：所有会话操作串行——与 treesearch 的 AP-3 同源取舍（正确性 > 并发度）。
- **`kind` / `mode` 开放意味着文档永远滞后**：新增 kind 不需改代码，但 `docs/db_schema.md` 的「11 种」闭集表述是错的。
- **时间戳口径混存**：sessions 写 aware UTC，历史存量有 naive，读侧 `_parse_db_ts` 统一归一（:28-37）；
  但 **`auth_sessions` 仍写 naive `utcnow()`**（:410,433,464）——口径不一致，未修。
- **验证**：`tests/test_sessions_store_history.py`、`test_sessions_conn_lifecycle.py`、
  `test_sessions_ts_normalization.py`、`test_session_append_api.py`、`test_session_search.py`、
  `test_session_duplicate.py`、`test_session_detail_window.py`、`test_rewind.py`、`test_session_backup.py`。
  **迁移策略与 `shift_anchors` 坐标不变量无专门测试**。
