# ADR-0079: 工具面收敛——白/黑名单优先级、外部工具去重、GUI 装配层第三道过滤

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地于 2026-09~11，本篇事后记录）
- 关联决议：ADR-0014（MCP client——reconcile 工具不经黑白名单）、ADR-0021（门禁包装时机）、ADR-0022/0023（grep/glob 条件注册）、ADR-0063（数字员工工具授权）

> **为什么补记**：工具面是**授权面**——谁能看到哪些工具直接决定 agent 能做什么。
> 现行是「内置装配 → 外部合并 → 白名单 → 黑名单 → 末尾去重 → 门禁包装 → 宿主 GUI 过滤」七道工序，
> 优先级与作用点只散在 `registry.py` 注释里，0014/0063 各提一句，从未成篇。

## 背景

工具表在三种力量下不断膨胀：内置工具（~25 个）、宿主注入的外部工具（KB 三件套、MCP server 工具、
数字员工工具）、以及各宿主的场景裁剪需求（GUI 不需要团队协作、无人值守代理不需要交互工具）。

两个真实事故：

1. **工具名重复致 API 400**：`tests/test_tool_duplicate_names.py:1-14` 记录——DeepSeek 报
   "Tool names must be unique"，「2026-11-26……换个模型就坏」。宿主切换工作目录会重装配，
   若外部工具只 `extend` 累积 N 份同名定义，API 侧直接 400。
2. **白名单漏列即工具消失**：白名单是「只留这些」，宿主配错一个名字工具就静默消失——需要可诊断性。

## 决策

### 1. 七道工序的固定顺序与优先级

`build_tool_registry(...)`（`tools/registry.py:112-128`）→ 返回 `(定义列表, handler 字典)` 二元组：

| 序 | 工序 | 位置 | 关键语义 |
|---|---|---|---|
| ① | 内置装配 | :165-451 | bash/powershell/read/write/edit、任务板、团队、协议、子代理、压缩等 |
| ② | 外部工具合并 | :456-466 | 同名**覆盖内置并告警** |
| ③ | 天气 / webfetch | :469-476 | — |
| ④ | **白名单** `PLANIFY_ENABLED_TOOLS` | :478-502 | 「只留这些」 |
| ⑤ | **黑名单** `PLANIFY_DISABLED_TOOLS` | :504-527 | 「除了这些都要」，**优先于白名单** |
| ⑥ | 末尾同名去重 | :529-543 | 保首次出现 |
| ⑦ | 门禁包装 | :545-557 | 仅 gui_mode，包 bash/powershell/background_run |

优先级注释写死：「先白名单后黑名单，黑名单优先——白名单负责只留这些，黑名单负责除了这些都要」（:505-506）。
**作用点是合并后的全量工具，含外部注入工具（知识库/MCP）**（:507）——这是安全语义的关键：
黑名单不能只作用于内置工具。

### 2. 白名单的两处可诊断性设计

- **未知名只告警**（:483-485）——不因拼错一个名字而静默丢弃其他；
- **gui_mode 强制保留 `ask_user_question`**：从 `removed` 中 discard + warning
  「白名单未包含 ask_user_question，GUI 模式下强制保留；如需彻底禁用请修改…后使用 TUI」（:487-495）——
  GUI 的唯一用户交互通道不能被配置误删（否则 agent 一提问就假死）。

### 3. 黑名单：显式点名与白名单的漏列区分对待

黑名单显式点名 `ask_user_question` 时**只告警不保留**（:520-526）——
注释：「黑名单是显式点名（区分于白名单的漏列）」。即：白名单漏列 = 配置事故（保护），黑名单点名 = 用户意图（尊重）。

### 4. MCP reconcile 新挂载工具不经黑白名单

「MCP 运行时 reconcile 新挂载的工具不经此处，开关仍在 server enabled 位」（:508）；
宿主侧同述 `doclens/mcp_client.py:15-17`（且不过白名单）。
理由：reconcile 发生在装配之后，工具表已定稿——server 级开关才是它的授权位。

### 5. 外部工具去重（三层）

| 层 | 规则 | 位置 |
|---|---|---|
| 注册期 | `register_external_tools` 按名去重（后注册覆盖）；理由「宿主切换工作目录会重装配…若只 extend 累积 N 份同名定义，API 侧直接 400」 | :66-81 |
| 合并期 | 外部同名覆盖内置并告警（`collided` 集合 → warning「外部工具与内置工具同名，内置定义被外部覆盖」→ 从 tools 剔除内置再 extend） | :453-466 |
| 收尾期 | 末尾同名去重保首次出现；理由「API 侧唯一性校验会直接 400（DeepSeek "Tool names must be unique"）」 | :529-543 |

### 6. 条件注册：缺依赖就不注册，而非注册后报错

- **grep / glob**：`if rg_available()`（:291-300，注释 :291-293）——「rg 缺失则不注册——模型自然降级 bash」，
  沿用 ADR-0022/0023 的决策；
- **powershell 仅 Windows**（:204-225）——避免 Unix 下模型误用；
- **`ask_user_question` 仅 gui_mode**（:450-451）；
- **`web_search` 已废弃不注册**（:302-304）：「2026-09-21 实测 BigModel 网关剥离 web_search_20250305 服务端工具、
  消息约定通路亦无真搜索，输出恒为模型自答」，webfetch 保留。

### 7. 门禁包装在黑白名单之后

`wrap_shell_handler_fail_closed`（:545-557）**在黑白名单过滤之后**包装——被过滤掉的工具不包装
（不存在的工具不需要 fail-closed）。包装器定义 `tools/guard.py:619-635`：
主路径管道层已确认则幂等放行；子代理无管道确认即 fail-closed。

### 8. 工具描述承担路由职责

bash 的描述里写明「禁用 grep/find」（:165-191）——把「该用哪个工具」的路由知识放进描述而非提示词，
让模型在工具表层面就看到约束。超时用占位符 `{PLANIFY_SHELL_TIMEOUT}` 在**发送前替换现值**（`basic.py:47-59`）——
描述里不硬编码数字，env 改了描述自动跟上。

### 9. 子代理工具面：透传 + 私有实例 + 黑名单继承

`handle_task` 的工具面构造（:598-644）：

- **grep/glob 从主注册表透传** schema + handler（:608-613，注释 :599-603「handler 门禁同源」）；
- **TodoWrite 每次调用新建私有 TodoManager**（:614-619，注释 :604-605「防并发子代理互相覆盖」）；
- **黑名单 ∪ 主注册表缺失的基础四工具名 → `disabled_tools` 下传**（:625-629），子代理侧剔除（`subagent/runner.py:296-302`）——
  子代理工具表是固定构造的、不跟随主注册表过滤，**必须显式剔除**，否则黑名单在子代理侧被绕过。

### 10. 宿主装配层第三道过滤：`GUI_FILTERED_TOOLS`

`doclens/agent_integration.py:55-68`（frozenset 10 个，:64-68）：
`ask_user`、`user_confirm`、`spawn_teammate`、`list_teammates`、`send_message`、`read_inbox`、
`broadcast`、`shutdown_request`、`plan_approval`、`idle`。

理由（:56-63，2026-11-17 决策 B）：

1. 旧 ask（`ask_user` / `user_confirm`）在 GUI 无 emitter 通道，悬置 300s 假死；
2. 团队协作 5 工具 + 协议 3 工具——回合制宿主容不下常驻队友：收件箱只在下一回合顶 drain、
   进程退出全灭、与 `task` 子代理功能重叠，「23 天日志仅 1 次调用且队友 55 秒内死亡」；
3. 保留它们只白占描述 token + 增加误用面。

定位：「planify 层保持注册不动（未来 Router/Worker 分层时按需重新启用）；doclens 装配侧统一过滤」（:62-63）。
应用点：`build_tool_registry(gui_mode=True)` 之后对 tools 与 tool_handlers 同步剔除（:536-560）。

**层级关系**：这是宿主装配层的**第三道**过滤，位于 planify 白/黑名单之后、**不走 env**，与 `PLANIFY_*` 开关正交。

## 环境变量清单（工具面 / 安全面）

| 键 | 用途 | 位置 |
|---|---|---|
| `PLANIFY_ENABLED_TOOLS` | 白名单（逗号分隔，空 = 全部） | `registry.py:478-479` |
| `PLANIFY_DISABLED_TOOLS` | 黑名单，优先于白名单，子代理继承 | `registry.py:504-509,625` |
| `PLANIFY_OUTSIDE_WORKDIR` | 门禁模式 `ask\|allow\|block` | `tools/guard.py:18,62-63` |
| `PLANIFY_SHELL_TIMEOUT` | shell 统一超时（调用期现读热生效） | `tools/basic.py:32-44` |
| `PLANIFY_ASK_MODE` | 提问模式 `interactive\|chat`（ADR-0033） | `core/config.py:80-98` |
| `PLANIFY_INJECTION_ACK` | 合成 assistant 回执总开关 | `core/config.py:51-66` |
| `PLANIFY_MAX_TOOL_ROUNDS` / `PLANIFY_MAX_SUBAGENT_ROUNDS` | 轮次预算（0=不限 / 默认 30） | `config_validator.py:151-158` |

**注**：`PLANIFY_ENABLED_TOOLS` / `PLANIFY_DISABLED_TOOLS` **不在**宿主 `KNOWN_KEYS`
（`doclens/web_v2/config_store.py:32-105` 无此二键），只能手工写 `.env`/环境变量——
设置页无法配置，也不被 `config_validator` 校验。其余六项在 KNOWN_KEYS 内且有校验规则
（`_outside_workdir_rule` :54、`_ask_mode_rule` :65、`_injection_ack_rule` :76、`_shell_timeout_rule` :112、`_round_budget_rules` :148）。

## 后果

- **授权面收敛在两处**：框架侧 env 白/黑名单（作用于全量，含外部工具）+ 宿主装配层 frozenset（不经 env）。
- **子代理不构成绕过路径**：黑名单显式下传 + 门禁 fail-closed 包装。
- **MCP 是唯一例外**：reconcile 新工具不经黑白名单，授权位在 server enabled——这是有意的分工，
  但意味着「禁用某个 MCP 工具」必须从 server 配置入手，不能靠 `PLANIFY_DISABLED_TOOLS`。
- **白/黑名单不在设置页**：两个键只能手工写 `.env`——运维友好性缺口。
- **验证**：
  - `tests/test_tool_whitelist.py`：gui_mode 强制保留 ask_user_question / tui_mode 白名单过滤掉它 / 无白名单注册全部;
  - `tests/test_tool_blacklist.py`：只移除列出的 / 容忍空白与空项 / 未知名忽略不崩 / **黑名单胜白名单** /
    gui_mode 显式禁用 ask_user_question / **子代理继承黑名单**;
  - `tests/test_tool_duplicate_names.py`：重复注册不产生重复 / 任意来源去重;
  - `tests/test_subagent_tools.py`：grep/glob 透传、TodoWrite 私有实例、registry_tools=None 不注入、
    **白名单过滤 grep 后子代理不复活**、gui_mode 门禁透传、extra_tools 抵达子代理循环;
  - `tests/test_gui_tool_filter.py`：过滤集完整 / 定义与 handler 同步剔除;
  - `tests/test_builtin_mcp_toggle.py`（13 例）：内置 MCP server 开关不影响黑白名单。
