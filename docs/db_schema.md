# sessions.db 数据库结构

> 位置：workdir 的 `<数据目录>/sessions.db`（开发模式 `.cortex/sessions.db`，发行版 `.doclens/sessions.db`）；由 `SessionsStore` 管理（`doclens/web_v2/sessions_store.py`），自动化编排三表 DDL 由 `automation_store.py` 提供并并入 `_SCHEMA`。
> schema 定义见 `_SCHEMA`（sessions_store.py:246-344，`:344` 拼入 `AUTOMATION_SCHEMA`）。共 **7 张表 + 8 个显式索引**（另有 SQLite 内部的 `sqlite_sequence` 与 TEXT PK 的 `sqlite_autoindex_*`）。
> 决策背景见 ADR-0103（schema 演进 / 连接生命周期 / 锁共享 / seq 坐标不变量）、ADR-0105（回放规则）与 ADR-0138（自动化编排）。

## 1. `sessions` —— 会话主表（列表页数据源）

| 字段 | 类型 | 用途 |
|------|------|------|
| `id` | TEXT PK | 会话 id，ULID（`POST /api/sessions` 时生成） |
| `type` | TEXT | 会话类型：`"search"` / `"chat"`（**闭集**，`sessions_store.py:40-42`） |
| `title` | TEXT | 标题（search=关键词；chat=首条消息前 60 字）。上限 `SESSION_TITLE_MAX=1000`（`sessions_store.py:354`），截断在 API/复制处 |
| `preview` | TEXT | 预览文本（首条消息前 100 字），列表页展示。数字员工会话写 `task[:120]` |
| `mode` | TEXT 可空 | search：`"keyword"`/`"grep"`；chat 技能会话与自动化运行会话：`"skill"`（后端据此切换提取式引文策展）；**数字员工会话：`"employee"`**（`employee_runner.py:55,2395`）；其余 NULL。**mode 是开放集合**，非闭集 |
| `created_at` / `updated_at` | TEXT | ISO 时间戳。写入侧为 aware UTC，但**历史存量有 naive**，读侧 `_parse_db_ts` 统一归一（`sessions_store.py:28-37`）；`updated_at` 用于列表排序置顶 |
| `message_count` | INTEGER | 消息条数（回退后按存活条目重算），列表页展示 |
| `starred` | INTEGER | 加星标志（2026-09-17）：置顶排序（`starred DESC, updated_at DESC`）+ 删除保护（DB/API 层拒绝删除加星会话）。**加星刷新 `updated_at`、取消不刷新**（2026-10-28 调整，`sessions_store.py:1366-1379`） |

索引 `idx_sessions_type_updated(type, updated_at DESC)`：按类型过滤 + 时间倒序的列表查询。

## 2. `session_items` —— 会话内容明细表（对话回放数据源）

| 字段 | 类型 | 用途 |
|------|------|------|
| `id` | INTEGER 自增 PK | 行 id |
| `session_id` | TEXT FK → sessions(id) | 所属会话，`ON DELETE CASCADE`（删会话连带删明细） |
| `seq` | INTEGER | 会话内序号，保证回放顺序 |
| `kind` | TEXT | 条目种类（**开放集合**，见下表；`append_event` 允许任意自定义 kind，`sessions_store.py:1090-1098`） |
| `payload` | TEXT | JSON 字符串，具体内容（如 `{"content": "..."}`） |
| `created_at` | TEXT | 写入时间 |

索引 3 个：

- `idx_items_session(session_id, seq)`：按会话取有序明细；
- `idx_items_origin(json_extract(payload,'$.origin_scope'), kind)`：**表达式索引**（`sessions_store.py:273-277`），
  用于数字员工派活定位（「有 start 无 end」的派活），ADR-0067/0068；
- `idx_items_kind(kind)`（`sessions_store.py:278`）：按 kind 定位（派活留档扫描）。

`kind` 全集与回放语义（`get_chat_history` 回放投影按以下规则消费）：

> **kind 不是闭集**：下表是**后端有生产者的 15 种** + 保留给 search 快照的 `result`（当前后端无写入点，PATCH `/sessions/{id}/items` 等仍可写入）；
> `append_event` 是公共入口、允许任意 kind，**回放层对未知 kind 天然忽略**（无需改回放代码即可扩展）。

| kind | 写入时机 | 回放语义 |
|------|----------|----------|
| `message_user` | 用户消息（后端唯一生产者，幂等） | 活消息 |
| `message_ai` | 轮末统一落库的策展展示文本 | 展示层用；不进模型上下文 |
| `message_ai_raw` | 旧链路模型原始输出 | raw_messages 缺失时的回放兜底 |
| `raw_messages` | 轮末真实请求逐字节快照 | **回放首选来源**（跨轮 prompt 前缀缓存的前提） |
| `tool_trace` | 工具调用链（旧链路） | 回放兜底（只落已配对调用） |
| `result` | search 会话的搜索结果快照 | 不进对话回放 |
| `usage` | 每次 LLM 调用一条 | 不进上下文；会话信息弹窗累计命中率 |
| `compacted` | 压缩发生轮（ADR-0026） | 从最后一个压缩边界起清空前缀，之前条目不再进模型请求 |
| `microcompact` | 微压缩轮（ADR-0026） | 按 payload 的 tool_use_id 清单把旧工具结果重放为 "[cleared]" |
| `rewound` | 用户回退（ADR-0027） | 锚点后死段（多边界并集）从展示与回放中剔除 |
| `skill_context` | 技能正文/提示注入轮 | 压缩边界感知的技能注入持久化；回放为 user + `"Noted."` 对（`sessions_store.py:2218-2224`） |
| `assignment_start` | 数字员工派活开始（ADR-0067） | 派活留档；`payload.origin_scope` + `request_id` 是幂等真相源 |
| `review` | 数字员工评审回合 | 评审结果留档 |
| `assignment_end` | 数字员工派活结束 | 「有 start 无 end」= 进行中（跨进程可见性，ADR-0116） |
| `delivery` | 员工申报交付 | 申报路径（ADR-0072 计数对象优先取申报文件） |
| `orchestration_notice` | 编排级联停止通知 | 主回合结束级联停派活（`employee_chat_extension.py:157`） |

> 展示层与上下文层分离：`message_ai`（策展文本）给前端展示；`raw_messages`（+兜底 `message_ai_raw`/`tool_trace`）供下一轮 LLM 上下文回放。

> **回放抑制规则**（ADR-0105）：含 `raw_messages` 或 `compacted` 的轮**不再用** `tool_trace` / `message_ai_raw` 兜底
> （`sessions_store.py:2187-2192`）——前者才是真实请求内容，用兜底会让回放前缀与真实请求分叉、破坏 prompt 前缀缓存。
> 回放前经 `_sanitize_tool_pairing`（:96-142）剥孤儿 `tool_result`、连续同角色**不插填充**
> （2026-11-25 事故：合成的 `"(interrupted)"` 占位被模型模仿，`_is_interrupted_placeholder` :152-169 / `_append_paired` :172-188 现按精确形态剔除存量）。

## 3. `rewind_snapshots` —— 回退快照表（ADR-0027，2026-09-19）

每轮对话开始时固化「锚点时刻被跟踪文件的备份映射」，供回退恢复规划。环形上限 100 条/会话（驱逐最旧，孤儿备份文件随之清理）。

| 字段 | 类型 | 用途 |
|------|------|------|
| `id` | INTEGER 自增 PK | 行 id |
| `session_id` | TEXT FK → sessions(id) | 所属会话，`ON DELETE CASCADE` |
| `anchor_seq` | INTEGER | 锚点条目序号 |
| `payload` | TEXT | JSON：`{"tracked_file_backups": {路径: {backup_file_name, version, skipped_reason?}}}` |
| `created_at` | TEXT | 写入时间 |

索引 `idx_rewind_snap_session(session_id, anchor_seq)`。备份实体文件存 `{数据目录}/rewind/{session_id}/`，随会话删除级联清理。

## 4. `auth_sessions` —— 登录会话表（Web UI 鉴权）

> **跟随 workdir**：登录会话存在工作目录下的 sessions.db 里，而密码哈希存**全局** `.env`
> ——**切换工作目录 = 全员登出**（ADR-0108 §5）。

| 字段 | 类型 | 用途 |
|------|------|------|
| `token` | TEXT PK | 登录 token（Cookie 携带） |
| `created_at` | TEXT | 签发时间 |
| `expires_at` | TEXT | 过期时间（默认 24h，滑动续期：剩余 >23h 时不写库节流，`_AUTH_TOUCH_REFRESH_THRESHOLD=23h`，`sessions_store.py:347`） |

索引 `idx_auth_sessions_expires(expires_at)`：过期清理扫描。

**时间戳口径不一致（未修）**：本表仍写 **naive `utcnow()`**（`sessions_store.py:468,491,522`），
与 sessions / session_items / automation_* 的 aware UTC 口径不同——见 ADR-0103 后果段。

## 5. `automation_tasks` —— 自动化定时任务定义（ADR-0138）

> DDL 在 `AUTOMATION_SCHEMA`（`sessions_store.py:300-342`），由 `_SCHEMA` 拼入；`automation_store._connect()` 每次连接也幂等执行该 DDL（`automation_store.py:74-85`）。
> 本节三表时间戳统一为 **UTC ISO 秒精度 `+00:00`**（`automation_store.now_iso` :54-56）。`automation_store` 连接只开 `PRAGMA foreign_keys=ON`（:82），不显式设 journal_mode（沿用库文件既有 WAL）。

| 字段 | 类型 | 默认 | 用途 |
|------|------|------|------|
| `id` | TEXT PK | — | 任务 id，ULID |
| `name` | TEXT | — | 任务名 |
| `instruction` | TEXT | — | 任务指令正文 |
| `schedule_kind` | TEXT | — | 调度类型，闭集 `once` / `daily` / `weekly` / `hourly` / `interval`（`automation_runner.SCHEDULE_KINDS` :31） |
| `schedule_json` | TEXT | — | 调度参数 JSON（几点/周几/间隔小时数等），按本机本地时区解释 |
| `next_run_at` | TEXT 可空 | NULL | 下次到期时间；NULL = 不调度 |
| `last_run_at` | TEXT 可空 | NULL | 上次触发时间 |
| `enabled` | INTEGER | `1` | 启用标志（1/0） |
| `expired` | INTEGER | `0` | 已过期标志（1/0）；`once` 到期后置 1 |
| `created_at` / `updated_at` | TEXT | — | 创建 / 更新时间 |

无二级索引。到期查询条件：`enabled=1 AND expired=0 AND next_run_at<=now`（`automation_store.py:209-219`）。

## 6. `automation_runs` —— 自动化运行队列与留档（ADR-0138）

| 字段 | 类型 | 默认 | 用途 |
|------|------|------|------|
| `id` | TEXT PK | — | 运行 id，ULID |
| `task_id` | TEXT 可空 | NULL | 来源定时任务 id（**无 FK**）；邮件触发时为 NULL |
| `origin` | TEXT | — | 来源，闭集 `"schedule"` / `"mail"` |
| `title` | TEXT | `''` | 运行标题 |
| `instruction` | TEXT | — | 运行时指令快照 |
| `mail_message_id` / `mail_subject` | TEXT 可空 | NULL | 邮件触发时的 Message-ID / 主题 |
| `status` | TEXT | — | 闭集 `queued` / `running` / `completed` / `failed` / `stopped` / `interrupted` / `canceled`（`automation_store.py:231-237`）；活跃态 = queued + running |
| `session_id` | TEXT 可空 | NULL | 关联 chat 会话 id（自动化主会话 `mode='skill'`，`automation_runner.py:514`；**无 FK**，会话删除不级联删运行留档） |
| `outcome` / `error` | TEXT | `''` | 结果摘要 / 错误信息 |
| `notice_created` / `notice_finished` | TEXT | `''` | 创建/完成通知邮件消息 id（防重复通知） |
| `created_at` | TEXT | — | 入队时间 |
| `started_at` / `finished_at` | TEXT 可空 | NULL | 开始 / 结束时间 |

索引 2 个：`idx_automation_runs_status(status, created_at)`（按状态列出）、`idx_automation_runs_task(task_id, status)`（周期任务上一轮未结束判定 `active_run_for_task`）。启动对账把残留 `running` 标为 `interrupted`，`queued` 继续排队。

## 7. `mail_processed` —— 已处理邮件去重（ADR-0138）

| 字段 | 类型 | 默认 | 用途 |
|------|------|------|------|
| `message_id` | TEXT PK | — | 邮件 Message-ID |
| `subject` | TEXT | `''` | 邮件主题 |
| `processed_at` | TEXT | — | 处理时间 |
| `run_id` | TEXT 可空 | NULL | 对应 `automation_runs.id`（**无 FK**） |

写入用 `INSERT OR REPLACE`；无二级索引。

## 迁移逻辑（`_init_schema`，老库自动升级）

1. `executescript(_SCHEMA)`：7 张表 + 8 个显式索引全部 `CREATE ... IF NOT EXISTS` 幂等补建（含 `rewind_snapshots`、`auth_sessions` 与 automation 三表）。
2. 旧库 `sessions` 无 `mode` 列 → `ALTER TABLE` 补 `mode TEXT`（:399-401）；无 `starred` 列 → 补 `starred INTEGER NOT NULL DEFAULT 0`（:402-406）。
3. **存量技能会话回填 `mode='skill'`**（:414-436，每次启动跑、幂等）：`type='chat' AND (mode IS NULL OR mode='')` 且满足任一证据（`ROW_NUMBER()` 窗口取首条）：
   - 首条 `message_user` 的 `content LIKE '[调用技能:%'`；
   - 会话内存在 `kind='skill_context'` 条目（2026-12-11 新增证据：覆盖 `/技能名` 斜杠调用形态，其首条消息不带 `[调用技能:` 前缀）。

**无 schema 版本号、无 down 迁移**——只有「加表 / 加索引 / 加列」形态（ADR-0103 §2）。
代价：**无法删表、删列或改类型**（真要做需重建表；已删除旧功能如 `job_definitions`/`job_runs` 的表会在老库中残留为 0 行孤儿表，当前代码不再读写）。

## 其他

- 连接参数：`journal_mode=WAL` + `foreign_keys=ON`
- 全表读写走 `threading.RLock` 保证线程安全——**各协作类共享同一把 RLock（`_SessionDB` 持有，:366）与同一实例**（AP-7，`_StorePart._lock` :450-451）
- **每次操作新开连接并保证 close**（AP-44，:370-392）——旧版把句柄留给 GC，WAL 下句柄缓慢上涨
- `seq` 在锁内同事务取 `MAX(seq)+1`（:1067-1088）；**任何 seq 重排必须同事务调 `shift_anchors`** 修正坐标（AP-30，:644-675）
- **并非严格 append-only**：三处原地修改——`upsert_skill_contexts`（UPDATE payload 并整体后移尾部 seq，:1787-1883）、
  `backfill_rewind_snapshot`（:611-642）、`delete_turn`（物理删除，:1617-1702）

---

# index.db 数据库结构

> 位置：`{search_path}/.cortex/index.db`（开发模式；发行版为 `.doclens/index.db`，`doclens/index_manager.py:41`）。
> 由 TreeSearch 的 FTS 存储层管理（建表在 `treesearch/fts.py:508-662`）。
> 同目录还有 `images/`（解析出的图片落盘）和 `pst_attachments/`（PST 附件落盘，ADR-0005）两个伴生目录。
> 共 **7 张业务表**（其中 `fts_nodes` 为 FTS5 虚表，无 FTS5 时降级为普通表；启用 FTS5 时另有 `fts_nodes_config/_content/_data/_docsize/_idx` 5 张 FTS5 影子表由引擎自动维护）。
> 连接参数：`PRAGMA journal_mode=WAL` + `synchronous=NORMAL`（`fts.py:514-515`）；
> 每次索引结束 `wal_checkpoint(TRUNCATE)` 防 WAL 涨到多 GB（:2756-2767）。
> 并发模型见 ADR-0086（单连接 + RLock 粗锁），schema 演进见 ADR-0087（指纹体系四层）。

## 1. `nodes` —— 节点元数据表（结构化过滤字段）

| 字段 | 类型 | 用途 |
|------|------|------|
| `node_id` | TEXT | 节点 id（文档树中的结构节点） |
| `doc_id` | TEXT | 所属文档 id，与 node_id 组成联合主键 |
| `title` | TEXT | 节点标题（标题/函数名等） |
| `summary` | TEXT | 节点摘要 |
| `depth` | INTEGER | 树深度 |
| `line_start` / `line_end` | INTEGER | 源文件行号范围（跳转定位用） |
| `parent_node_id` | TEXT | 父节点 id（树结构） |
| `content_hash` | TEXT | 内容哈希（增量索引判变更） |

主键 `(doc_id, node_id)`；索引 `idx_nodes_doc_id(doc_id)`。

## 2. `fts_nodes` —— 全文检索表（FTS5 虚表，搜索核心）

| 字段 | 类型 | 用途 |
|------|------|------|
| `node_id` | TEXT UNINDEXED | 节点 id（不索引，仅回查关联） |
| `doc_id` | TEXT UNINDEXED | 文档 id（不索引） |
| `title` | TEXT | 标题（参与全文索引） |
| `summary` | TEXT | 摘要（参与全文索引） |
| `body` | TEXT | 正文（参与全文索引；中文经 jieba 预分词后以空格分隔存储） |
| `code_blocks` | TEXT | 代码块（参与全文索引） |
| `front_matter` | TEXT | 前置元数据（参与全文索引） |

分词器：`unicode61 remove_diacritics 2`。**无 FTS5 的环境降级为同列普通表** + `idx_fts_nodes_doc_id(doc_id)` 索引，搜索走 LIKE（`like_search`）。

## 3. `documents` —— 文档元数据表（含树结构持久化）

| 字段 | 类型 | 用途 |
|------|------|------|
| `doc_id` | TEXT PK | 文档 id |
| `doc_name` | TEXT | 文档名 |
| `doc_description` | TEXT | 文档描述 |
| `source_path` | TEXT | 源文件路径（相对 workdir） |
| `source_type` | TEXT | 源类型（md/pdf/docx/pst 等） |
| `structure_json` | TEXT | 文档树结构 JSON（整棵树持久化于此） |
| `node_count` | INTEGER | 节点数 |
| `index_hash` | TEXT | 索引哈希 |
| `page_starts` | TEXT | PDF 页表 JSON（每页起始行号数组，ADR-0031 搜索命中跳页依据；存量库 ALTER 补列） |

索引 2 个：

- `idx_documents_source_path(source_path)`（万级文档集性能索引）；
- **`idx_documents_node_count(node_count)` 覆盖索引**（`fts.py:658-660`）——
  单列覆盖 `node_count` 统计/过滤查询（ADR-0099 §2）。

## 4. `index_meta` —— 增量索引元数据（替代旧 `_index_meta.json`）

| 字段 | 类型 | 用途 |
|------|------|------|
| `source_path` | TEXT PK | 源文件路径 |
| `file_hash` | TEXT | 文件哈希，增量索引时比对决定是否重建 |

## 5. `failed_files` —— 解析失败追踪表（连续失败自动跳过）

| 字段 | 类型 | 用途 |
|------|------|------|
| `source_path` | TEXT PK | 源文件路径 |
| `fail_count` | INTEGER | 连续失败次数（默认 1） |
| `last_error` | TEXT | 最近一次错误信息 |
| `last_fail_time` | REAL | 最近失败时间（Unix 时间戳） |
| `file_hash` | TEXT | 失败时的文件哈希（文件变更后重试） |

## 6. `vision_queue` —— 图像解析队列（占位先行，后台 vision worker 串行消费）

| 字段 | 类型 | 用途 |
|------|------|------|
| `source_path` | TEXT PK | 图像文件路径 |
| `rel_path` | TEXT | 相对路径 |
| `status` | TEXT | `pending` / `processing` / `done` / `failed` |
| `attempts` | INTEGER | 尝试次数 |
| `model` | TEXT | 使用的视觉模型 |
| `last_error` | TEXT | 最近错误 |
| `updated_at` | REAL | 更新时间（Unix 时间戳） |

工作方式：图像文件先入库占位，后台 vision worker 串行消费并**原地替换**占位内容。

> **`model='manual'` 哨兵行（ADR-0091）**：用户手动给图像写备注后，该队列行 `model` 置为 `'manual'`，属于**用户数据而非缓存**——
> 文件变更触发的重新入队（`ON CONFLICT ... WHERE model != 'manual'`，`fts.py:766-772`）、待处理领取（:784,791）、`vision_clear` 清理（:834）与模型切换重排（:854）全部跳过 manual 行，永不被覆盖。

## 7. `pst_email_meta` —— PST 邮件元数据（ADR-0005）

每封派生邮件文档一行，供物理 PST 的邮件列表分页查询（主题/发件人/日期/文件夹 + 附件下载清单）。

| 字段 | 类型 | 用途 |
|------|------|------|
| `doc_id` | TEXT PK | 派生邮件文档 id |
| `pst_path` | TEXT | 所属物理 PST 文件路径 |
| `entry_id` | TEXT | PST 内部条目 id |
| `subject` | TEXT | 邮件主题 |
| `sender` | TEXT | 发件人 |
| `date` | TEXT | 日期 |
| `folder` | TEXT | PST 内文件夹 |
| `attachments_json` | TEXT | 附件清单 JSON（默认 `[]`） |

索引 `idx_pst_email_meta_pst(pst_path)`：按 PST 文件分页查其邮件列表。

## 检索链路备注

- 搜索：`fts_nodes`（FTS5 MATCH，BM25 排序）→ 关联 `nodes` 取行号/层级 → `documents` 取路径与树结构；FTS 无结果时降级 ripgrep（`doclens/ripgrep.py`）
- 增量索引：`index_meta.file_hash` + `nodes.content_hash` 双层判变更；`failed_files` 防反复重试坏文件

