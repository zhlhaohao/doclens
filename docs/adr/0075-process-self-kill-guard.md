# ADR-0075: 进程自伤守卫——终止类命令在进程内核对身份（fail-safe 拒绝）

- 状态：已接受
- 日期：2026-12-08（**补记**——实现于 2026-10-28 事故当日，本篇事后记录）
- 关联决议：ADR-0021（外部访问门禁——管**路径**，本篇管**进程**）

> **为什么补记**：这是一次真实事故驱动的安全机制，有明确动机、三层判定与 fail-safe 取舍，
> 且与 ADR-0021（路径门禁）互补——但零 ADR 记录。守卫代码的注释是唯一的决策载体。

## 背景（2026-10-28 事故）

agent 在清理「疑似残留实例」时执行：

```
Stop-Process -Id <pid> -Force
```

而该 PID 恰是**承载本次对话的宿主进程自己**。工具代码就运行在那个进程里，
命令成功 = 对话后端即刻消失，日志戛然而止、**无任何崩溃留证**（区别于原生崩溃——这正是最难排查的形态）。

根因是结构性的：**agent 无法从命令文本判断目标是谁**。危险命令关键词过滤（`_is_dangerous`）
只认 `rm -rf /`、`sudo` 这类字面量，对「杀掉某个 PID」完全无感——而 PID 是运行时事实，不是文本特征。

## 决策

新增 `planify/tools/process_guard.py`（291 行，宿主无关的中性组件），
入口 `check_kill_command(command) -> Optional[str]`：`None` = 放行，`str` = 拒绝文案。
**拦截以错误文案经工具错误通道返回给模型，不抛异常**（:235-241）——让模型能读到改法并重写命令。

### 1. 三层身份判定（杀掉即「自伤 / 连坐」的集合）

| 层 | 判定对象 | 实现 | 行号 |
|---|---|---|---|
| 1 自身 | `os.getpid()`——工具执行就在宿主进程内，天然权威 | 直接取 | :11、判定 :252-255 |
| 2 父链 | 杀掉会连坐宿主的进程（启动脚本 shell、终端、桌面） | `_ancestor_pids()` 用 `psutil.Process().parents()` 上溯 | :148-158、判定 :256-262 |
| 3 同名 | 无 PID 的按名杀伤（`taskkill /IM python.exe`、`Stop-Process -Name python`） | `_collect_identity_names()` 收集身份链全部可执行名（小写，含去 `.exe` 变体） | :175-198、判定 :265-271 |

第 2 层的身份集合带**进程内缓存 + `threading.Lock`**（`_identity_pids`，:161-167）。
缓存的代价被明确接受：祖先退出后 PID 残留、Windows PID 复用可能误拦——**方向是 fail-safe**（:139-141）。

`psutil` 按可选导入（:41-44，注释「守卫不因它缺席而崩」）：缺失时父链退化为空集（只守自身）、名字收集只加 `sys.executable`（:151-152、:188）。
（事实注：`pyproject.toml:71` 已声明 `psutil>=5.9.0`，实为硬依赖，可选导入是防御性写法。）

### 2. 动态投喂一律拒（等价于无差别杀伤）

`_RE_DYNAMIC_TARGET`（:98-105）四条规则，**判定优先于 PID/名称提取**（:245-248）：

1. `\|\s*Stop-Process`——管道喂入（`Get-Process x | Stop-Process`）
2. `kill` 紧跟 `` ` `` 或 `$`——命令替换（`kill $(...)`、`kill $PID`）
3. `-InputObject\b`
4. `\bpkill\s+-f\b`——`pkill -f` 按命令行杀，**无法静态核对，一律保守拒**（:16）

补充：pkill/killall 模式词含正则元即拒（:273-287）；有终止语义但提不出任何目标 → 保守拒（:289-291）。

### 3. 裸词 kill 不算终止语义（防误伤）

原则写在文件头：「非终止语义 → 放行（零开销路径）。裸词 kill 不算语义（防 `git commit -m "kill bug"` 类误伤），
必须跟 PID / 名称 / 动态形」（:26-27）。

- `_RE_KILL_PIDS` 要求 `kill` 后接 flags + 至少一个 `\d+`，且 kill 前后不能紧邻 `.\w-`（:52-56）；
- `_RE_KILL_NAME` 要求 `kill -Name <x>`（:57-60）；
- 防绕过例外 `_RE_KILL_SUBST`：「kill 词形 + `$` / `` ` `` = 必杀意图」，**先于**裸词规则（:62-64）；
- `_has_kill_semantics()` 汇总 7 个语义正则（:66-79）。

### 4. 拦截层级：危险命令过滤之后，且后台不是绕行通道

调用点在两个 shell 工具与后台管理器，**都在 `_is_dangerous` 之后**：

| 入口 | 顺序 | 行号 |
|---|---|---|
| `run_bash` | `_is_dangerous`（:403）→ `check_kill_command`（:406-408） | `tools/basic.py` |
| `run_powershell` | Windows 检查（:455）→ `_is_dangerous`（:458）→ `check_kill_command`（:461-463） | `tools/basic.py` |
| `BackgroundManager.run` | 审计 call → `_is_dangerous`（:143-148）→ `check_kill_command`（:151-157） | `managers/background_manager.py` |

后台侧的封堵意图写明：「后台同样不是绕行通道（防模型被拦后改走 background_run 杀宿主）」
（`background_manager.py:149-150`）——拦截时**不建任务不启线程、直接返回错误**，审计仍记 `status=blocked`（:139-157）。

## 被否决的方案

- **只做关键词黑名单**（如拦 `Stop-Process`/`taskkill` 全部）——否决：清理无关残留实例是正常运维操作，
  一律拦会让 agent 无法自清环境；守卫的价值恰在「精确判定目标是谁」。
- **靠 agent 自觉（提示词要求「别杀自己」）**——否决：agent 拿不到自身 PID 与父链，提示词无法给出可执行判据。
- **在宿主侧（doclens）做**——否决：工具执行发生在 planify 进程内，身份核对的权威在框架侧；
  且 guard 是宿主无关的中性组件，两侧都能用。
- **动态投喂放行**（信任管道里的进程列表）——否决：等价于无差别杀伤，无法静态核对。

## 后果

- **fail-safe 方向固定**：宁可多拦一次让模型改写，不放行自伤（:18）。误拦代价是一次模型重写；
  漏拦代价是对话后端无声消失。
- **正常操作不受影响**：显式 PID 与 {自身 ∪ 祖先} 无交集即放行（清理无关残留实例）；
  显式名称未命中身份链即放行（`taskkill /IM notepad.exe`）。
- **错误文案承担引导职责**：四种文案常量（`_MSG_SELF/_MSG_ANCESTOR/_MSG_NAME/_MSG_DYNAMIC`，:211-232）
  均含 PID 与改道指引——这是「拦截而不中断」的必要条件。
- **验证**：`tests/test_process_guard.py`（docstring 自述「覆盖 2026-10-28 事故的全部命令形态 + 正常操作不误伤」）：
  `TestAccidentForms`（13 例：Stop-Process 自身/祖先、Git Bash task PID、taskkill 按 PID/按名、
  unix kill、`kill` 多 PID 含自身、管道 Stop-Process、命令替换、`pkill -f`、`pkill python`、无目标 Stop-Process）、
  `TestNormalOps`（6 例：无关 PID / 无关名 / notepad / 无 kill 语义 / killall 无关）、
  `TestToolIntegration`（bash 拦截 / powershell 拦截 / 正常放行 / background_manager 拦截）、
  `TestMessageQuality`（文案含 PID 与指引）。身份集合用 monkeypatch 固定，测试不依赖真实进程树。
- **同日另一起事故不属本篇**：`planify/core/logging_capture.py:3-9` 记的 2026-10-28 事故是
  `async generator already executing` 只进 console 不进 log——归 ADR-0084。
