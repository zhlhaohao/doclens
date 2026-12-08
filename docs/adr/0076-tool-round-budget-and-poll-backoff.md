# ADR-0076: 工具轮次预算三机制 + 纯轮询退避 + 回合退出护栏（框架中性契约）

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地于 2026-10~11，本篇事后记录）
- 关联决议：ADR-0048（插话——插话轮不计预算）、ADR-0033（对话式提问降级）、ADR-0061（兜底切换）、ADR-0082（子代理/teammate 侧对应机制）

> **为什么补记**：`StreamingConfig` 里有一整组**宿主可注入的中性契约**（轮次预算、交卷契约、轮询退避），
> 各自对应真实事故与取舍，却只有 ADR-0048 顺带一句「插话轮不计预算」。三份测试
> （`test_tool_round_budget.py` / `test_required_terminal_tool.py` / `test_interjection.py`）无对应决策文档。

## 背景

长任务 agent 的三类失控形态：

1. **无界工具循环**：模型反复检索不收敛，烧 token 直至撞上下文硬上限；
2. **热轮询空转**：后台任务在跑时，模型每轮 `check_background` 一次——每轮都是真实 LLM 往返，
   无等待则长任务期间纯烧 token（2026-10 P3 止血项）；
3. **提前交卷**：后台任务仍在跑，模型却给出纯文字终答并结束回合——用户以为完成了，实际后台还在写文件。

另有宿主侧的结构化需求（数字员工评审回合必须以 `submit_review` 交卷），需要框架级的「不交卷不算回合结束」机制，
而不是提示词里的愿望。

## 决策

### 总纲：默认不限，保持框架中性

`StreamingConfig` 的预算字段全部默认 `None`（`types.py:458-480`），注释写死立场：
「工具轮次兜底（默认 None = 不限，保持框架中性；由宿主按场景注入）」
「与 `interrupt_event` 完全独立：不 set event、不 break 循环，只引导/强制收尾」（:456-457）。

### 1. 三机制：软阈值 / 硬阈值 / 同参早警

| 机制 | 字段 | 触发 | 行为 | 位置 |
|---|---|---|---|---|
| 软阈值 | `max_tool_rounds` + `tool_round_limit_reminder` | `tool_rounds > max_tool_rounds` | 每轮注入「停止工具、如实作答」`<system-reminder>` | `runner.py:1186-1233` |
| 硬阈值 | `force_answer_rounds` + `force_answer_keep_tools` | `tool_rounds >= force_answer_rounds`（非交卷阶段） | 以 `tools=[]`（或仅保留名单）强制终答 → 压缩 → `emit_done` | `runner.py:1125-1158` |
| 同参早警 | `_IDENTICAL_ROUNDS_LIMIT = 3`（`runner.py:72`） | 连续 3 轮 `(工具名, sort_keys JSON)` 签名相同 | 立即注入针对性死循环提醒，**不等软阈值**；**不抑制本轮工具执行** | `runner.py:1159-1185` |

- 软阈值文案：宿主 `tool_round_limit_reminder` 优先，否则用中性默认（:1186-1196）。
- 硬阈值保留名单 `force_answer_keep_tools` 的存在理由：「硬阈值的本意是『别再查了』，不是『禁止交卷』」
  （`types.py:461-463`）；`None`/空 = 全部置空（旧行为）。
- 有 `required_terminal_tool` 时硬阈值不直接终答，而是**切到交卷阶段**并追加「调查工具额度已用尽」提醒（:1134-1147）。
- 同参计数在等待轮重置为 1 且清签名（:1162-1164）——等待不是死循环。

### 2. 纯轮询轮不计预算 + 指数退避

**等待 ≠ 检索不收敛**（`runner.py:64-67`）。纯轮询轮（全部为 `check_background` 且输出以
`RUNNING_PREFIX` 打头，`_is_pure_poll_round` :112-117）**不计入 `tool_rounds`**（:1118-1120），
否则长后台任务会把自己的预算耗光。

退避（:726-796）：`consecutive_poll_rounds > 0` 时等待 `_poll_backoff_s` = `min(initial * 2**(n-1), max)`
（:102-109，默认 5s→30s，`types.py:18-19`；`initial<=0` 关闭）。

等待实现有两处刻意取舍：

- 无插话槽位且无后台管理器时整段等待，走 `run_in_executor(None, interrupt_event.wait, delay)`（:768-770）；
- 否则按 1s 分段（:774-796），提前唤醒源是**插话 `has_pending()`**（:784）与**后台完成通知 `has_pending_notifications()`**（:789-792）。

**踩坑记录**：`threading.Event.wait()` 禁止作参数位求值传给 `wait_for`——2026-10-10 GUI 全无响应的根因（:761-764）。

### 3. 等待轮判据从宽

`_is_wait_round`（:120-137）：全部是 bash/powershell，且 command 首 token 在
`sleep / timeout / Start-Sleep / ping` 之内；**混入任何非 sleep 打头即不算**。
从宽是为了不把「睡一下再查」的正常节奏误判为死循环。

### 4. 回合退出护栏：后台仍跑时纯文字终答被拉回，仅纠正 1 次

条件：`bg_manager.has_running_tasks()` 且 `bg_turn_guard_corrections < 1`（:1035-1039）。
行为：追加 `<background-guard>` user 消息后 `continue` 拉回循环（:1046-1064）。
**只纠正 1 次**——避免与模型拉锯；放行后走回合末压缩（:1070）→ `emit_done`（:1075）。

### 5. 结构化交卷契约 `required_terminal_tool`

「这是框架机制而非提示词愿望，供需要结构化终值工具的回合使用」（`types.py:470-473`）。

状态机（:975-1023）：

- 未交卷且不在交卷阶段 → 进入交卷阶段（`terminal_submission_recovered=True`），该阶段调用带
  `suppress_tools=True, force_answer_keep_tools=(required_terminal_tool,)`（:968-971）；
- 交卷阶段追加 `<required-submission>` 提醒（`terminal_tool_reminder` 优先，:1013-1022）后 `continue`；
- 交卷成功 → `emit_done(reason="submitted")`（status 为 `recovered`/`submitted`，:983-993）；
- **已纠正 1 次仍未交卷 → status=`failed`，`emit_done(reason="submission_failed")`，不伪造结果**（:1002-1012）。

### 6. 插话汇报超时与注入回执

- `interject_report_timeout_s = 120.0`（`types.py:486`）：插话消费触发的 `suppress_tools` 汇报是一次额外 LLM 往返，
  端点静默挂起时会把原任务一起钉死——**2026-10-23 实测 11.6 分钟无输出、整轮对话停顿**。
  超时即放弃本次汇报、发 notice、继续原任务（:882-892）；0 = 不限。
- `injection_ack = False`（`types.py:494`）：后台结果/收件箱通知以 user 消息插入历史后，
  **默认不再补 assistant "Noted ..." 回执**——thinking 模式端点（DeepSeek / GLM）拒绝以 assistant 结尾的请求
  （prefill 需回传 thinking 块）会 400。开启用于坚持严格交替的端点。
  与之相反，**插话汇报后无条件追加 user 确认**（:898-903）——同样是防 prefill 400。

## 宿主注入口径（doclens）

| 场景 | 注入值 | 位置 |
|---|---|---|
| Web 主会话 | `tool_round_limit_kwargs(runtime.config)` | `chat.py:330-347` |
| TUI/CLI | 同一函数 | `agent_integration.py:749` |
| 数字员工工作回合 | `max_tool_rounds=self.max_rounds` + `keep_tools_on_force=("submit_deliverables",)` | `employee_runner.py:1209-1210` |
| 数字员工评审回合 | `review_rounds` + `keep_tools_on_force=("submit_review",)` + `required_terminal_tool="submit_review"` | `employee_runner.py:1285-1287` |
| 独立交卷回合 | `max_tool_rounds=1` + 仅 `submit_review` | `employee_runner.py:1315-1317` |
| planify 自带 CLI | **不注入**（走默认 None） | `cli.py:416-421` |

`doclens/agent_prompt.py:69-83` 的口径：硬阈值 = `PLANIFY_MAX_TOOL_ROUNDS`（0 = 不限），
**软阈值 = 硬阈值 × 70%**；提醒文案 `KB_TOOL_ROUND_LIMIT_REMINDER`（:57-60）中文「你已进行了多轮检索仍未找到答案……明确告知用户『未找到』，不要编造」。
员工侧默认值：`DEFAULT_MAX_TOOL_ROUNDS = 40`（`models/employee.py:42`）、`DEFAULT_REVIEW_TOOL_ROUNDS = 15`（:44）。

## 后果

- **框架保持中性**：默认值全 `None`/关闭，planify 独立运行与自带 CLI 行为不变（无预算、无退避）。
- **宿主持有语义**：阈值数值、提醒文案、交卷工具名全由宿主注入——框架不认识「检索」也不认识「评审」。
- **验证**：
  - `tests/test_tool_round_budget.py`：`TestPureHelpers`（判据与签名归一化）、`TestBgCheckOutput`（running/completed/unknown tid）、
    `TestBudgetMeasures`（纯轮询不耗预算、退避间隔、带 `threading.Event` 不卡 loop、后台通知唤醒、0 关闭、封顶、
    同参早警、换参重置、软阈值文案分化、提醒不以 assistant 结尾）、`TestTurnExitGuard`（有后台被拉回 / 无后台不受影响 / 后台已完成不拦）、
    宿主透传契约（hard=20 → soft=14；hard=5 → soft=3；hard=0 → 两阈值 None）。
  - `tests/test_required_terminal_tool.py`：纯文字进入交卷阶段并完成、空响应纠正一次后提交、
    调查额度耗尽仅留提交工具、交卷阶段文字纠正不被硬阈值截断、反复拒绝按协议失败且不伪造分数。
  - `tests/test_interjection.py`：插话不计轮次、`suppress_tools` 剥除违规 tool_use、汇报超时跳过并继续、timeout=0 不限。
  - `tests/test_injection_ack.py`：后台通知默认无回执 / 开启有回执 / 收件箱同开关。
