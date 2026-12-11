# 数字员工 MCP 暴露面收敛为 stdio

---
status: superseded（ADR-0133：stdio server 与 /api/internal 内部通道整体移除，数字员工不再对外暴露派活接口）
---

> **修订（2026-12-11，ADR-0133）**：`python -m doclens.employees` stdio server、
> `doclens/web_v2/api/internal_employees.py` 及 `/api/internal` 的登录闸门豁免**已全部删除**。
> 派活的唯一入口是主会话编排技能；没有用户在场的外部客户端无法承担「确认可数要求」的义务，
> 故不再提供对外派活能力。`doclens/runtime_info.py`（实例注册表）保留，当前无进程内消费方。
> 本篇仅作历史记录。

数字员工的对外 MCP 暴露面只有 **stdio**（`python -m doclens.employees`），**不经网络端口**。原挂在 HTTP MCP server（`doclens/mcp_server.py`，Streamable HTTP）上的 5 个员工工具（`list_employees` / `dispatch_employee` / `get_assignment` / `wait_assignment` / `stop_assignment`）已移除。

## Context

ADR-0067 定下「员工协作由宿主统一服务提供，主会话内置工具与 doclens 对外 MCP 复用同一逻辑工具面」。当时对外 MCP 指的是进程内的 HTTP MCP server——它监听端口（默认 7880），一旦改绑非环回地址、加 bearer token 即 LAN 可达。数字员工能做的事（派活、跑 agent、调内部技能、消耗 token）权限级别高于 KB 只读检索，两者挂在同一端口同一鉴权域上，风险不对称：KB 检索暴露的是既有文档，数字员工暴露的是**执行能力**（写文件、跑 shell、用内部技能、调 LLM）。

需求：数字员工的 MCP 暴露方式对齐 jimeng 的 stdio 形态，不通过网络暴露。

## Decision

### 1. 暴露形态：独立 stdio server，形态对齐 jimeng

新增 `doclens/employees/`（`python -m doclens.employees`），暴露同样 5 个工具。外部 MCP 客户端本地 spawn 它即用；全程不 bind 任何端口。注册进 MCP 客户端：

```
claude mcp add --transport stdio doclens-employees -- python -m doclens.employees
```

### 2. 执行宿主：薄桥转发到运行中的 GUI

stdio 进程**不跑 agent、不建索引、不碰 sessions.db**。它只做「stdio MCP 协议 ↔ GUI 环回 HTTP」转发——派活真正执行在 GUI 进程内，于是这些能力原生可用：进行中状态与实时迭代、停止派活（`chat_runner` 登记的 interrupt 句柄）、派活卡与会话留档（写同一份 `sessions.db`）、主会话删除时的级联停止语义。

否决「stdio 进程自持派活」（与 jimeng 同物种的直译）：那样派活状态分裂在两个进程——GUI 侧看不到进行中的派活、停不掉、派活卡读不到，ADR-0067 承诺的语义全部失效，收益仅是「GUI 不在也能派活」。

代价：**GUI 必须正在运行**。没有 GUI 实例时工具返回 `NO_GUI_INSTANCE` 明确错误，而不是自己派活。

### 3. 寻址：机器级实例注册表

stdio 与 GUI 是两个进程，跨进程拿不到监听端口。GUI 启动时把「pid / 端口 / 绑定地址 / 工作目录」登记到机器级 `runtime_instances.json`（`doclens/runtime_info.py`，全局配置目录，与 `mcp_servers.json` 同位）；退出时注销，工作目录热切换时更新条目。

- **不判活靠 pid**：Windows 上 `os.kill(pid, 0)` 会真的终止进程，注册表只提供候选集合，存活由调用方探端口判定。
- **按工作目录消歧**：多 worktree / 多知识库实例并存时，stdio 桥按 `CORTEX_WORKDIR`（退到 cwd）匹配实例，匹配不上退到最新登记的那个。
- 登记的是**实际**监听端口（发行版端口冲突时会递增，不取 config 默认值）。

### 4. 内部通道：环回限定的 HTTP 前缀

桥与 GUI 之间是本机 HTTP。落点为 `/api/internal/*`（`doclens/web_v2/api/internal_employees.py`），与产品 API 分离：

- **环回来源判定**：按 TCP 真实来源 IP 判定（非环回 → 403），不用 `Host` header（可伪造，与 `auth_gate` 同一纪律）。
- **不走登录闸门**：桥是本机子进程，没有浏览器 cookie 会话可带。`/api/internal` 前缀在 `auth_middleware` 中豁免 cookie 校验，但**环回判定仍在 handler 内逐请求执行**——豁免的是「会话」，不是「来源」。
- 语义与 `employee_service` 完全一致（同一服务层）；`origin_scope` 沿用 `mcp:<client_scope>`，保证迁移前后派活记录与幂等语义不变。

### 5. HTTP MCP server 保留但只剩 KB 三工具

`doclens/mcp_server.py` 的 `search_kb` / `read_document` / `file_info` 不动——KB 检索是只读，暴露面与数字员工不同级。员工工具从该 server 移除（ADR-0067「双入口暴露」相应收敛为「主会话工具 + HTTP API + stdio MCP」三入口，语义仍同源于 `employee_service`）。

## Consequences

- 外部 MCP 客户端连数字员工需**同时**满足：装了 `doclens-employees`（stdio 配置）+ doclens GUI 在跑。
- 原 `:7880/mcp` 上不再有员工工具——已在外部客户端配置了 doclens HTTP MCP 的用户，其数字员工调用需改走 stdio 配置。
- 内部通道多了一条 `/api/internal/*` 路由面，攻击面仅限环回；非环回 403 有测试守护。

## Considered Options

- **保留 HTTP MCP 上的员工工具但默认关闭**：需要额外开关与「开了之后改绑 LAN 就又暴露了」的心智负担；用户诉求是「只能 stdio」，开关化不合意。
- **HTTP MCP server 整体改成 stdio**：KB 检索的现有用户（Claude Code `mcp add --transport http`）会被打断；KB 只读与员工执行权限级别不同，不该强行同形态。
- **stdio 进程自持派活**：见 §2——状态分裂，ADR-0067 语义失效。
- **主会话经 MCP 回环调用自身**：ADR-0067 已否决（连接、鉴权、启动顺序、热对账复杂度）。
