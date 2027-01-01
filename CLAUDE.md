# doclens CLAUDE.md

doclens — 结构感知文档检索工具（Textual TUI + FastAPI Web UI + TreeSearch 索引 + Planify AI 框架）

## 安装（开发环境）

```bash
python -m venv .venv && .venv\Scripts\Activate.ps1
python.exe -m pip install --upgrade pip setuptools wheel
pip install -e ".[dev]"                 # doclens 全依赖（含 dev 组）
pip install -e ./treesearch             # 本地源码覆盖 PyPI 包
pip install -e ./planify                # 同上
python -m playwright install chromium --only-shell   # webfetch 二级降级需要
```

- Claude Code Bash 是 Git Bash，`activate` 不入 PATH——必须 `.venv/Scripts/python.exe -m doclens ...`；人工终端用 pwsh 7。
- worktree 开发复用主仓库 `../cortex/.venv`，无需重建。
- editable install 改源码即生效（`doclens.exe` 与 `python -m doclens` 都解析本仓库源码）。
- pip 刷屏回溯 = 依赖无解：`uv pip compile pyproject.toml --extra dev -o -` 出冲突报告。
- 发版流程见 release 技能（`doclens/skills/release/`）：全量 pytest 必须后台跑（background_run），逐包盘点→dry-run→发包→人工 commit/push。

## 模块边界（红线，AI 编码必须遵守）

分层：`doclens（宿主）→ planify（AI 框架）＋ treesearch（索引引擎）`；planify ↔ treesearch 互不依赖。

1. 底层禁止 `import doclens`、互相禁止 import；通知宿主用回调/注入。
2. 禁止跨模块引用私有成员（`_name`）——先公共化并全仓同步消费方。
3. 配置命名空间隔离：treesearch 只认 `TREESEARCH_*`，planify 只认 `PLANIFY_*`＋`register_config()`；底层不碰 `CORTEX_*`。
4. 数据目录归属：doclens 的数据目录——**开发态 `.cortex/`、发行态 `.doclens/`**（`CORTEX_DATA_DIRNAME` 可覆盖，`doclens/config.py:36-46`）；treesearch 产物在 `.treesearch/`（ADR-0097）。
5. 引擎/框架代码中性化：不得出现 "doclens"，用「宿主 / host」表述。**两处已知豁免**（ADR-0096）：`treesearch/parsers/image_metadata.py:42` 的 `_META_MARKER = "<!--doclens"`（已写回图像的持久化格式，改动破坏兼容性）、`parsers/image_store.py:70` 硬编码宿主路由 `/api/preview/asset`。
6. doclens 内部同样只走公共接口，不 import 对方私有成员。

规则 1、2 由 `tests/test_architecture.py` 守护——任何改动先过它。规则 1 的守卫同时覆盖**动态 import**（`importlib.import_module` / `__import__` 指向高层）、框架代码里的**宿主名**、以及框架读**宿主命名空间**（`CORTEX_*`）——用动态 import 把静态依赖藏进字符串不构成豁免（见 ADR-0053）。

**中间件顺序**：`add_middleware` 是 `user_middleware.insert(0, ...)`——**后注册者最外层**。auth 必须最外层（AP-33：切换窗口内未登录 LAN 客户端必须拿 401 而非 503）。GZipMiddleware（2026-11-17 加）注册在 auth/swap **之前**= 最内层，保住该不变量；`/assets/*` 仍被压缩（auth/swap 只拦 `/api/*`）。守卫见 `tests/test_middleware_order.py` + `tests/test_web_gzip.py`。

## 项目结构

仓库根 = monorepo：三个可独立发版的 Python 包（各带 `pyproject.toml`，平铺布局——模块文件直接在包根目录下，没有嵌套的 `treesearch/treesearch/`）＋ Rust 引擎 ＋ 文档/测试/脚本。

```
1125-1/
├── doclens/                      # 业务宿主（PyPI 包）——详见下文
├── treesearch/                   # 索引引擎（PyPI 包，独立 CLI）——详见下文
├── planify/                      # AI 框架（PyPI 包，独立 CLI）——详见下文
├── rust/                         # 独立 Rust CLI `ts`（crate `treesearch` v1.0.8）——**Python 侧零调用**，非引擎加速路径；schema/功能已落后 Python 版，且与 Python 共用 `.treesearch/index.db`（互开有风险）。详见 ADR-0096
├── tests/                        # pytest 主目录（168 个 test_*.py + e2e/ 测试方案 + fixtures/ 语料）
├── docs/                         # 项目文档：adr/（ADR-00xx）、db_schema.md、doclens-config-parameters.md、memory-how-it-works.md、jsbridge/、claude-code-skill-frontmatter.md
├── scripts/                      # 仓库级维护脚本（trace_hit_rate.py / deploy-site.sh / site-map.py）；**不入库**（2026-12-23 起 `.gitignore`，仅本机）
├── tools/                        # 外置小工具（pst-extract）
├── employee_presets/             # 数字员工预置**主源**（29 个目录，每个 = employee.json + prompt.md + review.md + skills/）：**在仓库根不在 doclens/ 下**，**不随包分发**（ADR-0141）；运行时唯一来源是全局数据目录 `~/.doclens/employee_presets/`（开发 `~/.cortex/`）——**改预置三步同步见下「预置同步纪律」**
├── test_work_dir/                # demo 数据（供测试用，不是 GUI 知识库）；**不入库**（2026-12-23 起 `.gitignore`，历史提交可回溯）
├── build/ · dist/                # 构建/打包产物（生成物，勿手改）
├── .github/workflows/            # CI：ubuntu.yml（测试）/ release.yml（发版）
├── pyproject.toml                # doclens 打包配置 + dev 依赖组
├── publish-pypi.ps1 · publish_pypi.py   # 逐包发包脚本（release 技能使用）
├── start-app.ps1                 # 启动脚本（gui / tui / search / read_document / ai / index）
├── CLAUDE.md · CONTEXT.md · PRODUCT.md · README.md(.en.md) · LICENSE
└── 员工产物/ · 周报/ · 论文/      # 知识库内容（非代码）；**周报/ 与 论文/ 不入库**（2026-12-23 起 `.gitignore`，历史提交可回溯）
```

### 任务 → 文件速查表（先按表读目标文件，勿先在大目录盲翻）

只记职责归属、不记行数（行数用 `wc -l` 现查）；专题详情见 `docs/digital-employee.md` 与 `planify/docs/ARCHITECTURE.md`。

| 要改什么 | 主入口 / 子模块位置（均在 `doclens/web_v2/` 或 `planify/streaming/` 下） |
|---|---|
| 员工派活主循环、受理/启动、结局留档 | `doclens/web_v2/employee_runner.py`（`_loop` / `prepare_dispatch`） |
| 员工工作/评审回合执行、度量封顶、预算累计 | `employee_turns.py`（`TurnRunner`） |
| 员工提示词、评审/返工指令、产物目录与交付申报核验 | `employee_prompts.py` |
| 员工工具授权、写入边界、看图 handler 注入、内部技能校验 | `employee_tooling.py` |
| 员工模型预设/跟随主会话/额度兜底/单回合 `run_turn` | `employee_llm.py` |
| 派活常量、`AssignmentState`/`ReviewResult`、活动注册表与 `stop` | `employee_common.py` |
| 流式主循环顺序（退避/插话/压缩/交卷/护栏/熔断调度） | `planify/streaming/runner.py`（`run_stream`） |
| 循环单步实现：轮询退避、插话汇报、microcompact/bg/inbox 注入、工具预算熔断 | `loop_steps.py`（`StreamLoopStepsMixin` + `ToolBudgetState`） |
| LLM 单次流式事件消费（`ProgressTicker`）、429/5xx 重试外循环 | `runner.py`（`_astream_once` / `_stream_llm_call`；`_astream_once` 受测试 `getsource` 约束勿迁出类） |
| 工具执行、门禁 confirm、只读/`task` 并发 gather | `tool_executor.py` |
| 兜底模型切换与半截回复修补 | `fallback_handler.py` |
| 头部/尾部 skill 与 AGENTS.md 注入、回合末压缩、历史消息清洗 | `context_injection.py` / `compaction_runner.py` |
| `CONTEXT_MARKER` / 画图指引 / 轮询与签名纯函数 / `ProgressTicker` | `runner_helpers.py` |
| 前端流事件→`messages` 纯 reducer、usage/compaction 聚合 | `frontend/src/utils/chat-stream-reducer.ts` |
| 前端断流恢复、5s 轮询、退避重试、会话库恢复校验 | `chat-recovery-controller.ts` |
| 前端提交门控（视觉门/斜杠/兜底提醒）、SSE 消费循环、停止顺序、插话提交 | `chat-send-controller.ts` |
| 前端派活卡轮询与双向锚点跳转 | `chat-assignment-controller.ts` |
| 前端预览宽度/分割条、引用/PST 打开、预览返回栈与事件回调 | `chat-preview-pane-controller.ts` |

> **改流式主循环勿重排的四条顺序不变量**（每条均对应历史事故/ADR）：
> ① 前端停止先 `await stopChat` 再 `abort`（颠倒会把主动停止判成断开放生继续烧 token，ADR-0028）；
> ② 插话汇报成功后追加 user `interjection_ack_message()`（不以 assistant 结尾防 DeepSeek/GLM prefill 400），槽位只查不建（ADR-0048）；
> ③ 回合末 `_finalize_round_compaction` 只在终答流完后、`emit_done` 前执行，中断/异常出口不压（ADR-0056）；
> ④ 轮询退避禁止在 `asyncio.wait_for` 参数位求值 `threading.Event.wait`（阻塞事件循环），走 `run_in_executor`。

## 大文件拆分与兼容契约（拆分 God Object 前必读）

1. **按状态耦合度选形态**：纯函数/无状态 → 普通子模块 + 门面 `re-export`；共享大量 `self` 属性的有状态大类（如 `StreamingAgent`）→ **同包 Mixin 继承**，保留原私有方法名（Mixin 继承不违反「禁止跨文件 import `_name`」红线），让 `agent._xxx()` 白盒直调零破坏。
2. **批量改名防误伤基类钩子**：替换标识符后先查 `super().` 调用——如 `QuotaFallbackResolver._make_provider` 是父类钩子，把 `EmployeeFallback._make_provider` 批量改成 `make_provider` 会让兜底覆盖静默失效（`__init__` 注入别名仍走旧路径）。
3. **跨文件 import 走公共名**：子模块之间互相 import 必须用去下划线的公共名；门面模块可保留 `_old = new` 别名供旧调用方/测试兼容（但避免同一名字重复 import 造成 F811）。
4. **动手前先查测试三类耦合面**（用 `grep` 查目标类名/模块名在 `tests/`、`frontend/tests/` 的引用）：
   - `monkeypatch.setattr(门面模块, "_fn", ...)`：若 `_fn` 的实际调用点已迁到子模块内部，patch 门面不再生效——把测试打桩改到定义所在子模块的公共函数名；若希望门面打桩仍生效，门面内部须经模块级别名调用；
   - 前端 `(el as any)._xxx` 读写：视图保留 **getter/setter 成对转发**到 controller（setter 内调 `requestUpdate()`）；只需写或读的测试兼容属性注意不要留 TS 报错的未用 private 声明；
   - `vi.spyOn(el, "_loadSession")`：controller 内部不得直调自身持有的 `loadSession` 引用，必须经 `opts.loadSession = (s) => this._loadSession(s)` **回调到实例方法**间接寻址。
5. **`inspect.getsource` 源码字面断言（`tests/test_progress_heartbeat.py`）**：`StreamingAgent.__init__` 须含 `_round_progress_chars`/`_round_progress_t0`；`run_stream` 方法体内须直接出现 `_round_progress_chars = 0` 与 `_round_progress_t0 = time.monotonic()`（勿抽进辅助函数）；`_astream_once` 须留在 `StreamingAgent` 本类（含 `self._round_progress_chars += progress_ticker.chars` 与 `thinking_depth=getattr(self.provider, "thinking_depth", None)`）。再拆 `runner.py` 前必查这三处。
6. **收尾硬清单**（本清单源于 2026-12-29 三次拆分的漏项复盘）：
   - 子模块之间同步公共名后跑同名回归 + 引用者回归 + `pytest tests/test_architecture.py -q`；
   - **同步更新本文件的「结构树 / 任务速查表 / 越线文件清单」与专题代码地图（`docs/digital-employee.md`、`planify/docs/ARCHITECTURE.md`）中的模块归属**（不留旧行号与旧文件名指针）；
   - 前端改动执行 `npm run build`（三步含 SW `CACHE_VERSION`），且 **`doclens/web_v2/static/` 构建产物与源码一起 `git add` 提交**（ADR-0126 构建即交付；后端服务的是入库静态产物）；
   - 不擅自 commit/push/发版，提交前用 `git status` 核对不夹带他人未提交改动。

### 三个 Python 包的内部结构
```
doclens/                          # 业务宿主：分层见「模块边界」
├── web_v2/                       # Web UI
│   ├── app.py · deps.py          # FastAPI 应用与依赖注入
│   ├── api/                      # 路由：search / preview(+assets/mutations/synth/common) / grep / chat / sessions / status / config / presets / auth / diary / git / mcp / skills / vision / translate / workdir / files(+browse) / employees / ask / pst / reindex / watch / image_compress / probe_jimeng；_chat_* / _grouping / _pathutil / _auto_rotate 为内部模块
│   ├── models/                   # Pydantic 请求/响应模型（ask/auth/chat/config/diary/employee/files/git/mcp_server/preset/preview/pst/search/session/skill/vision）
│   ├── references.py · refs_{curator,parser}.py   # 引用解析（**`refs_retry.py` 已退化为单常量 `FALLBACK_TOAST`**，原重试逻辑在 AP-26 删除；策展三路见 ADR-0107）
│   ├── auth_{gate,middleware,challenge,credentials,password,rate_limit}.py · swap_middleware.py
│   ├── sessions_store.py · session_backup.py · rewind_tracker.py · conversation_turn.py · turn_extensions.py · chat_runner.py · chat_interrupt.py · round_finalizer.py
│   ├── employee_{service,runner,common,prompts,tooling,llm,turns,tools,chat_extension,requirements}.py · employees_store.py   # 数字员工（runner 为主循环/派活入口 + 兼容再导出，其余为拆分出的子模块）
│   ├── config_store.py · config_validator.py · presets_store.py · mcp_servers_store.py · workdir_store.py
│   ├── watch_broker.py · runtime_vitals.py · preview_synthesizer.py · fallback_resolver.py · path_safety.py · skill_refs.py · syntax_tokens.py · tmp_workspace.py
│   ├── quota_probe.py · probe_vision.py · probe_max_tokens.py
├── updater.py · update_agent.py   # 应用内自更新（ADR-0139）：前者在 GUI 进程内检测/写状态/拉起更新器；后者是**独立进程** `python -m doclens.update_agent`（锁/发现/停实例/pip/relaunch），不 import web_v2
│   ├── frontend/                 # Lit + Vite 源码（见下文「前端」）
│   └── static/                   # Vite 构建产物
├── tui/                          # 终端界面（Textual）：app.py · commands.py · command_registry.py · theme.py · renderers/ · widgets/——**已过时不再维护**；其中搜索与对话功能已过时不再维护
├── skills/                       # 内置技能源（21 个：anti-patterns / ask-files / caveman / code-explain / deep-read / ego-remote / employee-orchestrator / gen-readme / ignore_rules / knowledge_base / megacave / memory-audit / open-window / paper-writing-pipeline / plan / rag-bench / release / repo-wiki / slides-gen / startup-mvp / ultracave / wiki-maintain）——**无 book-to-skill 目录**（已由 deep-read 取代）
├── arxiv/ · jimeng/ · mailer/ · vendor_pdf2zh/   # MCP 服务与内置第三方（arXiv 下载 / 即梦生图 / SMTP 发信 / PDF 翻译）
├── config.py · cortex_cli.py · __main__.py · runtime_info.py · worker_lifecycle.py   # cortex_cli 的离线子命令（`search` / `read_document` / `ai` / `index`）**均已过时不再维护**，只有 `gui` 仍在用
├── index_manager.py · index_probe.py · file_watcher.py · event_bus.py · events.py · search_targets.py · formatting.py
├── scoring.py · scoring_pipeline.py · ripgrep.py · grep_tools.py
├── kb_tools.py · agent_integration.py · agent_prompt.py · vision_tools.py · vision_client.py · vision_worker.py · translate_service.py · image_orienter.py
├── memory.py · diary.py · diary_worker.py
├── git_sync.py · git_command.py · mcp_client.py
└── skills_config.py · skills_deploy.py · skills_installer.py · word_window.py

treesearch/                       # 索引引擎（平铺包，只认 TREESEARCH_*）——决策索引见「决策索引（ADR）」节
├── cli.py · __main__.py · config.py · pathutil.py · watch.py · py.typed
├── fts.py（FTS5）· tokenizer.py · tree.py · tree_searcher.py · heuristics.py · ghost.py · ripgrep.py · treesearch.py
├── indexer.py · search.py
├── parsers/                      # pdf / docx / excel / html / mhtml / markitdown / anydoc / pst(+pst_attachment_store) / email_html_md / md_table / ast / treesitter / image_{parser,metadata,store} + registry.py
└── _bin/                         # 预编译二进制（pst-extract.exe）——**Go 源码在 tools/pst-extract/，非 rust/ 产物**（ADR-0002）

planify/                          # AI 框架（平铺包，只认 PLANIFY_*）——详见 planify/docs/ARCHITECTURE.md
├── bootstrap.py · main.py · cli.py · cli_history.py · prompts.py
├── streaming/                    # runner（StreamingAgent 主循环 872 行 + 兼容再导出，拆分自 2363 行）· runner_helpers（常量/纯函数/ProgressTicker）· context_injection / compaction_runner / tool_executor / fallback_handler / loop_steps（5 个 Mixin）· emitter · interjection · waiter · types
├── core/                         # config · runtime · runtime_manager · llm/（Provider 抽象）· client · encoding · logging_*
├── tools/                        # registry · basic · guard · process_guard · protocols · grep · glob_tool · file_tasks · team_tools · user_interaction · webfetch · baidu_weather · weather_tool · lunar
├── managers/                     # task · background · teammate · todo
├── skills/                       # skill_loader · access_state
├── subagent/ · messaging/（message_bus）· context/（compact 压缩）· agent/（旧 REPL）
└── docs/                         # ARCHITECTURE.md（**DESIGN-async-refactor.md 已删除**，async 改造的正典记录见 ADR-0074）
```

### 前端 src/ 分层

`doclens/web_v2/frontend/src/`（Lit + Vite）分五层，2026-11 反模式审计批处理建立：

- **`views/`** — 页面级视图（9 文件）：search / chat / files / settings / diary / login **六个** `*-view.ts`，加 chat 的 `chat-dialogs.ts`（`render*Dialog` 模板函数）、`chat-timeline.ts`（时间线构建）、`settings-fields.ts`。视图只做装配：注册 controller、组合 `components/`，不写业务逻辑。
- **`components/`** — 85 个文件（83 个 `@customElement`，两个 base 类不注册）：**30 个** `*dialog.ts`、7 个 `*section.ts`（设置分区）、其余 48 个为消息/文件/预览/输入等部件。`icon.ts` 内联 lucide-static；**卡片形态弹窗**走 `<c-dialog>`（原生 `<dialog>` + `showModal()`，top-layer 是正解，ADR-0110）——**自绘 fixed 覆盖层不走 dialog**（`image-viewer` / `download-overlay` / `drop-zone` / `side-drawer` / swap-overlay）。标签名多数无 `cortex-` 前缀（`c-dialog` / `chat-view` / `app-bar`），仅根元素是 `cortex-app`。
- **`utils/`** — **50 文件**。`implements ReactiveController` 的类**共 19 个、分布在 15 个文件**：9 个 `*-controller.ts`（chat-history / chat-session-ops / chat-skills / chat-employees / chat-turn-hop / files-modes / preview / bookmarks / probe）+ 6 个非 controller 命名文件里的 10 个（`preview-appearance` 3 / `preview-interactions` 3 / `preview-reading` 2 / `pull-to-refresh` / `scroll-jump` / `skill-toolbox`，**这些持 DOM**，非纯函数）。controller 用 **capability-check 协议而非注册表**（view 实现能力才被激活，ADR-0123）。其余为无 DOM 纯函数/浏览器适配（sanitize / marked-math / mermaid-diagram / jsbridge / pdf-compat / cm-core·cm-langs / file-sort·file-type 等）。**组件只留视图与装配**，职责域外迁时新建 controller，不往 `utils/` 加散函数。**注**：`utils/session-memory.ts:13` import 了 `components/diary-calendar`（工具层依赖组件层，方向瑕疵）。
- **`styles/`** — `tokens.css`（约 200 个 `--cortex-*` 变量，z-index 五档在此，ADR-0109）、`global.css`、`breakpoints.css` 三个 CSS 文件；Lit 样式公共块 `*-styles.ts`（button / chat-view / confirm / empty-state / form / **mermaid** / settings-section / shared / spinner / badge）加 `dialog-frame.ts`。组件 `static styles = [公共块, css`…`]` 数组组合，后者覆盖前者。**注**：`shared-styles.ts` 已成空壳（只留注释给 `content-width.spec.ts` 字面断言用）；`dialog-frame.ts` 的 `dialogFrameStyles` 已删，只剩 `dialogCardStyles` + `dialogHeadStyles`。
- **`api/` · `router/` · `state/`** — `api/` 一个后端路由域一个客户端（search / preview / chat / sessions / employees …）；`router/`（route-map + router）与 `state/`（store + types + session-persistence + recent-skills）；`app.ts` 为根元素装配 activity-bar / tab-bar / history-list / input-box / preview-pane 与各 view。

设计标尺 `docs/DESIGN.md`（META 设计系统）；z-index 五档与 >1000 行红线见「前端 · 构建为交付标准」一节。

## 决策索引（ADR）

ADR 全文在 `docs/adr/`（`ADR-00xx`）。按包分组，编号后括号内为该 ADR 的核心结论；加粗为近期需优先掌握的条目。

### doclens

- 运行时与中间件：0102（auth 最外 / GZip 最内，AP-33）· 0104（热切换并发与两处缺口）· 0118（worker 三态 / watch 前沿节流 / 临时工作区 / 越权 404）· 0043（热切换流程）· 0044（端口冲突）
- 会话库：0103（schema 演进 / 连接生命周期 / 锁共享 / seq 坐标不变量）· 0105（回放规则细则）· 0026（压缩即事实）· 0027（回退即事实）· 0052（删轮）· 0047（备份恢复）· 0038（导出导入）· 0062（会话搜索）
- 配置与存储：0106（`.env` 写入纪律 AP-34 / validate 全局 env 副作用）· 0011/0012（预设）· 0014（MCP）· 0084（planify 侧配置）
- 自更新：**0139（GUI 进程内不跑 pip；渠道 = 已装版本 `is_prerelease`，dev 加 `--pre`、不提供手动切换；升级对象是「这份安装」——安装级锁 + psutil 按解释器发现全实例 + prepare 握手优雅退出 + 全部 relaunch；状态文件是唯一契约，前端围绕「页面自己会被杀」用 localStorage 标记跨重启对账；§7 Linux 分流；§8-10 三次真机事故：dataclass 返回值 500 → 端点必过 TestClient；DETACHED 不改父子关系，杀树必须排除自身，venv 实例按 cmdline 一票排除；**pip exit=0 ≠ 装上了**（检测走 JSON 端点、pip 走 simple 索引，后者晚几分钟），必须钉死 `doclens==target` + 装完验版本重试；distlib 启动器形态 cmdline 是 `…Scripts\doclens` 无 `.exe`，marker 要认；无 `gui` 的 argv 整个丢弃重组。§11：Windows relaunch 用 `CREATE_NEW_CONSOLE`（与 DETACHED 互斥，叠加即 WinError 87）开新窗口，不再是无窗口孤儿；§13 不传 std 句柄否则新窗口黑窗；§14 24h 静默检查 + 头像角标；§15 没应答 prepare 的实例 workdir 三级兜底（进程 cwd → argv -C）+ relaunch 显式 cwd，否则重启落到 ~/.doclens；§16 升级 reload 前先卸 SW + 清 caches，否则新实例短暂不可达时 SW 的 HTML 回退复活整套旧前端（连着死后端的标签页会伪装成正常运行）；**Windows 单实例链路 2026-12-24 真机验收通过**（dev36→dev37，12 秒），多实例已真机跑过但暴露 §15 后修复待复验，Linux 未验证）**
- 认证：0108（挑战-响应 / 限速 / 密码与登录会话存储分离 / 明文兜底）· 0001 · 0004
- 引用与搜索：0107（策展三路 A1/A2/A3）· 0114（宿主五因子重排 / fts 取文档最大值 / 降级链）· 0045（按文件分组）· 0090（引擎三模式）
- 前端：0123（架构骨架 / hash 路由 / keep-alive / 极简 store）· 0121（md 渲染管线与 XSS 边界）· 0122（API 客户端两套约定与 401 盲区）· 0124（登录态与守卫 fail-open）· 0125（PDF 适配三件 + pdf-compat）· 0126（构建即交付 / SW 缓存）· 0127（轮询体系）· 0128（JSBridge）· 0129（手势阈值与让渡）· 0130（断点与移动端）· 0131（测试体系与三项守卫缺口）· 0132（滚动锚点与书签）
- 前端样式与层叠：0109（z-index 五档 AP-4）· 0110（`<c-dialog>` top-layer AP-3）· 0111（预览 overlay 与全屏两个陷阱）· 0112（Shoelace 弃用）· 0113（SSE 事件契约 / token 缓冲 / cache_miss）· 0055（主题包）· 0046（CodeMirror）· 0031/0036/0029（预览）· 0016（技能直发）· 0034（对话图片）· 0032（服务端分词）· 0030（diary 守卫）· 0041（深读面板）
- 数字员工：**0133（派活唯一入口 = 编排技能；可数要求由编排者提取、用户确认后传 requirements，宿主不解析 task）** · 0116（派活并发与失败语义）· 0117（产物目录与实验留档）· 0119（度量细节与幂等键）· **0140（产物目录按主会话组织：`员工产物/<会话id后6位>/<员工名>/<request_id>/`，根固定不随员工 artifact_root，request_id 为叶子；非会话来源保留日期哈希形态）** · 0101（独立交卷回合）· 0070 · 0065 · 0071 · 0072（度量口径仍有效，解析层已废）· 0063 · 0067 · 0068 · 0069（stdio 暴露面，已作废）
- 看图工具：**0073（`inspect_image` 2026-12-21 起**全局注册**，普通对话与员工均可用；员工侧 `build_vision_injection` 只按 artifact_dir 覆盖 handler，`INJECTED_TOOLS` 已清空）**
- 技能：0120（安装 zip bomb 双上限 / 换名原子性 / 删除顺序 AP-38）· 0015 · 0041 · 0078
- 索引宿主侧：0115（file_watcher 七项可靠性修复）· 0018 · 0019 · 0020 · 0088（索引咨询锁）
- 记忆/日记/Git：0042（纯纪律记忆）· 0007/0008/0030（日记）· 0006（git ours-wins）

### treesearch

- 并发与存储：0086（单连接+RLock 粗锁 / 线程本地读连接实测负优化不启用）· 0088（索引咨询锁与「锁失败返回 `[]`」风险）· 0099（GLOB 走索引 / 覆盖索引 / 节点级增量 diff）
- 指纹与增量：0087（schema 版本 / 解析器盐 / stat-content / 像素指纹 / 移动检测）· 0092（force 补齐范围外文件）
- 检索：0089（归一化改全局 max）· 0090（auto/tree/flat 三模式与树重排系数）· 0095（查询分类 / OR 拼接 / 短语 ×1.5 / CJK 预分词）
- 建树：0100（稳定 node_id / 8000 字符拆分 / 头尾总结 / 根节点降权）
- 解析器：0093（按扩展名分派 / 后注册覆盖 / 分层降级链）· 0094（PST 并发=1 与附件线程池）· 0013（anydoc 旧格式）· 0031（PDF 页表）
- vision：0085（占位+常驻 Worker）· 0009（结果写回元数据）· 0091（manual 行永不被覆盖 AP-50）
- ghost：0054（登记机制 / NUL 嗅探 fail-closed）
- 配置与产物：0097（TREESEARCH_* 清单 / `.treesearch/` 产物 / 发现规则）· 0098（shadow MD 默认关闭）
- 现状与风险：0096（引擎内宿主名两处越界 / `rust/` 真实身份 / 双引擎共用 db 风险 / 文档漂移清单）

## 工作目录（跨 worktree）

- 知识库 cortex 是独立仓库：默认 `../cortex` 同级发现，不在同级用 `CORTEX_REPO` env 覆盖——禁止硬编码绝对路径。
- 开发测试默认工作目录：`~/.cortex/.env` 写 `CORTEX_WORKDIR=<绝对路径>`；读取链 `显式 -C > CORTEX_WORKDIR env > local .env > global .env`；都没有则启动报错（不静默落启动目录）。
- workdir 落定后数据在 `.cortex/`；仓库根 `test_work_dir/` 是 demo 数据，不是 GUI 知识库。

## Skill 维护

改 `doclens/skills/` 下任意技能后立即同步全局：`cp -r doclens/skills/<技能名> ~/.cortex/skills/`（SkillLoader 从全局读，改源文件不自动生效）。同步后下一轮对话自动生效（惰性热重载，无需重启）。

## 预置同步纪律（数字员工预置，ADR-0141）

**预置有三处，改动必须三步同步**（主源唯一，其余是运行时数据目录）：

| 位置 | 角色 |
|---|---|
| `1125-1/employee_presets/`（**仓库根**） | **主源**——git 跟踪，diff / 评审 / CI 都看它 |
| `~/.doclens/employee_presets/` | 发行版运行时唯一来源（`employees_store.presets_dir()`） |
| `~/.cortex/employee_presets/` | 开发版运行时唯一来源 |

**改预置的正确顺序**：
```bash
# 1. 改主源（仓库根 employee_presets/<预置名>/…）
# 2. 同步发行版运行时
cp -r employee_presets/<预置名> ~/.doclens/employee_presets/
# 3. 同步开发版运行时
cp -r employee_presets/<预置名> ~/.cortex/employee_presets/
```

**只改主源不同步运行时 = 改动不生效**（设置页「新增员工」读的是运行时数据目录，不是仓库）；**只改运行时不同步主源 = 改动不留痕**（会被下次同步覆盖，且 git 里看不到）。

- 预置**不随 pip 包分发**（`package-data` 不含 `employee_presets/**`），用户需自行拷贝到数据目录——`startup-mvp` 技能里写明了拷贝方法与「员工缺失时报缺口」的纪律
- 预置自带 `skills/`（工作技能 + 评审技能），**随预置自包含加载**；`~/.doclens/employee_skills/` 已废弃（ADR-0141）
- `agency-agents/doclens-presets/` 副本**已删除**——不再维护第三份（历史上漂移过 62 处）
- 转换新预置用 `~/.doclens/skills/agency-to-employee` 技能：输出直接落在主源 `1125-1/employee_presets/`，再按上面 2、3 步同步

## 前端 · 构建为交付标准

`doclens/web_v2/frontend/src/**` 的改动以 `npm run build` 成功（= `tsc -p tsconfig.build.json --noEmit && vite build && node scripts/bump-sw-version.mjs`，**三步**）为交付标准——第三步注入 SW `CACHE_VERSION`，省掉会让移动端 PWA 卡在旧 bundle（ADR-0126）；Vite 产物在 `doclens/web_v2/static/`，不构建则后端服务旧静态文件。

前端设计标尺：`doclens/web_v2/frontend/docs/DESIGN.md`（META 设计系统）。卡片形态弹窗用 `<c-dialog>`（原生 `<dialog>` + `showModal()`，ADR-0110）；样式只用 tokens.css 已有 CSS 变量（`--cortex-accent` 不存在，主按钮用 `--cortex-btn-primary-*`）。

**z-index 分层（tokens.css 五档，禁裸数字，ADR-0109）**：`--cortex-z-base`(1) / `raised`(10) / `overlay`(100) / `toast`(1000) / `modal`(9999)。浮层需**低于**某层时用 `calc(var(--cortex-z-raised) - 1)` 显式降档——**不得与被遮挡元素同档**（同档按 DOM 顺序决胜，后写的反压先写的）。实证：2026-11-15 AP-4 归层时 app-bar 与 ptr-indicator 同归 raised，导致下拉刷新胶囊盖住 app-bar 收起不消失（2026-11-17 修正）。

**两个层叠陷阱（ADR-0111）**：① 预览 overlay **不得设 z-index**——z-index 会创建层叠上下文，把 `document.body` 下的 pdf-viewer portal 压死（2026-09-29 移动端灰屏真根因）；② 全屏**不用原生 Fullscreen API**——portal 在 body 下会被排除导致 PDF 白屏，改 CSS 覆盖层 + body class 联动。

**组件规模红线**：单组件文件 >1000 行即视为 God Object 信号，动手拆 `utils/*-controller.ts`（职责域外迁）或 `styles/*.ts`（样式公共块）。**当前 4 个文件仍越线**：preview-pane 2043 / files-view 1758 / md-viewer 1583 / settings-view 1146（chat-view 已于 2026-12-29 拆到 ~950 行，外迁 `chat-stream-reducer` / `chat-recovery-controller` / `chat-send-controller` / `chat-assignment-controller` / `chat-preview-pane-controller` / `chat-header-actions` + `views/chat-dialog-host`）。历史实例：preview-pane 2226→2063（外观/交互/阅读三域外迁 + 3 个 controller）；file-list 992→1000（**职责域减了不等于行数减了**）。**无守卫测试**（建议补源码契约测试，仿 `content-width.spec.ts`）。

**已弃用**：Shoelace（ADR-0112；2026-07 Meta 改造 commit `9c8bc3a9` 后全仓零 `<sl-*>` 标签，2026-11-17 清 import + `--sl-*` token + npm 依赖）。图标走 `components/icon.ts`（lucide-static 内联），弹窗走 `<c-dialog>`。**勿再引入**。

## 分层回归测试纪律

改代码必须按触及层跑回归；pytest 一律 `../cortex/.venv/Scripts/python.exe -m pytest`。方案全貌见 `tests/e2e/e2e-search-test-plan.md`。

- **前端全量测试已知基线**：`npm run test`（cwd=`frontend`）当前有 3 个与聊天无关的既有样式单一真相源失败（`badge-styles.spec.ts` 与 `empty-state-styles.spec.ts` 均报 `automation-view.ts` 自定义 `.badge`/`.empty`，`spinner.spec.ts` 报 `file-tree.ts` 自定义 `@keyframes file-tree-spin`）。跑全量看到这几项时先核对非本次改动文件，修样式公共块违规的独立任务除外。

- **同名约定（第一回归位）**：改谁先跑 `tests/test_<模块名>.py` / `frontend/tests/<组件名>.spec.ts`，再跑引用者的测试（新拆出的 `chat-stream-reducer.ts` 已配 `tests/chat-stream-reducer.spec.ts`；`chat-recovery/send/assignment/preview-pane` 等 controller 的集成回归跑下方流程级 `chat-flow.spec.ts` + 视图 spec）。
- **模块映射表**：

| 触及的代码 | 必跑回归 |
|---|---|
| 后端搜索链路（`web_v2/api/`、`scoring*`、`ripgrep.py`、`index_manager.py`） | `pytest tests/test_web_search_api_matrix.py tests/test_web_preview_formats.py tests/test_web_search_grouping.py -q` |
| treesearch 引擎（`treesearch/**`） | `pytest tests/test_lazy_search.py tests/test_search_preset_params.py tests/test_grep_corpus_bypass.py -q` |
| treesearch 解析器（`parsers/**`） | 对应格式测试：`pytest tests/test_docx_parser.py tests/test_anydoc_parser.py tests/test_pdf_native_preview_api.py tests/test_pst_parser.py -q` |
| planify LLM/流式/压缩（`streaming/`、`context/`、`core/llm/`） | `pytest tests/test_stream_usage.py tests/test_thinking_stream.py tests/test_compact.py tests/test_anthropic_provider.py -q`；改 `run_stream` 循环步骤/预算/交卷/兜底/插话时补跑 `pytest tests/test_tool_round_budget.py tests/test_interjection.py tests/test_required_terminal_tool.py tests/test_fallback_switch.py tests/test_llm_retry.py tests/test_progress_heartbeat.py tests/test_cleanup_messages.py tests/test_guard_pipeline.py -q` |
| planify 工具层（`tools/**`） | `pytest tests/test_grep_tool.py tests/test_glob_tool.py tests/test_basic_read_edit.py tests/test_guard.py tests/test_guard_pipeline.py tests/test_process_guard.py tests/test_tool_blacklist.py tests/test_tool_whitelist.py tests/test_tool_translator.py tests/test_tool_round_budget.py tests/test_tool_duplicate_names.py tests/test_file_tasks_update_guard.py -q` |
| shell 危险命令守卫（`planify/tools/basic.py` 的 `is_dangerous_command` / `register_protected_rm_paths`、`doclens/config.py` 注册） | `pytest tests/test_dangerous_command_guard.py tests/test_shell_timeout.py -q` |
| planify 流式互斥/子代理/后台（`streaming/interjection`、`subagent/`、`managers/`、`tools/baidu_weather`） | `pytest tests/test_interjection.py tests/test_subagent_tools.py tests/test_subagent_round_budget.py tests/test_teammate_manager.py tests/test_background_tree_kill.py tests/test_shell_tree_kill.py tests/test_shell_timeout.py tests/test_ask_user_question.py -q` |
| planify LLM 健壮性（`core/llm/` 重试/超时/trace、`core/logging_*`） | `pytest tests/test_llm_retry.py tests/test_llm_timeouts.py tests/test_llm_trace.py tests/test_anthropic_stream_close.py tests/test_logging_capture.py tests/test_cleanup_messages.py tests/test_readback_loop.py -q` |
| 数字员工（`employee_*`、`employees_store.py`、`api/employees.py`） | `pytest tests/test_employee_runner.py tests/test_employee_orchestration.py tests/test_employee_requirements.py tests/test_employees_api.py -q` |
| 应用自更新（`updater.py`、`update_agent.py`、`api/update.py`） | `pytest tests/test_update.py -q`（渠道判定 / 选版 / 状态文件 / 门禁 / 锁 / 实例发现过滤 / pip 命令组成 / Linux 分流 / relaunch flag；**不跑真实 pip**；含 `TestClient` HTTP 层回归——路由函数直接 asyncio.run 调会绕过 FastAPI response 校验，dev31 因此 500）；前端 `npm run test -- tests/update.spec.ts tests/update-notifier.spec.ts tests/about-dialog.spec.ts tests/app-bar.spec.ts`（cwd=frontend；notifier = 24h 静默提醒 + 头像角标） |
| 会话/对话（`sessions_store.py`、`api/{chat,sessions}.py`） | `pytest tests/test_chat_disconnect.py tests/test_session_export_import.py tests/test_sessions_store_history.py tests/test_rewind.py tests/test_sessions_conn_lifecycle.py tests/test_sessions_ts_normalization.py tests/test_session_search.py tests/test_session_duplicate.py tests/test_session_detail_window.py tests/test_session_append_api.py tests/test_session_delete_stops_agent.py tests/test_manual_compact_api.py tests/test_turn_extensions.py tests/test_session_backup.py tests/test_chat_usage_event.py -q` |
| 技能引文/引用解析（`skill_refs.py`、`references.py`、`refs_*.py`） | `pytest tests/test_skill_refs.py tests/test_refs_curator.py -q` |
| 兜底模型（`fallback_resolver.py`、`api/_chat_*`） | `pytest tests/test_fallback_resolver.py tests/test_fallback_switch.py -q` |
| Web 静态资源 / 中间件 / 错误契约（`web_v2/app.py`、`api/errors.py`） | `pytest tests/test_web_gzip.py tests/test_middleware_order.py tests/test_web_favicon.py tests/test_api_errors.py -q` |
| 登录认证（`auth_*.py`） | `pytest tests/test_auth_challenge.py -q`——**只覆盖 challenge**；`auth_rate_limit.py` / `auth_credentials.py` / `auth_middleware.py` **无对应测试**（缺口，ADR-0108） |
| 配置存储（`config_store.py`、`config_validator.py`、`presets_store.py`、`workdir_store.py`、`config.py`） | `pytest tests/test_config_store_env.py tests/test_presets_store.py tests/test_workdir_store.py tests/test_workdir_config.py -q` |
| 日记/记忆（`diary*.py`、`memory.py`） | `pytest tests/test_diary.py tests/test_diary_atomic_write.py tests/test_diary_enable_gate.py tests/test_diary_worker.py tests/test_memory.py -q` |
| Git 同步（`git_sync.py`、`git_command.py`） | `pytest tests/test_git_sync_ignore.py tests/test_git_command.py -q` |
| MCP（`mcp_client.py`、`mcp_servers_store.py`、内置 MCP server） | `pytest tests/test_mcp_client.py tests/test_mcp_client_e2e.py tests/test_builtin_mcp_toggle.py -q` |
| 内置 MCP 服务（`arxiv/`、`jimeng/`、`mailer/`） | 各自单元 + stdio e2e：`pytest tests/test_arxiv.py tests/test_arxiv_stdio_e2e.py tests/test_jimeng.py tests/test_jimeng_stdio_e2e.py tests/test_mailer.py -q` |
| 配置探测（`quota_probe.py`、`probe_vision.py`、`probe_max_tokens.py`、`api/probe_jimeng.py`） | `pytest tests/test_quota_probe.py tests/test_probe_vision.py tests/test_probe_max_tokens.py tests/test_probe_jimeng.py tests/test_ark_balance.py -q` |
| 预览端点（`api/preview*.py`、`preview_synthesizer.py`） | `pytest tests/test_web_preview_formats.py tests/test_web_preview_tmp.py tests/test_preview_binary_guard.py tests/test_preview_rotate.py tests/test_reindex_sse.py -q` |
| 文件浏览（`api/files*.py`） | `pytest tests/test_web_files_browse.py tests/test_web_files_documents.py tests/test_max_dir_files.py -q` |
| 图像链路（`image_orienter.py`、`vision_*`、`api/image_compress.py`、`parsers/image_*`） | `pytest tests/test_image_orienter.py tests/test_image_metadata.py tests/test_image_fingerprint_injection.py tests/test_image_extensions_shrunk.py tests/test_png_support.py tests/test_webp_support.py tests/test_upload_image_compress.py tests/test_vision_manual_note.py -q` |
| 翻译（`translate_service.py`、`api/translate.py`） | `pytest tests/test_translate_service_preset.py -q` |
| 监听/节流（`watch_broker.py`、`api/watch.py`） | `pytest tests/test_watch_broker_throttle.py -q` |
| 索引/监控（`file_watcher.py`、增量链路） | `pytest tests/test_change_detection.py tests/test_file_watcher_exclude.py tests/test_file_watcher_robustness.py tests/test_index_chunking.py tests/test_index_availability.py tests/test_index_reload_race.py tests/test_indexer_subprogress.py tests/test_force_reindex_out_of_scope.py -q` |
| FTS/搜索内部（`treesearch/fts.py`、`search.py`、`search_targets.py`、`scoring*`） | `pytest tests/test_fts_concurrent_connection.py tests/test_fts_search_batch_meta.py tests/test_search_candidate_pool.py tests/test_search_targets.py tests/test_grep_regex_snippet.py tests/test_rg_engine_status.py -q` |
| 技能系统（`doclens/skills/`、`planify/skills/`） | `pytest tests/test_skill_hot_reload.py tests/test_skills_config.py tests/test_slash_skill_invoke.py tests/test_skill_base_dir.py tests/test_skill_body_cache_drift.py tests/test_skill_symlink_registration.py tests/test_skill_user_invocable.py tests/test_skill_vendor_dirs.py tests/test_book_skill_routing.py -q` |
| GUI 工具表/提示词（`agent_integration.py`、`agent_prompt.py`、`kb_tools.py`） | `pytest tests/test_gui_tool_filter.py tests/test_agent_init_lifecycle.py tests/test_agent_prompt_guidance.py tests/test_minimal_base_prompt.py tests/test_prompts_guard_copy.py tests/test_required_terminal_tool.py tests/test_diagram_guidance.py tests/test_kb_tools_async_parser.py tests/test_kb_tools_index_errors.py tests/test_file_info.py -q` |
| 注入/压缩产物（`planify` 提示注入、`api/chat.py` 压缩） | `pytest tests/test_planify_injection.py tests/test_injection_ack.py tests/test_compact_transcript_dir.py tests/test_writeback_observability.py -q` |
| 进程/运行时（`worker_lifecycle.py`、`runtime_info.py`、`deps.py`、`tmp_workspace.py`、`path_safety.py`、`syntax_tokens.py`、`word_window.py`） | `pytest tests/test_worker_lifecycle.py tests/test_runtime_info.py tests/test_deps_locks.py tests/test_tmp_workspace.py tests/test_syntax_tokens.py tests/test_word_window.py -q`——**注意 `path_safety.py` 无对应测试**（该行清单里没有它，ADR-0118） |
| 版本探测（`runtime_info.py` 版本检查） | `pytest tests/test_version_check.py -q` |
| treesearch 其他（`pathutil.py`） | `pytest tests/test_pathutil_source_type.py -q`（`scripts/trace_hit_rate.py` 已不入库，其测试 `test_trace_hit_rate_script.py` 已删） |
| 前端 API 层（`api/*.ts`） | `npm run test -- tests/api.spec.ts tests/api-auth.spec.ts tests/api-client-sse-signal.spec.ts tests/api-diary.spec.ts tests/api-documents.spec.ts tests/api-files.spec.ts tests/api-preview.spec.ts tests/api-status.spec.ts tests/config-api.spec.ts tests/client-401.spec.ts`（cwd=frontend） |
| 前端状态/路由（`state/`、`router/`） | `npm run test -- tests/router.spec.ts tests/store-*.spec.ts tests/session-persistence.spec.ts tests/session-memory.spec.ts tests/recent-skills.spec.ts`（cwd=frontend） |
| 前端 controller 层扩展（chat-employees / chat-turn-hop / probe / bookmarks） | 同名 spec 有则跑同名：`tests/chat-turn-hop-controller.spec.ts`、`tests/bookmarks.unit.spec.ts`；chat-employees 与 probe 无同名 spec，跑其视图 spec：`tests/chat-view-session.spec.ts`、`tests/employee-timeline.spec.ts`、`tests/settings-view.spec.ts` |
| 前端搜索 UI（search-view / md-viewer / file-card / preview-pane / pdf-viewer / api） | `npm run test -- tests/search-highlight-units.spec.ts tests/md-viewer.spec.ts tests/file-card.spec.ts tests/preview-pane.spec.ts`（cwd=frontend）＋ `npm run build` |
| mermaid 围栏渲染（`utils/mermaid-diagram.ts`、`utils/marked-math.ts`、`styles/mermaid-styles.ts`、两宿主 `chat-message` / `md-viewer`） | `npm run test -- tests/chat-message-mermaid.spec.ts tests/md-viewer-mermaid.spec.ts`（cwd=frontend）＋ `npm run build`（ADR-0121 §4a） |
| 前端流程级测试（对话/搜索/文件三视图旅程） | `npm run test -- tests/chat-flow.spec.ts tests/search-flow.spec.ts tests/files-flow.spec.ts`（cwd=frontend）——**动 chat-view/search-view/files-view 之前先跑**，是 controller 外迁的安全网 |
| 前端 controller 层（utils/*-controller.ts） | 同名 spec：`tests/chat-history-controller.spec.ts` / `chat-session-ops-controller.spec.ts` / `chat-skills-controller.spec.ts` / `files-modes-controller.spec.ts` / `preview-controller.spec.ts` |
| 前端其他组件 | 同名 spec（`tests/<组件名>.spec.ts`；纯函数/静态常量单元测试用 `tests/<组件名>.unit.spec.ts`——测试代码不入 `src/`，`npm run build` 的 tsc 只查 `src`，测试类型错误不阻塞生产构建） |
| 前端定位/滚动/分页/预览（跨前后端旅程） | `npm run test:e2e:search`（自动语料 + 7890 后端） |
| 任何层改完 | `pytest tests/test_architecture.py -q`（红线守卫） |

- 最小必要集 = 同名约定 + 表内命令 + `test_architecture.py`；全量与发版流程见 release 技能（必须 background_run 后台跑，bash 前台 120s 被掐）。
- E2E fixtures 语料是断言的一部分——改语料须同步改 spec 断言。

## 官网（独立仓库 doclens-site）

- **2026-12-22 起官网是独立仓库**：`../doclens-site`（与 1125-1 同级），有自己的 git 历史。首页 `index.html`，子页 `<页>/index.html`，kit 与图片共享在 `assets/`。**事实源 `BRIEF.md` 在那个仓库里**，改事实先改它。
- 本仓库的 `site/` 已 .gitignore，仅作历史存档，不再维护。**`site/` 整目录不入库**（2026-12-23 起写在 `.gitignore`，历史提交可回溯；因此知识库也不索引它），只在本机保存、靠 `deploy-site.sh` 上线——换机器/clone 需另行同步。
- 线上：`https://www.doclens.com.cn/doclens/`，腾讯云 nginx alias 到 `/home/lianghao/doclens_release/site`，ssh 密钥直连 `www.doclens.com.cn`。
- `deploy-site.sh` 自动找 `../doclens-site`（找不到回退 `./site`），部署前跑站点地图校验（读新仓库的 BRIEF）。
- **用户说「部署官网 / 上传官网」→ 跑 `./scripts/deploy-site.sh`**（打包 → 原子替换 → 留 3 份备份 → curl 校验三个 URL），不碰 nginx、不需要 sudo。`--dry-run` 只打包。**`scripts/` 不入库**（2026-12-23 起），脚本只在本机——换机器/clone 需另行同步。
- 页面用 taste-site 技能建（brief → 页两阶段，验收由用户触发）。**改任何页面前先读 `BRIEF.md` 的「建站规则」节（A 站点地图 / B 页面形态与布局 / C 示意图 / D 验收）和下游说明**——规则由用户逐条确认，与 kit 的整屏节奏冲突时规则优先。
- 涉及真实界面的示意图：先 `inspect_image` 读原图，再生成，再核对（规则 13）。

## 启动脚本 start-app.ps1

**用户说「启动应用」或「重启应用」→ 先 `load_skill("restart-cortex-app")`，按它的固定四步执行**（查在跑的派活 → 用脚本重启 → 探活 → 核对 `started_at`）。
`restart-cortex-app` 是**发行版的用户技能，用来启动开发版**，因此唯一位置是 `~/.doclens/skills/restart-cortex-app/`（调用者即本 agent 的技能根目录）；**不在仓库里**（不要往 `doclens/skills/` 加），**也不放 `~/.cortex/skills/`**（那是被启动的开发版自己的全局目录）。下面是它依赖的脚本事实：

```bash
CORTEX_NO_BROWSER=1 pwsh -NoProfile -Command "Start-Process -FilePath pwsh -ArgumentList '-File','./start-app.ps1','gui' -WindowStyle Hidden"
```

- 临时指定知识库：`...,'gui','-C','D:\知识库'`；用户要看界面去掉 `CORTEX_NO_BROWSER=1`。
- 禁 nohup/`&`（挂住调用方）、禁手工 kill 进程（`_kill_port_process` 按端口自理）、禁裸跑 `doclens gui`（env 变量 `CORTEX_WEB_PORT` 可能指向宿主自身，会被 `_kill_port_process` 误杀）。
- **端口规则**：`端口 = CORTEX_WEB_PORT（~/.cortex/.env，缺省 7860） + N`，N = 目录名尾缀 `-<数字>`（`cortex`→0，`cortex-3`→3）。开发版端口冲突杀占用者复用；发行版递增找空闲口（ADR-0044）。
- **灭菌内建**：脚本启动前清掉全部 `CORTEX_*`/`PLANIFY_*` 宿主残留（仅抢救 `CORTEX_WORKDIR`），直接用标准命令即可。
- **探测协议**：`sleep 10` 首探 `curl -s http://127.0.0.1:<端口>/api/status`；每 10s 重试，最多 6 次（~60s）。仍不通不算失败——提醒用户可能仍在索引构建，看 `<数据目录>/logs/` 日志，不无限轮询。**注**：`app.py:522-548` 另有一套内置就绪探针（`/` 与 `/api/files/list?limit=1` 与 `/api/status` 各 5×10s），与本条并存。
- **回报**：启动成功必须报「端口 + 工作目录」（均取 `/api/status` 实测值，端口报算出来的那个）。健康检查核对 `/api/health` 的 `started_at`/`dev` 与监听 PID，防打到旧实例。
- 工作目录：默认读 global `CORTEX_WORKDIR`；命令行子命令 `-C` 写在子命令后。
- 三种模式：无参/`gui` = Web UI（默认）；`tui` = 终端界面；`search`/`read_document`/`ai`/`index [--force]` = 离线命令。**只用 `gui`**；`tui` 与 CLI 的 `search`/`read_document`/`ai`/`index` 均已过时不再维护。

## 代码改动后重启（由模型自行判断）

- 后端改动（`doclens/`、`treesearch/`、`planify/` 下 `*.py`）→ 需重启；前端改动 → 先 `npm run build` 再重启。
- 不需要重启：纯文档/Markdown、`tests/`、与运行态无关的改动、纯对话。
- 重启用上面的 Start-Process 后台命令（首次与重启用同一条），或直接 `load_skill("restart-cortex-app")` 走固定四步；判断不准先问用户。
