# ADR-0117: 产物目录命名、实验留档与 `assignment_record.json`

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0070（数字员工独立实体）、ADR-0072（任务明示要求宿主度量）、ADR-0116（派活并发与失败）、ADR-0063（技能预加载）

> **为什么补记**：ADR-0070 §2 只说「新建与派活一一对应的目录」，
> 但**命名规则、临时目录约定、模板拷贝语义、实验数据留档**零 ADR。
> `assignment_record.json` 是数字员工的**实验数据来源**（逐回合 token / 工具调用计数），值得正式记录。

## 决策

### 1. 产物目录命名：`<artifact_root>/<YYYYMMDD>-<slug>`

`doclens/web_v2/employee_runner.py:306-318`：

- `slugify(task, max_len=_SLUG_MAX)`（:306-311）：**保留 CJK**、去路径非法字符
  （`[\\/:*?"<>|\r\n\t]` → 空格）、空白转 `-`、截断到 `_SLUG_MAX`、去首尾 `-_ `、空则 fallback `"task"`；
- `assignment_dir`（:313-318）：`root / f"{stamp}-{slug}"`，**重名时追加 `-2` / `-3`**。

`artifact_root` 相对路径时相对 `workdir` 解析（:316-317）。
预设里 7 个员工的 `artifact_root` 均为 `"员工产物/<名>"`。

**为什么保留 CJK**：任务是中文的，slug 保留中文让目录可读；
**为什么截断**：目录名过长在 Windows 上会撞路径上限。

### 2. `tmp/` 子目录不参与评审与度量

`employee_runner.py:115`：产物目录下的 `tmp/` 是临时文件区——
**不参与评审、不参与度量**（ADR-0072 的计数对象排除它）。

`论文/` 子目录（arXiv 下载强制落点，:117-123、:898-909）同样**排除在字数/章节计数之外**
（它是原始素材不是交付物）。

### 3. 模板整体拷入；模板缺失则删掉已建目录

`employee_runner.py:1042-1057,1801-1807`：

- 目录模板 `copytree`、单文件模板 `copy2`；
- **模板不存在 → 抛 `TEMPLATE_MISSING` 并删掉已建的产物目录**（不留空目录）。

**为什么删**：空目录会让「产物是否为空」的判断失真（ADR-0065 §8 已否决「目录是否为空」预检，
但目录留着仍是噪声）。

### 4. 实验留档：`assignment_record.json`（schema=1）

`employee_runner.py:198,220-249,1729,1375`：

派活结束时写 `assignment_record.json` 到产物目录（**失败不抛**——留档失败不该让派活失败）。

内容（:233 起）：

| 字段 | 含义 |
|---|---|
| `schema` | **1**（留档格式版本） |
| 逐回合记录（`_turn_record`，:201） | kind（work/review/…）、序号、token 消耗、error、附加信息（如 `declared`、`tool_rounds_cap`） |
| `n_recovered_by_submission` | 经独立交卷回合恢复的评审数（ADR-0101） |
| `n_review_failed` | 评审失败数 |

**用途**：数字员工的**实验数据来源**——逐回合 token 与工具调用计数，
用于评估「多少 token 换多少质量」「哪类任务容易失败」。

**为什么失败不抛**：留档是观测行为，不该影响主流程（与 ADR-0077 的 trace 同哲学）。

### 5. 内部技能加载器 `auto_refresh=False`

`employee_runner.py:1060-1068`：派活中技能清单**不热重载**——
派活开始时快照技能集合，避免中途技能变更导致同一派活前后不一致
（与 ADR-0078 的「轮内一致 = 轮首快照」同原则）。

### 6. `load_skill` 白名单外被 handler 拒绝

`employee_runner.py:761-773,1543`：`load_skill` 传入白名单外的技能名 → handler 拒绝；
且 loader 的 `set_disabled` 把白名单外技能**从清单隐藏**（模型看不到名字，也不会尝试加载）。

### 7. 写入边界：只拦「工作目录内、产物目录外」

`employee_runner.py:804-835,838-921`：

- 结构化写工具硬检查；
- shell 用正则扫「写信号后的路径」，**只拦「工作目录内、产物目录外」**；
- **家目录 / 临时目录不拦**（员工可能需要写配置、缓存）。

MCP 工具全部视为可写（保守计，:291-293 的 `is_writing_tool`）。

## 后果

- **产物目录可读且稳定**：日期前缀让目录按时间排序，中文 slug 让任务可辨。
- **重名追加 `-2/-3`**：同一天同一任务多次派活不会互相覆盖（ADR-0116 的多实例重复派活会走到这里）。
- **`assignment_record.json` 是实验数据**：schema=1 意味着格式可能演进——
  读取方应容错未知字段。
- **`tmp/` 与 `论文/` 的排除是度量正确性的前提**：计入会让字数/章节数虚高。
- **模板缺失即删目录**：不留空目录，但用户可能困惑「为什么目录消失了」（看错误码 `TEMPLATE_MISSING`）。
- **验证**：`tests/test_employee_runner.py`、`tests/test_employee_requirements.py`、
  `tests/test_employee_orchestration.py`。
  **`assignment_record.json` 的 schema 与字段无专门测试**。

## 修订（2026-12-11）：目录名改为日期 + 任务哈希

**原文**：`<artifact_root>/<YYYYMMDD>-<slug>`，slug 保留 CJK、截断 40 字符。

**实测问题**（本机 28 个产物目录）：全部 48–51 字符，26 个含中文标点
（`：，。（）「」`），且 40 字符截断总落在句子中间——`20261205-调研「AI-agent-的多智能体
协作框架」现状，写一份调研报告。要求：报告不少-2`，可读性等于没有。中文标点进路径还会
拖累正则（参考资料提取）、URL 编码、shell 引用。

**决策**：目录名 = `<artifact_root>/<YYYYMMDD>-<sha1(task)[:6]>`，定长 15 字符、纯 `[0-9a-f]`。
唯一性由哈希保证，同日同任务重复派活才追加 `-2`/`-3`。

**语义改由文件承载**：任务原文写入产物目录的 `_task.md`（员工 / request_id / 来源会话 /
开始时间 / 任务全文）。该文件是宿主元数据，**不参与字数与章节计数**
（`employee_requirements.EXCLUDED_FILES`）。

**并存**：旧目录（`YYYYMMDD-中文…`）与新目录同时存在，扫描逻辑都按 `YYYYMMDD-` 前缀，
无需迁移。`slugify()` 保留但不再用于建目录（仅人读短名场合）。
