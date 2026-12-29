# doclens 配置参数说明

> 核对日期：2026-12-29 · 对应代码：`doclens/config.py`（CortexConfig）、`doclens/web_v2/config_store.py`（KNOWN_KEYS / SECRET_KEYS）、`doclens/web_v2/automation_store.py`、planify / treesearch 各自的 env 消费点。
>
> **前缀约定**：`CORTEX_*` 归 doclens 宿主；`PLANIFY_*` 归 planify（AI 框架层）；`TREESEARCH_*` 归 treesearch（索引引擎层，仅独立 CLI 直接读 env，宿主内由 `CortexConfig` 经 `set_config` 注入）；`VISION_*` 视觉模型；`JIMENG_*` 即梦生图与火山费用中心；`SMTP_*` 发信；`IMAP_*` 收信；`BAIDU_*` 天气 API。doclens 的 `.env` 允许非 CORTEX_ 前缀键共存（extra=ignore）。
>
> **单位口径**：当量词 = 非 CJK 词计 1、CJK 字计 0.5（1 英文词 ≈ 2 汉字）；标注「字符」的参数是物理保险丝或显示用途。

> **优先级口径（重要，两条链不同）**：
> - `CortexConfig`（pydantic-settings）字段：进程环境变量 > 项目 `<数据目录>/.env`（local）> 全局 `~/.cortex/.env`（开发）/ `~/.doclens/.env`（发行）。
> - 启动/dotenv 注入链 `_load_host_env_files()`（`doclens/config.py:123-159`）与 `reload_config()`（`web_v2/deps.py:619-635`）用 `load_dotenv(..., override=True)`：**.env 会覆盖继承来的进程 env 并回写 `os.environ`**。因此对 `os.getenv` 直读的键（如 `PLANIFY_SHELL_TIMEOUT`、`PLANIFY_OUTSIDE_WORKDIR`、`TREESEARCH_*`），实际表现是 **local `.env` > 全局 `.env` > 继承的进程 env**。首次运行自动从包内 `.env.example` 引导创建全局 `.env`。

---

## 目录

1. [Web 监听](#1-web-监听)
2. [日志](#2-日志)
3. [AI 对话（LLM）与兜底](#3-ai-对话llm与兜底)
4. [AI 工具与 Agent 行为](#4-ai-工具与-agent-行为)
5. [视觉模型（图像解析）](#5-视觉模型图像解析)
6. [PDF 翻译](#6-pdf-翻译)
7. [搜索与 KB 工具预算](#7-搜索与-kb-工具预算)
8. [评分权重](#8-评分权重)
9. [索引与解析](#9-索引与解析)
10. [文件监控 / Git 同步](#10-文件监控--git-同步)
11. [TUI 终端显示（已过时不再维护）](#11-tui-终端显示已过时不再维护)
12. [运行目录与模式](#12-运行目录与模式)
13. [内置 MCP 与生图 / 收发信](#13-内置-mcp-与生图--收发信)
14. [自动化编排与邮件轮询](#14-自动化编排与邮件轮询)
15. [其他宿主键](#15-其他宿主键)

---

## 1. Web 监听

GUI（FastAPI + uvicorn）的网络监听。**改 host/port 需重启 gui 才生效**。

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_WEB_HOST` | `127.0.0.1` | Web UI 绑定地址。`0.0.0.0` 暴露局域网；**非环回地址将启用密码登录闸门** | `web_v2/app.py`、`web_v2/deps.py` |
| `CORTEX_WEB_PORT` | `7860` | Web UI 端口（1-65535）。CLI 优先级：`--port` 参数 > 本 env > `.env` | `web_v2/app.py`、`start-app.ps1`（按 worktree 目录名尾缀 +N 分配多实例端口） |
| `CORTEX_WEB_PASSWORD_HASH` | 空 | Web UI 访问密码哈希（格式 `iterations$salt_hex$hash_hex`）。**勿手工编辑**——由设置页 `/api/auth/password` 维护；空 = 未设密码 | `web_v2/api/auth.py` |
| `CORTEX_NO_BROWSER` | 未设 | 非空 = gui 启动后**不自动打开浏览器**（`start-app.ps1` 与自更新重启常用） | `web_v2/app.py:602` |

## 2. 日志

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_LOG_LEVEL` | `INFO` | 文件日志级别：`INFO` / `DEBUG` / `WARNING` / `ERROR` / `CRITICAL`。非法值回落 INFO；**需重启**。框架层 `PLANIFY_LOG_LEVEL` 在未设 `CORTEX_LOG_LEVEL` 时兜底 | `doclens/config.py`（映射到 `PLANIFY_LOG_LEVEL`，ADR-0053）、`planify/core/logging_config.py:203-206` |
| `CORTEX_LOG_DIR` | 空（默认 `{工作目录}/<数据目录>/logs`） | 日志目录覆盖（框架兜底键 `PLANIFY_LOG_DIR`）。**需重启** | 同上（`logging_config.py:241-247`） |

日志文件名 `debug_YYYYMMDD.log`，日期为**应用启动日**（跨天常驻进程继续写启动日文件）。

## 3. AI 对话（LLM）与兜底

主对话模型的连接与行为。设置页「模型」tab 可视化配置；LLM 预设（preset）激活会物化覆盖连接键。连接类键保存后经 `reload_config()` → `apply_config` **重建 Provider，热生效**（`agent_integration.py:669-699`）。

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_ACTIVE_LLM_PRESET` | 空 | 当前激活的 LLM 预设名（设置页切换写入；**兜底模型自动切换也会改写此键**；激活预设物化覆盖下面连接键） | `web_v2/api/presets.py`、`presets_store.py`、`fallback_resolver.py` |
| `PLANIFY_PROTOCOL` | 空 | LLM 协议：留空/`openai_compat` = OpenAI 兼容端点；`anthropic` = Anthropic 格式（含 prompt caching） | `planify/core/llm/factory.py` |
| `PLANIFY_BASE_URL` | 空 | LLM API 端点 URL。注意：设置该值时 planify 会主动移除 `ANTHROPIC_AUTH_TOKEN` 防 SDK 冲突 | `planify/core/llm/presets.py`、`planify/core/config.py:205-206` |
| `PLANIFY_MODEL_ID` | 空 | 模型 ID | 同上 |
| `PLANIFY_API_KEY` | 空 | API Key（**凭据，脱敏返回**） | 同上 |
| `PLANIFY_CONTEXT_WINDOW` | `200000` | LLM 上下文窗口（tokens）。自动压缩阈值按 planify 压缩策略取窗口比例 | `planify/context/compact.py` |
| `PLANIFY_MAX_TOKENS` | `8000` | LLM 单次响应最大输出 tokens，主代理与子代理共用。模型支持更长输出时建议调大 | `planify/streaming/runner.py`、`subagent/runner.py` |
| `PLANIFY_THINKING_DEPTH` | `auto` | 思考深度档位：`auto` / `off` / `low` / `medium` / `high`。OpenAI 端映射 `reasoning_effort`；Anthropic 端映射 `thinking{budget_tokens}` + `output_config{effort}`。**保存即热生效**。LLM 预设声明同名 `thinking_depth` 字段时预设优先。实测端点差异见 [`docs/thinking-depth-matrix.md`](thinking-depth-matrix.md) | `planify/core/llm/{anthropic,openai_compat}_provider.py`、`web_v2/api/presets.py` |
| `CORTEX_LLM_VISION` | `false` | 当前对话 LLM 是否支持视觉（能力位，ADR-0034）。由 LLM 预设 activate 物化；false 时带图消息前端拦截 | `doclens/config.py` |
| `CORTEX_CHAT_DISCONNECT_CONTINUE` | `true` | SSE 断开续跑（ADR-0028）：true = 消费端断开后台继续跑完本轮并落库；false = 断开即停。主动点停止不受影响。**仅 env/.env 可调** | `web_v2/chat_runner.py`、`api/chat.py` |
| `CORTEX_FALLBACK_WINDOW_USED_PCT` | `80`（1~100） | 兜底预检（ADR-0061）：套餐窗口已用百分比 ≥ 此值视为兜底候选不可用。**热生效**（每回合开始读一次） | `doclens/config.py:469-475` |
| `CORTEX_FALLBACK_BALANCE_MIN` | `10.0`（≥0） | 兜底预检：账户余额低于此值视为候选不可用。**热生效** | `doclens/config.py:476-481` |
| `PLANIFY_LLM_TIMEOUT_CONNECT` | `10.0` | httpx 连接超时（秒）。非法/非正回落默认并告警；Provider 构造时读取（Provider 重建时生效） | `planify/core/llm/timeouts.py:27,33`（**不在 KNOWN_KEYS，仅 env/.env 可调**） |
| `PLANIFY_LLM_TIMEOUT_READ` | `300.0` | httpx 流式**空闲**读取超时（秒，两字节间隔上限） | `timeouts.py:28,34`（同上） |
| `PLANIFY_LLM_TIMEOUT_WRITE` | `60.0` | httpx 写超时（秒） | `timeouts.py:29,35`（同上） |
| `PLANIFY_LLM_TIMEOUT_POOL` | `10.0` | httpx 连接池等待超时（秒） | `timeouts.py:30,36`（同上） |

## 4. AI 工具与 Agent 行为

Agent 工具集与交互行为的开关（planify 层）。

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `PLANIFY_SHELL_TIMEOUT` | `120` | bash/powershell/background_run 命令默认超时（秒，上限 3600）。**调用期现读 → 热生效** | `planify/tools/basic.py`、`background_manager.py` |
| `PLANIFY_MAX_TOOL_ROUNDS` | `0`（不限） | 单轮问答工具调用预算：**软阈值 = 本值 70%**（超过后注入收尾提醒），**硬阈值 = 本值**（达到后强制终答，`force_answer_rounds`）。0 = 不限（保留同参死循环提醒） | `planify/streaming/runner.py`、`doclens/agent_prompt.py:93-107` |
| `PLANIFY_MAX_SUBAGENT_ROUNDS` | `30` | task 子代理轮次预算：将尽注入收尾提醒，跑满带 `[round-limit-reached]` 截断标记。调用期现读 → 热生效 | `planify/subagent/runner.py` |
| `PLANIFY_INJECTION_ACK` | `false` | 后台结果/收件箱通知插入后是否补合成 assistant 回执（供强制 user/assistant 交替的端点）。**thinking 模式端点（DeepSeek/GLM 等）保持 false**。现读 env → 热生效（不在 KNOWN_KEYS） | `planify/core/config.py:66`、`planify/streaming/runner.py` |
| `PLANIFY_ENABLED_TOOLS` | 空（全部注册） | 工具白名单（逗号分隔）。GUI 模式下 `ask_user_question` 强制保留（不在 KNOWN_KEYS） | `planify/tools/registry.py` |
| `PLANIFY_DISABLED_TOOLS` | 空（不屏蔽） | 工具黑名单（逗号分隔），与白名单同时设置时黑名单优先（不在 KNOWN_KEYS） | `planify/tools/registry.py` |
| `PLANIFY_OUTSIDE_WORKDIR` | `ask` | 外部访问门禁（ADR-0021，仅 GUI 链路）：`ask` = 弹确认卡（本会话按目录授权，读/写分账）；`allow` = 直接放行；`block` = 拦截。子代理/后台无交互渠道未授权一律 block。**热生效**（api/config.py 显式同步 os.environ） | `planify/tools/guard.py`、`guard_pipeline.py` |
| `PLANIFY_ASK_MODE` | `interactive` | 提问模式（ADR-0033）：`interactive` = 弹交互答题卡（300s 超时）；`chat` = 对话式提问并结束回合。**最多 2 问**。每次调用重读 env → 热生效 | `planify/tools/user_interaction.py` |
| `PLANIFY_LLM_TRACE` | `0`（关） | LLM 追踪落盘：>0 = 保留天数。每次 LLM 调用实发请求与实收响应写入 `PLANIFY_LLM_TRACE_DIR` 或默认 `{workdir}/.planify/llm_trace/`。`LLMTracer.create()` 每次现读 env → **新会话/新 tracer 即生效**（无需重启；不在 KNOWN_KEYS） | `planify/core/llm/trace.py:153-161` |
| `PLANIFY_LLM_TRACE_DIR` | 空（默认 `.planify/llm_trace/`） | LLM trace 输出目录覆盖。仅 env/.env 可调（不在 KNOWN_KEYS），随新 tracer 生效 | 同上 |
| `CORTEX_MEMORY_DISABLE` | 空（启用） | 长期记忆整体关停（ADR-0042）：`1`/`true` = 不注入记忆索引、不建库。**热生效** | `doclens/memory.py` |
| `CORTEX_MEMORY_ROOT` | 空（默认全局配置目录下 `memory/`：开发 `~/.cortex/memory`、发行 `~/.doclens/memory`） | 长期记忆库根目录覆盖。每次现读 env → 热生效（不在 KNOWN_KEYS） | `doclens/memory.py:134-139` |

## 5. 视觉模型（图像解析）

图像文件解析索引与 `inspect_image` 用的独立视觉配置（OpenAI-compat / Anthropic 格式），与对话 `PLANIFY_*` 互不影响。保存后经 `reload_config` 更新 `self._vision_config` → **热生效**。

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_ACTIVE_VISION_PRESET` | 空 | 当前激活的视觉预设名 | `presets_store.py`、`api/presets.py` |
| `VISION_PROTOCOL` | 空（OpenAI-compat） | 视觉模型协议：`anthropic` 走 `/v1/messages`，否则 `/chat/completions` + image_url | `image_orienter.py`、`vision_client.py` |
| `VISION_BASE_URL` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | 视觉模型端点（默认阿里百炼） | 同上 |
| `VISION_MODEL` | `qwen-vl-max` | 视觉模型 ID | 同上 |
| `VISION_API_KEY` | 空 | 视觉模型 API Key；为空时图像只进占位节点（文件名可搜索）（**凭据，脱敏返回**） | 同上 |
| `VISION_AUTO_ROTATE` | `false` | 上传图片后台视觉判向自动转正（ADR-0017）。opt-in，每张上传图消耗一次视觉调用 | `image_orienter.py`、`diary_worker.py` |

## 6. PDF 翻译

PDF 翻译预设体系（ADR-0039），设置页「翻译」tab 配置。

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_ACTIVE_TRANSLATE_PRESET` | 空 | 激活的翻译预设名 | `translate_service.py` |
| `CORTEX_TRANSLATE_SERVICE` | `google` | 翻译服务 | `translate_service.py` |
| `CORTEX_TRANSLATE_MODEL` | 空 | 翻译模型 ID | 同上 |
| `CORTEX_TRANSLATE_ENVS` | 空 | 服务凭证 envs JSON（**凭据，脱敏返回**） | 同上 |
| `CORTEX_TRANSLATE_LANG_OUT` | 空 | 默认目标语言 | 同上 |

## 7. 搜索与 KB 工具预算

search_kb / kb_grep / read_document 及 rg 降级链路的预算体系。除标注外均为**当量词**口径。搜索预设可覆盖本节参数；保存后经 `index_manager.apply_config` 热更新。

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_ACTIVE_SEARCH_PRESET` | 空 | 激活的搜索预设名 | `presets_store.py` |
| `CORTEX_MAX_RESULTS` | `50` | search_kb 单次显示的最大结果条数 | `kb_tools.py` |
| `CORTEX_TOP_K_DOCS` | `100` | 参与评分的候选文档池上限（不在 KNOWN_KEYS，仅 env/.env） | `index_manager.py` → treesearch |
| `CORTEX_MAX_NODES_PER_DOC` | `1000` | 单文档参与评分的节点数上限（不在 KNOWN_KEYS） | 同上 |
| `CORTEX_MIN_SCORE_THRESHOLD` | `0.3` | 综合评分阈值，低于此值过滤（全库候选为空时兜底放宽） | `kb_tools.py`、`scoring.py` |
| `CORTEX_MAX_SPAN` | `50` 当量词 | 关键词紧密度（proximity）判定半径 | `scoring.py` |
| `CORTEX_SEARCH_CONTEXT_BEFORE` | `200` 当量词 | 搜索结果片段窗口·锚点前宽度（全链路统一窗口） | `kb_tools.py`、`grep_tools.py`、`ripgrep.py` |
| `CORTEX_SEARCH_CONTEXT_AFTER` | `200` 当量词 | 片段窗口·锚点后宽度（2026-10-24 由 600 改为 200，前后对称 200/200 使同预算显示条数从 ~11 升到 ~22，`config.py:248-255`） | 同上 |
| `CORTEX_MAX_TOTAL_WORDS` | `10000` 当量词 | search_kb 结果总预算（不在 KNOWN_KEYS） | `kb_tools.py` |
| `CORTEX_GREP_MAX_TOTAL_WORDS` | `10000` 当量词 | kb_grep 结果总预算（不在 KNOWN_KEYS） | `grep_tools.py` |
| `CORTEX_MAX_CONTEXT_CHARS_PER_RESULT` | `3200` **字符**（`config.py:238-240` = `(200+200)*8`） | 单条结果摘录字符保险丝；默认与 200+200 词窗口同量级。不在 KNOWN_KEYS | `kb_tools.py` |
| `CORTEX_GREP_MATCH_MAX_CHARS` | `2000` **字符** | grep 正则匹配体硬上限（防贪婪正则灌入整篇文档） | `grep_tools.py`、treesearch `fts.py` |
| `CORTEX_GREP_MAX_RESULTS` | `50` | kb_grep 最大返回条数（不在 KNOWN_KEYS） | `grep_tools.py` |
| `CORTEX_GREP_SCORE_THRESHOLD` | `0.0` | grep 结果分数下限（不在 KNOWN_KEYS） | `grep_tools.py` |
| `CORTEX_MAX_READ_WORDS` | `4000` 当量词 | read_document 单次输出预算；超出截断并提示用 `file_info`/`start_word`/`end_word` 续读（不在 KNOWN_KEYS） | `kb_tools.py` |
| `CORTEX_READ_DOC_SHOW_TOC` | `false` | read_document 是否输出文档目录（不在 KNOWN_KEYS） | `kb_tools.py` |
| `CORTEX_MIN_KEYWORDS_PER_LINE` | `2` | grep 行摘要最少命中词数（不在 KNOWN_KEYS） | `grep_tools.py` |

> 注：编程用 `grep` 工具（planify/tools/grep.py）走 rg 原生行口径，不消费以上参数。`CORTEX_RG_CONTEXT_BEFORE/AFTER` 代码已删除，`.env.example` 中的残留行也已一并清理（2026-12-29）。

## 8. 评分权重

五因子加权平均（只有相对比例起作用，0 = 禁用该因子）。搜索预设可覆盖。

| 参数 | 默认值 | 因子 | 涉及模块 |
|---|---|---|---|
| `CORTEX_WEIGHT_KEYWORD_MATCH` | `4.0` | 关键词命中率——主导因子 | `scoring.py` |
| `CORTEX_WEIGHT_FILE_NAME_MATCH` | `2.0` | 文件名匹配 | 同上 |
| `CORTEX_WEIGHT_FTS_SCORE` | `2.0` | FTS/BM25 引擎分（五因子里唯一带 IDF 感知，全局 max 归一直传） | `scoring.py`、treesearch `fts.py` |
| `CORTEX_WEIGHT_TITLE_MATCH` | `2.0` | 节点标题匹配 | `scoring.py` |
| `CORTEX_WEIGHT_PROXIMITY_MATCH` | `1.0` | 关键词紧密度 | `scoring.py` |

## 9. 索引与解析

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_ALLOWED_SOURCE_TYPES` | `markdown,text,csv,pdf,doc,docx,rtf,pptx,ppt,excel,html,image,pst,epub` | 允许索引的文件类型（逗号分隔；**空 = 全部允许**） | `config.py`（透传 TreeSearchConfig） |
| `CORTEX_CJK_TOKENIZER` | `jieba` | 宿主链路分词器：`jieba` / `bigram` / `char` / `auto`。宿主链路只读 `CORTEX_` 前缀，忽略 `TREESEARCH_CJK_TOKENIZER`（引擎独立 CLI 原生默认是 `auto`） | `treesearch/tokenizer.py` |
| `CORTEX_MAX_INDEX_FAIL_COUNT` | `3` | 同一文件连续解析失败 N 次后跳过（不在 KNOWN_KEYS） | `index_manager.py` |
| `TREESEARCH_ENABLE_SHADOW_MD` | `false` | 二进制影子 Markdown。doclens 宿主默认关闭；treesearch 独立 CLI 原生默认开启 | `treesearch/indexer.py` |
| `TREESEARCH_MAX_DIR_FILES` | `0`（宿主不设限；引擎独立 CLI 原生默认 `10000`） | 单目录遍历文件数上限。宿主链路 `0` = 不设限 | `treesearch/pathutil.py`、`doclens/config.py:341-344` |
| `TREESEARCH_INDEX_CHUNK_SIZE` | `500` | 分块索引块大小（文件数）。0 = 不分块 | `treesearch/indexer.py` |
| `TREESEARCH_XLSX_MAX_ROWS_PER_SHEET` | `10000` | Excel 每 sheet 最多索引行数 | `treesearch/parsers/excel_parser.py` |
| `TREESEARCH_XLSX_MAX_CONSECUTIVE_EMPTY_ROWS` | `100` | Excel 连续空行容忍数 | 同上 |
| `TREESEARCH_PST_EXTRACT` | 空（包内 `_bin/`） | PST 解析 sidecar 路径覆盖 | `treesearch/parsers/pst_parser.py` |
| `TREESEARCH_FINGERPRINT_MODE` | `stat`（可选 `content`） | 增量指纹模式（引擎 `treesearch/config.py:171-173` 直接读 env；宿主链路优先 `CortexConfig` 注入，改宿主行为请确认配置透传） | `treesearch/config.py` |
| `TREESEARCH_PRUNE` | `true` | 遍历时清理已删除文件的孤儿索引（引擎 `treesearch/config.py:175-177`） | `treesearch/config.py` |
| `TREESEARCH_ALLOWED_SOURCE_TYPES` | 空（全部） | 引擎独立 CLI 的文件类型白名单；**宿主内不生效**（宿主用 `CORTEX_ALLOWED_SOURCE_TYPES`） | `treesearch/config.py:190-194` |

## 10. 文件监控 / Git 同步

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_WATCH_ENABLED` | `true` | 文件监控（watchdog）开关（不在 KNOWN_KEYS；改后重启生效） | `file_watcher.py` |
| `CORTEX_WATCH_DEBOUNCE` | `5.0` 秒 | 文件事件防抖间隔（不在 KNOWN_KEYS） | `file_watcher.py` |
| `CORTEX_SYNC_ENABLED` | `false` | 知识库 Git 自动同步（ADR-0006）：开启后定时 commit → pull → merge(偏向本地) → push。**需重启 gui**（在 API `RESTART_FIELDS` 内） | `git_sync.py` |
| `CORTEX_SYNC_INTERVAL_MINUTES` | `5.0` 分钟 | Git 同步轮询间隔（不在 KNOWN_KEYS） | `git_sync.py` |

## 11. TUI 终端显示（已过时不再维护）

仅 TUI 模式生效（TUI 已不再维护），GUI 不受影响；这 5 个键均**不在 KNOWN_KEYS**。

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_TITLE_WIDTH` | `55` | 标题截断宽度（字符） | `formatting.py` |
| `CORTEX_LINE_WIDTH` | `78` | 终端行宽（字符） | `formatting.py` |
| `CORTEX_MAX_CONTEXT_LINES` | `5` | 搜索结果片段最多显示行数 | `formatting.py` |
| `CORTEX_MAX_ANCHOR_LINES` | `3` | 锚点行数 | `formatting.py` |
| `CORTEX_CONTEXT_EXPAND_RANGE` | `5` | 上下文扩展行数 | `formatting.py` |

## 12. 运行目录与模式

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `CORTEX_WORKDIR` | 空 | 工作目录覆盖（仅在未显式传 `-C` 时生效）：进程启动切换到该目录，数据目录/.env/日志/门禁基准全部跟随。**需重启**（在 `RESTART_FIELDS` 内）；目录不存在启动失败 | `config.py`（`resolve_workdir_override`） |
| `CORTEX_DATA_DIRNAME` | 自动判定 | 数据目录名强制覆盖：默认开发 `.cortex`、发行 `.doclens`（不在 KNOWN_KEYS，启动期生效） | `config.py`（`data_dirname`） |

## 13. 内置 MCP 与生图 / 收发信

内置 `arxiv` / `jimeng` / `mailer` 三个 stdio MCP。`mcp_client.py` 每 10 秒 reconcile 一次（`RECONCILE_INTERVAL=10.0`，`mcp_client.py:49,216-233`）现读 `CortexConfig` 与挂载门槛 → **配置保存后 ≤10s 自动挂载/卸载，无需重启**（mailer 部分报错提示文案写「重启应用」已过时）。`SMTP_*` / `IMAP_*` **不在 KNOWN_KEYS**，只能手改 `.env` / 全局环境。

### 13.1 总开关与即梦（JIMENG）

| 参数 | 默认值 | 用途 | 敏感 / 位置 |
|---|---|---|---|
| `CORTEX_DISABLED_BUILTIN_MCP` | 空（全开） | 内置 MCP 黑名单（逗号分隔：`arxiv,jimeng,mailer`）。设置页 MCP 开关写入并同步 `os.environ`，≤10s 生效（不在 KNOWN_KEYS） | `web_v2/api/mcp.py:209-229` |
| `JIMENG_API_KEY` | 空 | 即梦生图 Key；**非空才挂载内置 `jimeng` MCP**。≤10s reconcile 生效 | **是（SECRET_KEYS）**；`config.py:517-522` |
| `JIMENG_MODEL` | `doubao-seedream-4-0` | 默认生图模型 ID | `config.py:523-527`（在 KNOWN_KEYS） |
| `JIMENG_ACCESS_KEY` | 空 | 火山引擎 AK（费用中心余额查询 V4 签名用） | **是（SECRET_KEYS）**；`config.py:531-536` |
| `JIMENG_SECRET_KEY` | 空 | 与 AK 配对的 SK | **是（SECRET_KEYS）**；`config.py:537-541` |

即梦 Ark 端点不是环境变量，硬编码在 `doclens/jimeng/client.py:26`（`https://ark.cn-beijing.volces.com/api/v3`）。

### 13.2 SMTP 发信（内置 mailer MCP，ADR-0066）

`SMTP_HOST` 非空才挂载 `mailer`（`mcp_client.py:233`）；≤10s reconcile 生效。

| 参数 | 默认值 | 用途 | 备注（`doclens/config.py:547-586`） |
|---|---|---|---|
| `SMTP_HOST` | 空 | SMTP 服务器地址（挂载开关） | `mailer/client.py` 读取 |
| `SMTP_PORT` | `465` | 端口（ssl 通常 465 / starttls 通常 587 / none 通常 25） | |
| `SMTP_SECURITY` | `ssl` | `ssl` / `starttls` / `none` | |
| `SMTP_USER` | 空 | 登录用户名；空 = 不认证 | |
| `SMTP_PASSWORD` | 空 | SMTP 密码 / 授权码 | **凭据，但当前不在 `SECRET_KEYS`**（未进 KNOWN_KEYS 故无 API 脱敏面，切勿加白名单时漏配脱敏） |
| `SMTP_FROM` | 空 | 发件人 From 地址；空回退 `SMTP_USER` | |
| `SMTP_FROM_NAME` | 空 | From 显示名 | |
| `SMTP_TIMEOUT` | `30.0` | 连接/读写超时秒 | |

### 13.3 IMAP 收信（自动化邮件触发，ADR-0138）

| 参数 | 默认值 | 用途 | 备注（`doclens/config.py:590-619`） |
|---|---|---|---|
| `IMAP_HOST` | 空 | IMAP 服务器地址；空 = 邮件轮询不可启用（`automation_runner.py:255`） | |
| `IMAP_PORT` | `993` | 端口（ssl 993 / starttls 143） | |
| `IMAP_SECURITY` | `ssl` | `ssl` / `starttls` / `none` | |
| `IMAP_USER` | 空 | 登录用户名 | |
| `IMAP_PASSWORD` | 空 | IMAP 密码 / 授权码 | **凭据，当前不在 `SECRET_KEYS`** |
| `IMAP_TIMEOUT` | `30.0` | 连接/读取超时秒 | |

## 14. 自动化编排与邮件轮询

由设置/自动化面板读写**项目本地 `<数据目录>/.env`**（`automation_store.py:33-51`），不在 `CortexConfig` 字段里。`automation_runner` 每个 worker tick 调 `read_settings()` 现读文件 → **全部热生效**。

| 参数 | 默认值 | 用途 |
|---|---|---|
| `CORTEX_AUTOMATION_MAX_CONCURRENT` | `1`（≥1） | 自动化运行队列并发上限（:47,402-403） |
| `CORTEX_MAIL_POLL_ENABLED` | `false` | 邮件轮询总开关（另需已配 `IMAP_HOST`） |
| `CORTEX_MAIL_POLL_INTERVAL_SECONDS` | `300`（下限 `60`） | 轮询间隔秒数 |
| `CORTEX_MAIL_POLL_KEYWORDS` | `工蜂,员工编排` | 邮件主题匹配关键词（逗号分隔） |
| `CORTEX_MAIL_POLL_DAYS` | `7`（≥1） | 回看邮件天数 |

## 15. 其他宿主键

| 参数 | 默认值 | 用途 | 涉及模块 |
|---|---|---|---|
| `BAIDU_WEATHER_API_URL` | `https://api.map.baidu.com/weather/v1/` | 百度天气 API 端点（日记天气）。现读 env → 热生效 | `planify/tools/baidu_weather.py:202-204` |
| `BAIDU_WEATHER_DATA_TYPE` | `fc` | 天气数据类型（预报） | 同上 |
| `BAIDU_WEATHER_AK` | 空 | 百度地图 API Key（**凭据，脱敏返回**；空 = 日记不带天气） | 同上 |
| `ZHIPUAI_API_KEY` / `ZHIPUAI_MODEL_ID` | 空 / `glm-4` | `agent_integration.py:312-313` 组装兼容字段；仅 env 直读（`ZHIPUAI_API_KEY` 属凭据但不在 SECRET_KEYS） | `agent_integration.py` |
| `ASSETS_DIR` | 空（默认 `workdir/app/assets`） | planify 独立 CLI 的静态资源目录（GUI 不依赖） | `planify/core/config.py:216-220` |
| `CORTEX_INDEX_BUILD_TIMEOUT` | 空（无超时） | 旧 CLI/TUI 首次建索引等待秒数（离线 CLI 已废弃） | `agent_integration.py:82` |

---

## 附：配置文件位置、KNOWN_KEYS 与生效方式速查

| 位置 | 路径 | 说明 |
|---|---|---|
| 全局配置（开发 / 发行） | `~/.cortex/.env` / `~/.doclens/.env` | 跨项目共享（含 `PLANIFY_*`、`VISION_*`、`JIMENG_*` 等） |
| 项目级配置 | `{工作目录}/<数据目录>/.env`（`.cortex/.env` 或 `.doclens/.env`） | 覆盖全局；自动化 5 个 `CORTEX_AUTOMATION_*`/`CORTEX_MAIL_POLL_*` 固定写这里 |
| 设置页 | Web UI「设置」 | 只显示/修改 `KNOWN_KEYS` 白名单内键（`config_store.py:30-109`），写回经进程级锁保护 |

- **设置页白名单（KNOWN_KEYS）之外**：`SMTP_*`（8 个）、`IMAP_*`（6 个）、`CORTEX_AUTOMATION_*`（1 个，走专门 automation API）、`CORTEX_MAIL_POLL_*`（4 个，走专门 API）、`CORTEX_DISABLED_BUILTIN_MCP`、`PLANIFY_LLM_TIMEOUT_*` 等只能手改 `.env` 或走专用 API，设置页通用表单看不到。
- **API 返回 `needs_restart` 的精确集合（`models/config.py:19-22`）**：仅 `{CORTEX_WEB_HOST, CORTEX_WEB_PORT, CORTEX_SYNC_ENABLED, CORTEX_WORKDIR}` 四项。此外**实际需重启**的还有 `CORTEX_LOG_LEVEL` / `CORTEX_LOG_DIR`（日志 handler 启动初始化一次）及标注启动期读取的项。
- **热生效**（保存即生效或短周期自动 reconcile，无需重启）：
  - 立即生效：`PLANIFY_SHELL_TIMEOUT`、`PLANIFY_MAX_TOOL_ROUNDS`、`PLANIFY_MAX_SUBAGENT_ROUNDS`、`PLANIFY_THINKING_DEPTH` 与 LLM 连接四键（重建 Provider）、`VISION_*`（更新 vision_config）、`PLANIFY_OUTSIDE_WORKDIR`、`PLANIFY_ASK_MODE`、`CORTEX_MEMORY_DISABLE`、`CORTEX_MEMORY_ROOT`、搜索/评分参数（apply_config）、`CORTEX_FALLBACK_*`（下回合开始）。
  - 新 tracer 生效：`PLANIFY_LLM_TRACE`、`PLANIFY_LLM_TRACE_DIR`。
  - ≤10s reconcile 生效：`JIMENG_*`（挂载门槛与模型）、`SMTP_HOST`（mailer 挂载门槛）、`CORTEX_DISABLED_BUILTIN_MCP`。
  - 每 tick 现读文件：`CORTEX_AUTOMATION_MAX_CONCURRENT` 与全部 `CORTEX_MAIL_POLL_*`。
- **凭据类（`config_store.py:112` 的 `SECRET_KEYS` 精确集合，共 7 个）**：`PLANIFY_API_KEY`、`VISION_API_KEY`、`BAIDU_WEATHER_AK`、`CORTEX_TRANSLATE_ENVS`、`JIMENG_API_KEY`、`JIMENG_ACCESS_KEY`、`JIMENG_SECRET_KEY`。GET 接口对它们返回 `***`、PUT 提交占位符跳过。
  - **注意缺口**：`SMTP_PASSWORD`、`IMAP_PASSWORD` 与 `CORTEX_WEB_PASSWORD_HASH` **不在** `SECRET_KEYS`（`CORTEX_WEB_PASSWORD_HASH` 也不进设置页通用白名单）；前两者未来若纳入 `KNOWN_KEYS` 必须同步加进 `SECRET_KEYS`。
