# 应用内自更新：外部更新器进程接管 pip 与重启，渠道跟随已装版本

---
status: accepted
date: 2026-12-24
---

doclens 以 `pip install doclens` 分发，升级方式此前只有 README 里的一句「`pip install -U doclens` 然后关终端重开」。本决议增加**应用内更新**：关于弹窗「检查更新」→ 确认 → 独立更新器进程接管——杀全部同安装实例、pip、按原端口/工作目录全部拉回；页面跨重启对账后提示结果。两条用户明确的产品规则：**渠道由已装版本决定**（dev 跟 dev、正式跟正式，不提供手动切换）；**升级对象是「这份安装」而非进程**（多实例共享 site-packages，只杀自己必然半升级）。

## 决策

### 1. GUI 进程内绝不跑 pip

- Windows 下运行中进程映射着依赖的 `.pyd`/`.dll`（onnxruntime、pymupdf、cryptography…），pip 覆盖抛 `PermissionError` 落成半升级（本机实证 `~oclens-1.2.95.dist-info` 残留）。
- 进程模型是单进程阻塞 uvicorn（`launch_app`），没有 supervisor 父进程能负责「升级后重启」。
- 因此拆成三块：`doclens/updater.py`（GUI 进程内：检测 / 状态文件 / 拉起更新器）、`doclens/update_agent.py`（**独立进程** `python -m doclens.update_agent`：锁 / 发现 / 停实例 / pip / relaunch）、`api/update.py`（四个端点）。更新器不 import `doclens.web_v2`。

### 2. 渠道 = 已装版本是否预发布

- `channel_for(v) = "dev" if Version(v).is_prerelease else "stable"`；dev 渠道在 PyPI 全量版本里取最大值并 pip 加 `--pre`，stable 渠道排除预发布、不加 `--pre`。
- 不提供手动切换：pip 默认排除 pre-release，dev 版用户不加 `--pre` 会误报「已是最新」甚至被降级（2026-12-24 实测 `pip index versions doclens` 只见 `1.2.125`，`--pre` 才见 `1.2.126.dev30`）。想从 dev 切回正式版 = 用户手动 `pip install doclens==X`，不在界面内做。
- PEP 440 `1.2.126.dev30 < 1.2.126 < 1.2.127`：dev 渠道取全量最大值不会漏掉更高的稳定版。
- 检测走 PyPI JSON API（`https://pypi.org/pypi/doclens/json`）自行比较，不依赖 `pip index` 的默认行为。
- **只升 doclens 一个包**：planify / treesearchlib 的配套版本由 doclens 每个版本的 `requires_dist` 下限自动对齐（实测 `1.2.126.dev30` 要求 `planify>=1.2.47.dev18`、`treesearchlib>=1.2.24.dev3`）。升级命令里写死三个包名反而绕过依赖解析。

### 3. 升级对象是「这份安装」：安装级锁 + 全实例退出 + 全实例重启

- **锁**按 `hash(sys.prefix)` 落 `<全局目录>/locks/install-<hash>.lock`，独占创建（句柄级：agent 死锁自动消失）；残留超 30 分钟视为陈旧可抢。两个实例同时点升级，第二个拿到 409 `UPDATE_IN_PROGRESS`。
- **发现**用 psutil 按 `exe == sys.executable` 过滤（含 Windows venv trampoline 的同目录放宽），cmdline 匹配 `-m doclens` / `doclens.exe`（启动器）/ `-m doclens.<mcp>`。**不用 `runtime_instances.json`**——实测有陈旧条目（12 月初的 pid 早已不在）。开发版 venv 解释器不同，天然排除；同解释器下的无关 python（员工跑的 `tmp/fig.py`）也不动。
- **优雅退出**：更新器对每个 GUI 实例的端口 `POST /api/update/prepare`（token 握手），实例自报 `{port, workdir, busy}` 后延迟 1s 自行 `server.should_exit = True`，uvicorn 走 lifespan 收尾（worker 停止、实例注销、会话落盘）。超时 20s 未退 → 按 PID 杀整树（含 MCP 子进程）。
- 为此 `launch_app` 从 `uvicorn.run()` 改为显式 `uvicorn.Server(Config(...))` 并挂到 `app.state.uvicorn_server`——`uvicorn.run()` 内部构造后丢弃引用，拿不到 `should_exit`。
- **relaunch 全部实例**，各带自己的 `--port / -C`；发起实例若没来得及应答 prepare 也保证被拉回。

### 4. 状态文件是更新器与新进程之间的唯一契约

- `<全局目录>/update_state.json`（机器级，与 workdir 无关）：`status ∈ pending | ok | failed`，附 `target / from_version / channel / instances / log_path / token`。新进程启动后前端经 `GET /api/update/result` 对账；`pending` 超 15 分钟判 `stale`。
- **token** 由发起实例生成写进状态文件，其他实例收到 prepare 时对照**同一份**状态文件验证——同机同用户，文件系统即信任边界。prepare 走 `/api/*` 已过 auth，这是第二道；验证不通过什么都不做（防任意客户端把实例骗退）。
- 读取时忽略未知字段（契约向前兼容）。

### 5. 前端：围绕「本页面自己也会被杀」设计

- 关于弹窗（`about-dialog.ts`）版本行下方：「检查更新」→ `idle / checking / uptodate / available / error / applying`；`available` 弹 `<c-dialog>` 二次确认（明示「本机所有实例都会重启」）。**`dev=true`（源码树）整块不渲染**。
- `apply` 返回 202 即：写 `localStorage.cortex.update.pending{target, startedAt}`（**必须在页面被杀前落盘**）→ 派发 `cortex:update-started` → `app.ts` 挂 `<update-overlay>` 全屏遮罩。
- 遮罩轮询 `/api/health`（3s，独立于 ADR-0127 体系的 status/watch 轮询——那些断连会弹 toast，升级期间必须静默）：旧实例活着 →「正在停止服务」；连续失败 >2.5s →「正在安装」；`version === target` →「重启完成」→ `location.reload()`（SW `CACHE_VERSION` 随构建变化，ADR-0126 保证新 bundle）。超 15 分钟 → 提示手动处理 + 日志路径。
- 重启后 `app.ts` 启动读标记 → `GET /api/update/result`：`ok` toast「已更新到 X」；`failed/stale` toast 原因 + 日志路径；`pending`（页面比 agent 先回来）重挂遮罩继续等。任何终态清标记；端点 404（老后端/开发态）也清标记防死循环。

### 6. 门禁

- 四个端点都先过 `_installed_only()`：`is_dev_mode()`（源码树）或非 `is_installed_mode()` → 404 `UPDATE_NOT_AVAILABLE`。为此 `app.py` 公开 `is_dev_mode()`（规则 2：不跨文件 import `_DEV_MODE`）。
- **容器**（`/.dockerenv` 或 `KUBERNETES_SERVICE_HOST`）同样 404「容器部署不支持在线更新，请重新拉取镜像」——容器内 pip 升级无意义，重建镜像才是正解。
- `apply` 二次校验 `target`：重查 PyPI，与 latest 不一致 → 409 `UPDATE_TARGET_MISMATCH`（前端传来的不可信）。

### 7. Linux 分流（2026-12-24 补，初版按 Windows 设计漏了跨平台）

README 宣称 Windows / Linux / macOS 跨平台，初版有三处 Linux 上必然失败：

- **pip 目标按安装位置判定，不按平台猜**（`pip_target_flags()`）：`importlib.metadata.distribution("doclens").locate_file("")` 落在用户 site（`sysconfig.get_path("purelib", scheme="user")`）→ 加 `--user`；venv / 系统 site-packages → 不加。初版的 `--no-user` 已删——它让 Linux 最常见的 `pip install --user` 安装**必然失败**。
- **不可写直接失败，不试 sudo**（`pip_writable()` 探测写探针）：系统 site-packages 非 root 不可写 → 失败并给平台化提示（Windows：管理员终端；Linux：改用 venv / pipx）。半升级比失败更糟，sudo 提权不是 GUI 应用该做的事。
- **relaunch 策略按运行环境分流**（`relaunch_plan()`）：`container` → 不拉起（提示重建镜像）；`supervisor`（systemd 注入 `INVOCATION_ID` 且 `/run/systemd/system` 存在）→ **不自拉起**，进程被杀即触发单元的 `Restart=`，argv 与单元一致；否则 `self` → `start_new_session=True` 拉起（等价 nohup，SIGHUP 不波及）。在 systemd 下自拉起会出现双实例（一个归 systemd、一个是孤儿）。
- **重启命令保留原始 argv**：实例在 prepare 握手里自报 `sys.argv`，`launch_cmd_for()` 把首项归一到 `sys.executable`（启动器 `doclens.exe` / `__main__.py` 路径在 agent 的 cwd 下可能解析不到）、其余参数原样保留（含 `--host`）；没应答 prepare 的按 port/workdir 重组。初版重组 `gui --port -C` 丢掉了 `--host`。
- 状态文件新增 `relaunch` 字段（`self` / `supervisor` / `container`），成功 message 追加「由 supervisor/容器负责重启」提示——前端对账时用户知道为什么没自动回来。

### 8. dev31 真机首测的 500（2026-12-24）

关于弹窗点「检查更新」→ `INTERNAL_ERROR`。根因：`check_update` 返回 `UpdateCheck` dataclass，FastAPI 按返回注解 `-> dict` 做 response 校验 → `ResponseValidationError`。**单测直接 `asyncio.run()` 调路由函数绕过了序列化层**，40 例全绿却漏了这个。修正：返回 `chk.to_dict()`；`tests/test_update.py` 补 4 例经 `TestClient` 的 HTTP 层回归（最小 app 只挂 update.router，无 lifespan 不建库）。顺手发现并修掉 `/update/result` 把握手 token 回给前端——拿到它就能 POST prepare 让实例退出，现在剔除。

**教训**：路由函数的单元测试 ≠ 端点测试；返回类型契约只有经 FastAPI 序列化才能验证。新端点至少一例走 `TestClient`。

### 9. dev33 真机：agent 自杀 + 误杀开发版实例（2026-12-24）

点升级后遮罩停在「正在停止服务」，进程确实被杀，但版本仍是 dev32。证据链：`update_state.json` 停在 `pending`、`update.log` 中断在 `force killed`、pip 从未运行、锁文件残留。两个根因：

1. **更新器杀了自己**。`spawn_agent` 用 `DETACHED_PROCESS` 拉起更新器，但 **DETACHED 不改变父子关系**（实测：detached 子进程仍出现在父进程 `psutil.children(recursive=True)` 里，ppid 仍是 GUI）。`graceful_stop` 对 GUI 进程杀整树时把更新器自己列进去了——`discover` 阶段排除了 self/parent，杀树阶段没有。修正：`graceful_stop` 强杀循环与 `children()` 列表**双重排除** `os.getpid()` / `os.getppid()`。
2. **误杀了开发版 venv 实例**（7861）。`_same_install` 按解释器 exe 路径比较，Windows venv trampoline 场景下 psutil 的 `exe` 可能报成 base 解释器（`config.py` 的 docstring 早有警告），venv 实例被当成同安装。修正：先**按 cmdline/exe 含 `.venv`/`venv/` 一票排除**（发行版装在 base 解释器，cmdline[0] 必不含 venv 路径），再比解释器；判据顺序从「先匹配再放宽」改为「先排除再匹配」。顺手修掉 `_MCP_MARKERS` 判断里一处无效的 `replace` 死代码。

顺带修掉事故暴露的第三个问题：更新器中途死 → 锁不走 finally 残留 → 下次点升级被 `UPDATE_IN_PROGRESS` 挡 30 分钟。修正：`apply` 改为锁 + 状态文件双判（状态 fresh pending 才算真在升级，否则清孤儿锁放行）；`/update/result` 判 stale 时同时清锁。

**教训**：「脱离父进程」在 Windows 上只是没有控制台，不是进程树意义上的孤儿；杀树逻辑永远要显式排除自身。

### 10. dev35 真机：pip 空跑 + 发起实例没被发现 + relaunch 丢子命令（2026-12-24）

dev34 的更新器（含 §9 修复）跑 dev34→dev35：**不再自杀了，但版本仍是 dev34**。日志：`pip exit=0` 后 2 秒 `update ok: now 1.2.126.dev34`，`relaunch: python -m doclens` → `[WinError 87]`。三个独立根因：

1. **pip exit=0 ≠ 装上了**。dev35 上传时间 09:19:49Z，更新器 09:21:26Z 跑——**97 秒后**。检测走 PyPI JSON 端点（即时）看到 dev35，pip 走 simple 索引（CDN 晚几分钟）看到的「最新」仍是 dev34，`--upgrade` 直接 "Requirement already satisfied" 退出 0、什么都没装。修正：① 目标**钉死** `doclens==<target>`，让 pip 抓具体文件而不是「最新」；② 装完**比对 `_installed_version_now()` 与 target**，不等按「索引未就绪」重试（3 × 30s），仍不等才 failed；③ `_installed_version_now` 直读 `dist-info/METADATA`，避开同进程 metadata 路径缓存。pip 非 0 退出是真失败，不重试。
2. **发起实例没被发现**。发行版 GUI 经 distlib 启动器启动，cmdline 是 `python.exe C:\…\Scripts\doclens`（**无 `.exe`**），`_GUI_MARKERS` 两条（`-m doclens` / `doclens.exe`）都匹配不上 → discover 列表里只有 mcp 和 launcher，没有 gui → prepare 从未被调用。修正：marker 加 `scripts\doclens` / `scripts/doclens`；discover 顺带把 cmdline 原样带回（取 `--port`、relaunch 用），`_port_from_argv` 让端口在 discover 阶段就到位，不必等 psutil 连接表。
3. **relaunch 丢子命令 + WinError 87**。distlib 启动器形态下 `sys.argv` 只有 `["…Scripts\doclens"]` 一项（`gui --port -C` 在进程 cmdline 里但不在 `sys.argv`），`launch_cmd_for` 归一后成了裸 `python -m doclens`；且 `CREATE_NEW_CONSOLE` 叠在 DETACHED 父进程上在 Win 上报参数错误。修正：归一后的 argv **不含 `gui` 就整个丢掉**按 port/workdir 重组；去掉 `CREATE_NEW_CONSOLE`。没应答 prepare 的实例也入 collected（带 discover 时的 argv），不再只靠发起方兜底。

**教训**：自更新的「检查」和「安装」走的是两条不同的 PyPI 通道（JSON vs simple），它们之间有几分钟窗口——任何「检测到就能装上」的假设都不成立，pip 之后必须验版本。

### 11. dev37 真机成功，但升级后「原来的窗口退出了」（2026-12-24）

dev36→dev37 是**第一跳完整走通**的链路（12 秒：发现→杀→pip 钉版本→验版本→relaunch→对账），Windows 单实例自更新至此验收通过。但用户立刻发现新代价：服务跑在**没有窗口的后台孤儿进程**里（pid 24016，父进程已不存在）——旧启动器被杀，原终端窗口随之关闭；`relaunch` 用 `DETACHED_PROCESS` 裸拉，新实例不依附任何终端，用户看不到进度、无法 Ctrl+C、甚至不知道它在哪（本机的 AI 助手就跑在这个孤儿进程里，杀它等于杀死对话）。

修正：Windows `self` 场景的 relaunch 改为 **`CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP`**（不再给 `DETACHED_PROCESS`）——新进程自带控制台窗口，和手动启动一样。两个 Windows 子进程 flag 的互斥是此前一串事故的共同根源，本次一并澄清：

| flag 组合 | 结果 | 来源 |
|---|---|---|
| `DETACHED_PROCESS \| CREATE_NEW_PROCESS_GROUP` | 正常执行，但**无窗口孤儿**；`children(recursive)` 里仍是自己（§9） | dev37 |
| `DETACHED_PROCESS \| CREATE_NEW_CONSOLE` | **WinError 87**（一个要无控制台、一个要新控制台） | dev35 |
| `CREATE_NEW_CONSOLE \| CREATE_NEW_PROCESS_GROUP` | **正常执行 + 有窗口**（2026-12-24 探针 G 实测） | dev38 采用 |
| `cmd /c start "<title>" <cmd>`（替代方案） | 本机 Win11 上**无论父进程有无控制台都静默不执行**（探针 D/E）——放弃 | 2026-12-24 |

注意 §9 的「detached 子进程仍在父进程树里」结论不变：`CREATE_NEW_CONSOLE` 同样不改父子关系——`graceful_stop` 的 self/ppid 排除仍然必需。

### 12. dev39 真机：pip exit=1 的「索引未同步」没进重试分支（2026-12-24）

dev38→dev39：新 pwsh 窗口正常弹出、服务正常起来，但版本仍是 dev38。日志：`pip exit=1` + `ERROR: No matching distribution found for doclens==1.2.126.dev39 (available: …, 1.2.126.dev38)`。原因：用户点升级时 simple 索引还没同步到 dev39，钉死版本后 pip **找不到目标发行版、退出 1**——而 §10 写的重试只覆盖「exit=0 但版本没变」（dev35 的形态），并明确规定「pip 非 0 是真失败，不重试」，于是典型的索引未同步被误判为不可重试，直接 failed + relaunch 旧版本。

修正：新增 `_index_not_synced(stderr, target)`——`No matching distribution found for doclens==<target>` 或 `Could not find a version … ==<target>`（且 target 出现在错误文本里）= 索引未就绪，重试；其余非 0（依赖冲突 / 权限 / 网络中断）仍是真失败不重试。重试窗口从 3×30s 放宽到 5×45s。同时 pip 加 **`--no-cache-dir`**（用户提醒的盲点）：pip 默认 HTTP 缓存会缓存 simple 索引页，即使服务端已同步，本地 pip 仍可能拿到旧索引响应——此前重试逻辑全建立在「服务端未同步」的假设上，没考虑本地缓存这一层。

**教训**：给「临时性失败」分类时要穷举同一根因的全部表现形态。simple 索引未同步在 pip 上至少有三种形态：already satisfied（不钉版本）、版本没变（exit=0）、找不到目标版本（exit=1）——按 exit code 分对错是错判，要按错误语义分类。而「索引未同步」本身也有两层：服务端 CDN 传播 + **本地 HTTP 缓存**，只处理一层不够。

### 13. dev41 真机：新窗口是黑窗、没有 doclens 输出（2026-12-24）

dev40→dev41 自更新成功（51 秒装上、relaunch 正确），但新开的控制台窗口**全黑**，pip 和 doclens 的输出都看不到。日志里却发现 doclens 的输出（`[变更检测中]`、`Uvicorn running on ...`）写进了 `update.log`。

原因：`relaunch` 给 Popen 传了 `stdin=subprocess.DEVNULL`。只要传了任意 std 句柄，subprocess 就置 `STARTF_USESTDHANDLES`，把 **stdout/stderr 一并绑成父进程（更新器）的句柄**——而更新器的输出在拉起时被重定向到了 `update.log` 文件。于是新进程有了控制台窗口，三流却仍指向日志文件。探针实测（DETACHED 父进程 + `CREATE_NEW_CONSOLE`）：传 `stdin=DEVNULL` → `stdout.isatty()=False` 且 print 落进父进程日志；**不传任何 std 参数 → `isatty()=True`**，输出进新窗口。

修正：Windows relaunch **完全不传** `stdin`/`stdout`/`stderr`，只传 `creationflags=CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP`；测试断言 `"stdin" not in kwargs`。

补充说明：**pip 的输出看不到是正常的**——pip 跑在所有旧实例退出之后、新窗口打开之前，那几十秒本来就没有窗口。它的完整输出记 `update.log`（装后 3 秒尾部也进了状态文件的 `message`）。能看到窗口的应该是 doclens 自己的启动与索引输出。

### 14. 后台静默提醒（2026-12-24 用户需求）

此前只有用户主动点「检查更新」才知道有新版本——大多数人永远不点。加**不打扰**的自动检查（`utils/update-notifier.ts` + `app-bar` 角标）：

| 维度 | 决定 | 理由 |
|---|---|---|
| 频率 | 每 24h 一次，`localStorage` 记上次检查时间（跨重启生效） | PyPI 请求可忽略；更勤只会制造噪音 |
| 时机 | 启动后延迟 60s | 不与首屏索引抢带宽 |
| 提示形态 | 头像右上角一枚小红点（`title` 带版本号）+ 用户菜单「关于」项高亮显示「有新版本 X」 | 不弹 toast、不出模态：静默可见，想升再点 |
| 去重 | **同一目标版本只亮一次**：用户点开「关于」即 `markSeen(version)`，之后该版本不再亮 | 反复提醒同一件事就是骚扰 |
| 静默失败 | 网络不通 / 404（开发态、容器）/ 已是最新 → 什么都不显示，不记错误 | 提醒是锦上添花，不能因为提醒失败打扰用户 |
| 跳过 | 开发态（`/api/health.dev`）不查；升级进行中（`pending_update` 标记）不查 | 开发态无入口；升级中不要再叠一层 |
| 升级后 | 旧页面的 `localStorage` 标记被新 app-bar 继承：24h 节流与 seen 都跨重启 | 不会升级完立刻又亮一次 |

`dev` 判定在 app-bar 挂载时单独探一次 `/api/health`（拿不到按开发态 = 不查：**宁可漏提醒不骚扰**）。

### 15. 真机：非发起实例重启后工作目录落到 ~/.doclens（2026-12-25）

双实例升级（8000 / 8001 两个工作目录），发起实例正确回到原目录，另一个实例（8001）没应答 prepare → 重启后工作目录成了 `~/.doclens`。日志：`instance pid=6592 did not answer prepare (port=8001)` → `relaunch: … gui --port 8001`（**没有 -C**）。

两个根因叠加：① `graceful_stop` 对没应答的实例塞 `workdir=""`，`launch_cmd_for` 见空就不传 `-C`；② 更新器的 cwd 是 `~/.doclens`（`spawn_agent` 用 `cwd=state_dir()` 拉起），子进程继承它，而 doclens 没有 `-C` 时按「当前目录」当工作目录。

修正（三级兜底 + 两道保险）：
- 没应答 prepare 时 workdir 兜底：**进程 cwd**（psutil，doclens 启动即 `chdir(workdir)` 所以 cwd 就是工作目录）→ **cmdline 的 `-C`/`--workdir`** → 空。
- `relaunch` 的 `Popen` 显式传 `cwd=workdir`（目录存在时），不再继承更新器 cwd；空 workdir 不传 `-C`（读 `CORTEX_WORKDIR` 配置），**绝不传空串**。
- `launch_cmd_for`：argv 里的 `-C` 与实例自报 workdir 不一致时**以自报为准**（自报 = 运行时真实 `search_path`；argv 可能是启动器占位或上次错落的值）；`_strip_workdir_args` 剥离时保留其余参数（`--port` 不被误删）。
- `_probe_prepare` 失败时记 HTTP 状态码 / 异常类型——「did not answer」太笼统，排查时无从判断是 token 不对还是进程卡死。

**未解之谜**：8001 为什么没应答 prepare 没有定论（它是 dev42 代码、端点存在、token 同一份状态文件）。可能：它当时的工作目录已是 `~/.doclens`（上一次升级的受害者）导致 `_installed_only` 或索引异常，或 prepare 的 token 校验时序（状态文件刚写、另一实例读到旧 token）。现在有状态码日志，下次复现可直接定位。

### 16. 真机：升级后页面回退到老前端 + 会话列表串目录（2026-12-26）

dev47→dev48 升级成功，8000 实例正确回到 dev48。但用户另一个标签页（`localhost:8001`）显示**老前端**（没有「检查更新」按钮）且**会话列表是另一个工作目录的**。

**不是升级器的 bug**：8001 实例在升级前就已退出（昨晚 relaunch 后到今早之间关掉了），今早 discover 列表里没有它，升级器只重启了 8000——正确行为。

根因是 **Service Worker 的离线回退**（ADR-0126）：SW 对 HTML 是 network-first、失败回退缓存；对 `/assets/*` 是 cache-first。8001 后端死后，该标签页 reload 时 HTML 请求失败 → 回退到**缓存的旧 `index.html`** → 它引用旧 hash 的 bundle → cache-first 命中 → 整套旧前端被完整复活，看起来像「应用还在、只是版本老了」。「会话列表串目录」是它的副作用：该标签页 localStorage 存的是 8001→`doclens-site` 的会话 id，旧 bundle 拿这些 id 去请求。「后端确实 48」是用户另开的 8000 标签页，不是同一个页面。

修正（`update-overlay.ts`）：升级完成 reload 前**先卸 Service Worker + 清 caches**（`_hardReload`）——升级窗口里新实例可能短暂不可达，直接 reload 会落进同一个回退陷阱拿到旧 HTML。卸载后 reload 直连后端拿新 HTML；新 SW 随页面加载重新注册。

**更大的教训**：SW 的离线缓存让「后端死了」看起来像「应用还在」——这对 PWA 离线是特性，对排障是陷阱。连着已死后端的标签页会伪装成正常运行。本决议不动 SW 策略（离线是 ADR-0126 的设计目标），但升级路径必须绕开它。

### 17. 真机：升级后发行版变开发版、数据目录从 .doclens 变 .cortex（2026-12-26）

用户升级后看到后端版本对了、工作目录对了，但**数据目录变成了 `.cortex`**——发行版被当成开发版。根因是 `relaunch` 用 `python -m doclens gui --port N -C W` 形态重启：

**`python -m <pkg>` 会把 cwd 塞进 `sys.path[0]`**。当 cwd 恰是 doclens 源码仓库根（本机 `1125-1` 就是知识库工作目录），`import doclens` 命中的是**源码树** `1125-1/doclens/__init__.py` 而不是 site-packages → `is_installed_mode()`（`config.py:15-33`，判据 = `__file__` 路径含 `site-packages`）判 False → `data_dirname()` 返回 `.cortex`。`doclens.exe` 启动器形态的 `sys.path[0]` 是 Scripts 目录，不受影响——这解释了为什么只有 relaunch 出来的实例中招。

实证（本机，base python）：
- cwd=`1125-1`，`python -c 'import doclens'` → `1125-1/doclens/__init__.py`，`is_installed_mode=False`
- 同 cwd，`python -P -c 'import doclens'` → `...site-packages/doclens/__init__.py`，`is_installed_mode=True`

修正：`_ensure_safe_path()`——`launch_cmd_for` 产出的 `-m doclens` 形态**一律插 `-P`**（Python 3.11+ safe_path，不把 cwd/script 目录加进 sys.path；`pyproject.toml` 要求 ≥3.11 所以总可用）。已有 `-P`/`-S` 或非 `-m`（启动器路径）不动。

**教训**：「重启命令怎么写」和「进程以什么身份运行」是同一件事——`sys.path` 的隐式 cwd 注入会让同一个包在源码树和 site-packages 之间漂移，所有依赖 `__file__` 判形态的代码（`is_installed_mode`、`_DEV_MODE`、数据目录归属）都会跟着错。凡 spawn 一个「必须跑发行版」的 Python 进程，要么用启动器入口、要么 `-P`。

## 否决方案

- **GUI 进程内 `subprocess.run(pip)` 后 `os.execv` 自替换**：Windows 文件锁 → 半升级；`os.execv` 在 Windows 语义不完整；没有父进程负责重启。
- **按端口杀进程**（复用 `_kill_port_process`）：发行版端口按 ADR-0044 递增，发起方端口 ≠ 其他实例端口，按端口杀既漏又可能误杀无关服务；改为 psutil 按解释器身份发现。
- **信 `runtime_instances.json` 做实例清单**：实测有陈旧条目，且不登记 MCP 子进程。
- **升级 planify / treesearchlib 三包写死**：绕过 doclens 的依赖解析；`>=` 下限已把配套版本锁好。
- **手动渠道切换开关**：用户明确不要；渠道是已装版本的事实延伸。
- **前端用 SSE 推 pip 进度**：推送方（本进程）在安装期间已死，没有进度事件可依赖；阶段文案改由 health 探测结果驱动。

## 后果

- 新增 `doclens/updater.py`、`doclens/update_agent.py`、`api/update.py`、前端 `api/update.ts` / `utils/update-pending.ts` / `components/update-overlay.ts`；`launch_app` 改显式 `uvicorn.Server`；`employee_runner.active_count()` 公开（prepare 自报 busy）。
- 更新期间**本机所有发行版实例中断**（含进行中的对话与派活，prepare 自报 `busy` 留档供日志追溯）；确认框明示。
- 升级失败（断网 / 依赖冲突）时 pip 不改 site-packages（pip 事务性），relaunch 旧版本 + 日志呈现；agent 自身被杀 → 锁随句柄消失、状态文件停在 `pending` → 下次对账判 `stale`。
- **未真机验收**：pip 真实升级 + 多实例重启链路只做了单元级覆盖（锁 / 发现过滤 / pip 命令组成 / 端点门禁 / 前端状态机 / Linux 分流的 plan 判定与 argv 归一），Windows 需从关于弹窗走一遍；**Linux 侧连真机都没有**——`--user` 判定、systemd 分流、`start_new_session` 拉起全靠逻辑推演，首次 Linux 部署自更新前必须在真实发行版上验证。
- 相关：ADR-0044（端口递增，relaunch 按原端口可能再递增——实例回来端口未必不变，前端 reload 后走同源无感）、ADR-0126（新 bundle 靠 SW 版本）、ADR-0127（遮罩轮询独立于既有轮询体系）、ADR-0069（`runtime_instances.json` 不作权威源）。

### 18. 腾讯云 Linux 真机：uv venv 下 discover 返回 0 个进程（2026-12-26）

腾讯云 Linux（uv 建的 venv `~/.venvs/doclens-py313`）点升级：`pip ok` 装上 dev55，但**老实例一个没杀**，新实例跳到 7061/7062（ADR-0044 端口递增），前端一直轮询旧端口 7060 → 用户看到「没升级」。日志：`discovered 0 process(es)`。

**根因**：`_same_install` 按 psutil 的 `exe` 与 `sys.executable` 比较解释器路径。**uv venv 下 psutil 的 exe 是 base 解释器**（uv 把 venv 的 python 链到 base），而 `sys.executable` 是 venv 路径——两者不等，放宽的「同目录」也不等 → 全部判 False，一个进程都没发现。此前为 Windows 开发的「venv 排除」规则还会误伤**合法的 venv 发行版安装**（uv/pipx 本来就把发行版装进 venv）。

修正：
- `_same_install` 主判据改为 **cmdline[0] 的解释器路径**（不是 psutil exe）：uv venv 下 `realpath(cmdline[0]) == realpath(sys.executable)` 两边都解析到同一个 base 解释器，因此相等。另一 venv（开发版）realpath 不等 → False。去掉「路径含 venv 段就排除」的规则（它误伤 uv venv 发行版）。
- `prepare` 响应带 `dev` 标志：同解释器但跑源码树的实例（开发版）不杀、不重启（原来靠 exe 路径区分，现在靠 prepare 握手自报）。
- **端口递增感知**：relaunch 后 `_probe_actual_ports()` 扫「原端口 +1..+20」找有 `/api/health` 应答的端口写回状态文件；前端 overlay 旧端口持续失败 >10s 后 `_findMovedInstance()` 扫邻近端口，找到 version 匹配 target 的实例则跳过去。

**Linux 首次真机**：pip 安装本身成功（`pip_target_flags` / `pip_writable` / `--no-cache-dir` 都正常），此前 §7 的 Linux 分流推演成立；真正没料到的是 **uv venv 的 exe 路径**——它和 Windows venv trampoline 是同一类坑的两种表现（psutil exe 与 sys.executable 在 venv 下永远可能不同），判据必须用 cmdline[0]。

### 19. 腾讯云 Linux 第二次：`_GUI_MARKERS` 不认 `<venv>/bin/doclens`（2026-12-30）

dev56（含 §18 的 cmdline[0] 修复）升到 dev59：日志 `discovered 1 process(es): 476278:mcp`——**MCP 被发现了，GUI 没有**。老实例仍占 7060，新实例跳 7061。

根因：GUI 的 cmdline 是 `/home/lianghao/.venvs/doclens-py313/bin/python /home/lianghao/.venvs/doclens-py313/bin/doclens gui --port 7060 -C /home/lianghao/base`——entry point 路径是 Linux 的 `<venv>/bin/doclens`，而 `_GUI_MARKERS` 只有 `("-m doclens", "doclens.exe", "scripts\doclens", "scripts/doclens")`，四个一个都匹配不上。MCP 是 `-m doclens.arxiv` 含 `-m doclens`，所以反而被发现了。

修正：`_GUI_MARKERS` 加 `"/bin/doclens"`，并在 `discover` 分类里加 `low.replace("\\", "/")` 后含 `/bin/doclens` 的兜底分支。

**教训（第三次同构错误）**：实例发现的判据一直在「路径字符串 marker」上栽跟头——Windows 的 `Scripts\doclens.exe`、venv trampoline 的 `exe`、uv venv 的 `bin/doclens` 三种形态各不相同。正确分层是：**解释器身份用 cmdline[0] 的 realpath（与 sys.executable 比较），进程角色用「是否为 doclens CLI 入口」判定**——入口有两种形态（`-m doclens` 模块式、脚本路径式），脚本路径式应认「basename 是 `doclens` 或 `doclens.exe`」而非完整目录前缀，这样 `Scripts/doclens`（无扩展名，§10 那次）、`bin/doclens`、`Scripts\doclens.exe` 三类都覆盖。
