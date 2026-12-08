# ADR-0116: 派活的并发与失败语义——同员工串行、占位预留、无租约、失败不重试

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0070（数字员工独立实体与评审循环）、ADR-0065（评审回合化）、ADR-0067（会话内编排）、ADR-0069（MCP stdio）、ADR-0101（独立交卷回合）、ADR-0076（轮次预算）

> **为什么补记**：0063/0065/0067/0068/0069/0070/0071/0072 覆盖了员工的实体、技能、评审、编排、度量，
> 但**并发放置与失败语义**——同员工串行、占位预留、无租约无心跳、失败不重试、预算耗尽不评审——零 ADR。

## 决策

### 1. 同员工串行：`_active` 按 employee_id 查重，忙则 409

`doclens/web_v2/employee_runner.py:989,1905-1909`：

```python
busy = next((st for st in _active.values() if st.employee_id == employee["id"]), None)
if busy is not None:
    raise DispatchError(f"员工「{employee['name']}」有进行中的派活", "EMPLOYEE_BUSY", 409)
```

`models/employee.py:185` 字段注释亦写「同员工串行」。
**为什么按员工而非按会话**：一个员工同一时刻只做一件事（产物目录、评审技能、工具授权都按员工配置，
并发会互相干扰）；不同员工可并行。

### 2. 占位预留：防并发两次派活同时通过检查

`employee_runner.py:1910-1917`：检查通过后**立即**在 `_active` 里插一个
`session_id=f"reserved-{employee['id']}"` 的占位 `AssignmentState`，
之后才做预处理（模型预设校验、评审技能校验、技能库加载等）。

**为什么需要**：预处理可能耗时（加载技能库、构造 provider）；
若无占位，两个并发请求会同时通过 §1 的检查（此时 `_active` 还空），
然后各自启动派活 → 同员工并发。

异常时清理占位（`finally` 分支，:1843-1853）。

### 3. 预处理与启动分离

`prepare_dispatch`（worker 线程做重活）+ `start_prepared_dispatch`（回事件循环建 task），
`try_register` 失败则 cancel（:1765-1875）。

**为什么分离**：预处理含阻塞操作（文件 IO、技能库加载），不能占事件循环；
而 task 创建必须在事件循环上。

### 4. 无租约、无心跳——跨进程可见性靠会话事件

进行中状态是**纯进程内 `_active` 字典**，不做跨进程租约或心跳。

替代方案（`employee_service.py:146-150`）：靠会话事件推断——
「有 `assignment_start` 无 `assignment_end`」= running。
崩溃后由**启动补记**处理（`employee_runner.py:1883-1903`：有 start 无 end 补记 `interrupted`，ADR-0070 §5）。

**取舍**：不做租约避免了心跳线程与超时判定的复杂度；代价是
**跨进程看不到彼此的进行中派活**（两个 GUI 实例可给同一员工派活）——已知取舍，未修。

### 5. 失败语义：不重试

| 失败点 | 行为 | 位置 |
|---|---|---|
| 工作回合 LLM 出错 | **直接 `review_failed` 终止，不重试** | :1640-1645（评审_first 同 :1707-1712） |
| 循环内任意异常 | `review_failed` + 落一条 failed 评审事件；`DispatchError` 透传；`CancelledError` 按 stop_requested 分 `stopped` / `interrupted` | :1579-1588 |
| 停止时已 `passed` | **保留 passed**（不因停止改判） | :1577-1578 |
| 预算耗尽 | 结局 `budget_exhausted`，**不跑评审**（本次产物不评） | :1646-1650 |

**为什么失败不重试**：派活是「工作 → 评审 → 返工」循环（ADR-0070），
返工由评审驱动；工作回合本身出错说明环境/模型问题，重试只会烧 token。
**例外**：评审未交卷有独立交卷回合（ADR-0101）——那是「补交卷」不是「重试评审」。

### 6. 评审不走兜底切换

`_make_provider`（:1016-1025）直接建 provider，**无 fallback 注入**——
工作回合受 ADR-0061 兜底切换保护，**评审回合完全没有兜底**。

ADR-0065 §6 写「兜底范围 = 评审清单本身」（即在 `review_model_presets` 里顺延），
但**没有跨清单的兜底切换**。若评审清单全部不可用，评审直接失败。

### 7. 停止复用 `/chat/stop`

派活 task 经 `chat_runner.try_register` 注册（`employee_runner.py:24`），
因此 `POST /chat/stop` 对派活同样有效——不需要独立端点。

### 8. `enabled` 开关：拦新派活不杀进行中

`employees_store.py:207-220` + `employee_service.py:33-34`：
停用员工后**新派活被拒**，进行中的派活**跑完**（不中途杀）。
旧数据缺 `enabled` 键 = 启用（`models/employee.py:60-63`）。

## 后果

- **同员工串行是硬约束**：并发派活给同一员工 → 409（前端需处理）。
- **无租约 = 多实例可重复派活**：两个 GUI 实例各自 `_active` 独立，
  可给同一员工派两次活（产物目录会重名追加 `-2/-3`，见 ADR-0117）。**已知缺口**。
- **失败不重试让失败率直接可见**：工作回合出错即终止，不掩盖。
- **评审无兜底**：评审清单全不可用时派活失败——需要监控 `review_model_presets` 的可用性。
- **预算耗尽不评审**：产物未经评审即终止，用户看到 `budget_exhausted` 而非评分。
- **验证**：`tests/test_employee_runner.py`、`tests/test_employee_orchestration.py`、
  `tests/test_employee_requirements.py`、`tests/test_employees_api.py`、`tests/test_employees_stdio_mcp.py`。
  **占位预留的并发竞态与「无租约导致的多实例重复派活」无测试**。
