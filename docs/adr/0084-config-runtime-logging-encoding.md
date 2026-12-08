# ADR-0084: 配置与运行时——双通路实际语义、AgentRuntime 边界、日志与编码兜底

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地于 2026-09~11，本篇事后记录）
- 关联决议：ADR-0053（框架↔宿主纯注入——`register_data_dirname` / `register_env_loader`）、ADR-0043（工作目录热切换）、ADR-0077（LLM 超时与 trace 的 env 键）

> **为什么补记**：`planify/docs/ARCHITECTURE.md` §三.9 声明的优先级链与实现不符（`.planify/.env` 实为互斥而非叠加）；
> `get_or_create_runtime` 的 overrides 重建会静默丢 5 个字段；`register_planify_config` 在仓库内无调用方——
> 这些都是「文档说的」与「代码做的」之间的差距，需要如实记录。

## 决策

### 1. 配置双通路：`get_config()` dict 与 `register_config()` / `_PlanifySettings`

`core/config.py` 两套并存：

| 通路 | 消费方 | 语义 |
|---|---|---|
| `get_config()` | `bootstrap.py:285`、`cli.py:258`、`runtime_manager.py:74` | dict，env 优先 |
| `register_config()` / `_registered_config` / `_PlanifySettings` | 宿主注入（理论） | `register_config` **整体替换**非 update（:32-40） |

**实际生效范围极窄**：`get_config` 中只有 `protocol` 走 registered config
（:239：`os.getenv("PLANIFY_PROTOCOL") or _get_env_or_default("protocol", "")`，**env 优先**）；
`model_id` / `base_url` / `api_key` **只读 env**（:240-242）——registered config 对它们无效。
另一处使用是 `injection_ack_enabled`（:66）。

**事实**：`register_planify_config` / `register_app_dependencies` 在 doclens 与 planify 源码中**无调用方**；
`get_settings()` 亦无调用方（仅 build 产物内自引用）。即宿主注入通路目前是**未接线的预留**。

### 2. `.planify/.env` 是互斥而非叠加（文档与实现不符）

`get_config` 的模块 docstring 声明五级优先级（:5-13：user_config > env > `.planify/.env` > `.env.local` > `.env`），
`get_config` 自身 docstring 另写一套四级（:178-182）。**实际实现**（:195-202）：

- `.planify/.env` 存在 → **只**加载它（`override=True`），`.env.local` / `.env` **不加载**；
- 不存在 → `load_dotenv(override=True)` 走 dotenv 默认查找。

即两者互斥、不叠加。宿主场景不受影响——宿主经 ADR-0053 的 `register_env_loader` 自行加载两份 .env。

### 3. 三个副作用 / 硬编码点

- **`PLANIFY_BASE_URL` 存在时 `os.environ.pop("ANTHROPIC_AUTH_TOKEN")`**（:204-206）——
  副作用式修改进程 env，防认证冲突。
- **硬编码常量**：`token_threshold = 100000`、`poll_interval = 5`、`idle_timeout = 60`（:223-225）——
  **不读 env**，只能经 `user_config` 覆盖（:262-263）。
- 路径：`team_dir` / `inbox_dir` / `tasks_dir` / `skills_dir = workdir/skills` /
  `transcript_dir = .planify/transcript.json`（:209-213）。

### 4. `injection_ack_enabled()` 与 `get_ask_mode()`

- `injection_ack_enabled()`（:50-67）：**每次现读**，registered config 或 `PLANIFY_INJECTION_ACK` env，
  接受 `1/true/yes/on`。注释（:53-61）：「全框架 8 处注入点……默认不补合成回执……thinking 端点 prefill → 400
  （**2026-10-21/25 两次事故**）」。
- `get_ask_mode()`（:78-100）：**只读 env** `PLANIFY_ASK_MODE`（不走 registered），非法值回退 `interactive` 并告警。

### 5. AgentRuntime 是进程级组件容器，不承载对话身份

`core/runtime.py`：

- `RuntimeConfig` 字段（:22-52）：workdir、model_id、api_key、base_url、protocol="anthropic"、
  token_threshold=100000、planify_context_window=200000、planify_max_tokens=8000、planify_max_tool_rounds=0、
  planify_thinking_depth="auto"、poll_interval=5、idle_timeout=60、assets_dir、compact_transcript_dir；
- `AgentRuntime` 字段（:90-131）：user_id、phone、config、runtime_id、**client/provider 双字段**（:107-108）、
  各 mgr、tools、skill_access_state、`_messages_lock: RLock`（:126）、status；
- 消息历史：`get_messages` 返回 **deepcopy**（:143-151）；`replace_messages_in_place` 持锁 `self._messages[:] = messages`（:163-173）——
  服务压缩后就地替换；
- `llm_provider` 属性回退：`self.provider or self.client`（:175-178）
  （`runtime_manager.py:294-295` 只赋 `runtime.client` 不赋 `runtime.provider`）；
- **`update_llm_config` 是官方热更新入口**（:180-238），docstring（:194-197）：
  「planify 官方的配置热更新入口……已构造的 Agent 不受影响（它们在构造时捕获 client/model）」。
  无条件 `create_provider`（:215-223，即使四个 LLM 参数全 None 也重建）；
  thinking_depth 先落 config（:212-214）;逐字段 `is not None` 更新（:227-238）。
  **`protocol` 参数不回写 `config.protocol`**。

**命名边界**（2026-09-03 改名）：原名 `Session` / `SessionManager` / `SessionConfig`——
旧名误导读者以为它承载对话状态，实际对话身份与历史都在 doclens 侧；
`runtime_id` 仅作 CLI 单会话兜底标识。

### 6. `transcript_dir` 名为目录实为文件

`runtime.py:70-73` 返回 `.planify/transcript.json`，docstring 已写「获取对话记录文件」；
`ensure_dirs` 对其取 `.parent.mkdir`（:272-273）。
runner 两处绕开它（`streaming/runner.py:1318-1322` 优先 `compact_transcript_dir`、否则 `<workdir>/.transcripts`；
`agent/runner.py:154-157` 固定 `<workdir>/.transcripts`）——
注释明示「语义不符，勿用」（ADR-0081 §8）。

### 7. RuntimeManager 单例与 overrides 重建丢字段

`core/runtime_manager.py`：

- 单例（:50-52 `_instance/_lock/_base_workdir` 类属性）、`get_instance`（:134-151）、`reset`（:153-157）；
- `_provider` **类级缓存**（:55-56）；`_init_provider`（:77-95，用 `get_config` 的 env 口径，无 api_key 则 print 并置 None）；
  `get_provider`（:97-107）、`invalidate_provider`（:109-115）；
- **`get_or_create_runtime` 的 overrides 重建会丢字段**（:186-200）：`runtime.config = RuntimeConfig(**config_dict)`
  仅含 8 个键（:190-198），**丢失** `compact_transcript_dir`、`planify_context_window`、`planify_max_tokens`、
  `planify_max_tool_rounds`、`planify_thinking_depth`（回落 dataclass 默认）。新建分支（:207-216）同样只传 8 键。
- `initialize_runtime_components`（:277-346）：logger、全局共享 Provider、五个 Manager、MessageBus、
  SkillLoader、工具注册表；
- `bootstrap.py`：`get_manager`（:103-116，未初始化抛 RuntimeError）、`initialize`（:119-151）、`reset`（:154-161）、
  `get_or_create_runtime`（:169-201，**每次调用都重跑 `initialize_runtime_components` 并重绑 `task` handler**，:189-200）；
  `init_legacy_runtime` 的 `session_id` **已废弃**（`bootstrap.py:268-282`，docstring :279「保留参数以兼容」）。

### 8. 日志：注入式目录、轮转、噪音压制、崩溃留证

`core/logging_config.py`：

- ADR-0053 的注入点：`register_data_dirname`（:47-54）、未注入回退 `.planify`（:44）、
  `register_env_loader`（:87-95）、`_load_env` 幂等（:98-113，**无 loader 时什么都不做、不加载 .env**）；
- `PLANIFY_LOG_LEVEL` 解析（`_LOG_LEVEL_NAMES` :183-190、`_resolve_log_level` :193-216：显式参数 > env > INFO）；
- **20MB × 5 轮转**（:267-269，`SafeFileHandler` :164-179）；
- **第三方 logger 压 WARNING**（:285-294）：pdfminer / pdfplumber / markitdown / urllib3 / httpx / httpcore /
  asyncio / filelock / sse_starlette / PIL / **watchdog**（含 watchdog 自反馈风暴）；
- **faulthandler → `crash_<pid>.log`**（注释 :116-128、`_enable_faulthandler` :131-161、调用 :306-310），清理空文件；
- 日志目录：`PLANIFY_LOG_DIR` env > `<cwd>/<data_dirname>/logs`（:239-251）。

`core/logging_capture.py`（**2026-10-28 发行版事故**）：「`async generator already executing` 只进 stderr，
log 文件无凭」（:1-10）。补两个钩子：

- `sys.unraisablehook`（:34-57）、`threading.excepthook`（:60-78）；
- **单飞抑制**（:19-20、:44-47、:65-68）：key = `(exc_type, repr(obj)[:120])` / `(thread, name, exc_type)`；
- `install_unraisable_capture` 幂等（:81-87）。

### 9. 编码：Windows GBK 控制台与 UTF-8 冲突

`core/encoding.py`：

- `PYTHONUTF8=1` 模块级（:19-20）；
- **不再自动包装 stdout**（:22-23）——理由：「避免与 debugpy 冲突」；
- `setup_encoding`（:26-59）：`SetConsoleMode(GetStdHandle(-11), 7)`、`SetConsoleCP(65001)`、
  `SetConsoleOutputCP(65001)`（:42-44），失败回退 `chcp 65001`（:48）；
  `reconfigure(encoding='utf-8', errors='replace')`（:54-59）；
- `safe_print`（:69-95）、`safe_input`（:98-128，GBK 终端转码 :111-115）、`apply_safe_stdio` 覆盖内置 print/input（:131-140）。

### 10. 宿主侧：loader、命名空间映射、KNOWN_KEYS 与校验

`doclens/config.py`（ADR-0053 已覆盖注入契约，此处只记配置面）：

- `data_dirname()`（:36-46）：`.doclens` 发行态 / `.cortex` 开发态，`CORTEX_DATA_DIRNAME` 覆盖；
- `_load_host_env_files`（:123-168）：全局 `~/<dd>/.env` → 项目 `{cwd}/<dd>/.env`，均 `override=True`（:153-159）；
  命名空间映射 `CORTEX_LOG_LEVEL → PLANIFY_LOG_LEVEL`、`CORTEX_LOG_DIR → PLANIFY_LOG_DIR`（:161-168）；
- `_register_with_planify`（:171-190）模块级调用（:192）——**必须先于 `setup_logging()` 导入**。

`doclens/web_v2/config_store.py` `KNOWN_KEYS`（:30 起）含 PLANIFY_* 键：
BASE_URL / API_KEY / MODEL_ID / PROTOCOL / CONTEXT_WINDOW / MAX_TOKENS（:32-37）、
OUTSIDE_WORKDIR（:40）、ASK_MODE（:42）、THINKING_DEPTH（:45）、SHELL_TIMEOUT（:95）、
LLM_TRACE（:97）、MAX_TOOL_ROUNDS / MAX_SUBAGENT_ROUNDS（:100-101）、INJECTION_ACK（:105）；`SECRET_KEYS`（:112）。
**不在 KNOWN_KEYS**：`PLANIFY_ENABLED_TOOLS` / `PLANIFY_DISABLED_TOOLS`（见 ADR-0079）。

`doclens/web_v2/config_validator.py` 校验规则：
`_llm_endpoint_rules`（:39，PROTOCOL/BASE_URL）、`_outside_workdir_rule`（:54）、`_ask_mode_rule`（:65）、
`_injection_ack_rule`（:76）、`_thinking_depth_rule`（:88）、`_workdir_dir_rule`（:99）、
`_shell_timeout_rule`（:112）、`_round_budget_rules`（:148，MAX_TOOL_ROUNDS 0-500 / MAX_SUBAGENT_ROUNDS 1-200）、
`_llm_trace_rule`（:162）、`validate_values`（:182，未知键拒绝 :194）。

## 后果

- **宿主注入通路未接线**：`register_planify_config` / `register_app_dependencies` / `get_settings()` 均无调用方——
  `get_config()` 的 env 通路是唯一实际生效的配置来源。
- **文档与实现的差距需修**：`get_config` docstring 的优先级链（:5-13、:178-182）与实现（:195-202）不符。
- **`get_or_create_runtime` 丢字段是真实风险**：workdir 热切换（ADR-0043）后
  `compact_transcript_dir` / `planify_max_tool_rounds` 等会静默回落默认值——
  而这两个字段分别关联 FileWatcher 回路（ADR-0081）与轮次预算（ADR-0076）。
- **`transcript_dir` 语义混乱**：字段名是目录、值是文件路径，三个消费方各自绕开。
- **验证**：
  - `tests/test_planify_injection.py`（10 例）：目录名默认框架命名空间 / 注入 / 后者胜、loader 只调一次 /
    未注册不加载 / 异常不破启动 / 拿到控制权、宿主注册目录名与 loader、宿主 loader 映射 log level 命名空间、
    宿主 loader 读两份 .env;
  - `tests/test_config_store_env.py`：原子性（无残留 tmp / 创建缺失文件与父目录 / replace 非 truncate）、
    并发写不丢、值转义（`#` 不截断 / 空格引号往返 / JSON 值重复写入存活 / 纯值不加引号 / 换行不拆行）、
    拷贝精确且原子。**不覆盖** KNOWN_KEYS 完整性或校验规则;
  - `tests/test_logging_capture.py`：unraisable 落 log / 抑制重复 / 钩子不抛 / threading.excepthook 落 log /
    真实 GC unraisable 落 log;
  - **无测试覆盖**：`get_config` 的 `.planify/.env` 互斥语义、`pop ANTHROPIC_AUTH_TOKEN`、
    `get_or_create_runtime` 丢字段、`update_llm_config`。
  - （`tests/test_runtime_info.py` 实为 GUI 实例注册表 ADR-0069 的测试，与 planify RuntimeConfig 无关；
    `tests/test_deps_locks.py` 测宿主 deps 单例锁与索引构建失败记忆，与配置双通路无关。）
