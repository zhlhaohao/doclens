# 自动化编排：定时/邮件触发的无人值守会话，队列调度与项目级配置

---
status: accepted
date: 2026-12-15
---

数字员工的派活入口此前只有主会话编排技能（ADR-0133）——需要人在场用 `ask_user_question` 确认派活卡、确认可数要求。本决议增加**自动化编排**：定时任务（单次 / 周期）与邮件轮询触发的运行，新建一个普通主会话在后台无人值守执行 `employee-orchestrator` 技能，并把「一次自动编排运行」纳入项目级持久化队列（并发上限可配）。自动化运行禁用用户交互，按自动模式指令自主选人、自行提取并直接派活。

## 决策

### 1. 一次自动编排运行 = 一个普通主会话的无人值守回合

- 每次触发新建会话（标题 `自动编排 · <名称/任务前 20 字>`，`mode="skill"`），出现在历史列表；回合结束后可在历史里回看完整对话与工具轨迹。
- 首条用户消息 = 任务指令原文（邮件触发 = 邮件**正文**，**不拼主题**——主题只用于关键词判定）。
- 编排技能后台注入：与手动斜杠调用同一条 hint 消息对（`<slash-skill-hint name="employee-orchestrator">` + Noted.），不改用户消息；`EmployeeChatExtension` 据历史自动激活五个编排工具。
- 回合装配复用主会话链路（`StreamingAgent` + `ChatEventEmitter(queue=None)` + `chat_runner` 登记 + `persist_round` + 技能会话提取式引文）。

### 2. 自动模式（禁用用户交互）

- 自动编排会话的工具表**不注册 `ask_user_question`**（`runtime.tools` 过滤掉；GUI 下该工具本来是强制保留的「唯一用户交互通道」）。
- 系统提示词追加自动模式指令：跳过「派活前须用户同意」与「可数要求逐条确认」——任务文本本身就是用户已下达的指令，编排者自主选人、从任务文本提取 `requirements` / `acceptance_criteria`、直接 `dispatch_employee`。
- 跨工作目录门禁（ADR-0021）在无交互渠道时本就 fail-closed（block），自动会话沿用。
- 等待派活结局的机制保证（`pending_work_check`，ADR-0067 修订）不变。

### 3. 队列与调度

- 队列单位 = **自动编排运行**（`automation_runs` 一行），不是员工派活。
- 并发上限 N（默认 1，项目级 `.env` 的 `CORTEX_AUTOMATION_MAX_CONCURRENT`）限制同时 `running` 的运行数；超出的 `queued` 等待，有空槽即出队。
- 周期任务上一次（排队中或运行中）未结束 → **跳过本轮**并记日志（同一定时任务不自我堆积）；错过的触发**丢弃不补**——启动时 `next_run_at <= now` 的周期任务只重算下次，单次任务标 `expired`。
- 重启：`running` 标 `interrupted`，`queued` 继续排队。
- 状态落在 `sessions.db` 新表（`automation_tasks` / `automation_runs` / `mail_processed`）——项目级、随工作目录走、与会话同库。

### 4. 邮件轮询

- `IMAP_*` 连接凭据（host/port/security/user/password/timeout）放**全局 `.env`**（与 `SMTP_*` 并列，机器级凭据）。
- **轮询开关 / 间隔 / 关键词 / 拉取天数**放**项目本地 `.env`**（`<数据目录>/.env`）：同机可跑多个实例，只有开了开关的实例查邮件。
- 每轮拉 INBOX 最近 N 天、发件人 ∈ {IMAP_USER, SMTP_FROM} 的邮件；**主题**命中任一关键词（默认 `工蜂,员工编排`）且 Message-ID 未处理过 → 邮件正文作为一次性任务入队；已处理 Message-ID 持久化去重（不依赖服务端已读状态）。
- 通知邮件：仅**邮件触发**的运行发送——入队时一封（任务摘要 + 排队位置/并发槽 + 当前运行中/排队任务列表），结束时一封（结局 + 会话 + 输出摘要 + 当前任务列表）。通知是旁路：SMTP 未配或发送失败只记日志 + 面板标记，不影响任务。
- 收件人 = 本人（`SMTP_FROM` 或 `SMTP_USER`）。

### 5. 管理面板

- 独立全屏视图 `#/automation`（`ViewId=automation`）；app-bar 用户菜单在「全局配置」同级增加「自动化」菜单项。
- 内容：定时任务增删改启停（下次执行时间）、并发上限、运行中/排队队列（可停止/取消/跳会话）、邮件轮询设置（开关/间隔/关键词/天数；未配 IMAP 时置灰提示）。

### 6. 配置归属

| 配置 | 位置 | 理由 |
|---|---|---|
| `IMAP_HOST/PORT/SECURITY/USER/PASSWORD/TIMEOUT` | 全局 `.env` | 机器级凭据，与 `SMTP_*` 同律 |
| `CORTEX_MAIL_POLL_ENABLED/INTERVAL_SECONDS/KEYWORDS/DAYS` | 项目本地 `.env` | 同机多实例各开各的（只让一个实例轮询） |
| `CORTEX_AUTOMATION_MAX_CONCURRENT` | 项目本地 `.env` | 每个知识库自己的队列并发 |
| 定时任务定义、队列、已处理邮件 | `sessions.db` 新表 | 项目级，随工作目录走 |

## 否决方案

- **把自动编排做成「直接调员工派活」**（绕开编排技能）：绕过 ADR-0133 唯一入口，失去多员工协作与动态串并行；自动模式改的是确认环节而非入口。
- **复用固定会话追加消息**：历史无法分辨每次运行；每次新建会话才可回看。
- **用 UNSEEN + 标已读去重**：多设备登录互相影响，旧邮件标未读会重跑。
- **错过触发逐次补齐**：停机几天后一口气排多份，噪声大。
- **把轮询开关放全局 `.env`**：同机多实例会抢着查同一邮箱。
- **通知失败则取消任务**：通知是旁路，不应阻塞派活。
- **新建单独的自动化数据库文件**：任务与运行本就该跟会话同库（同一工作目录生命周期）。

## 后果

- ADR-0133 的「派活唯一入口 = 编排技能」**未被推翻**：自动运行仍是加载编排技能后的主会话，只是确认环节被自动模式跳过（需在无交互场景自行提取 requirements）。
- 新增 `automation_store` / `automation_runner` / `api/automation.py` / 前端 `automation-view.ts`；`config.py` 新增 `IMAP_*` 键；`sessions_store._SCHEMA` 新增三张表（`CREATE TABLE IF NOT EXISTS`，无迁移步骤）。
- 验证：`tests/test_automation.py`（调度计算、队列并发、周期跳过、重启状态、邮件识别与正文提取、自动模式工具过滤、通知内容、API 映射）、前端 `tests/automation-view.spec.ts`、`test_architecture.py`。
