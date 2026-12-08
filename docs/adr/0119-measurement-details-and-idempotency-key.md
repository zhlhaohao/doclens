# ADR-0119: 宿主度量的实现细节与派活幂等键

- 状态：已接受
- 日期：2026-12-08（**补记**——ADR-0072 覆盖决策，本篇补实现细节）
- 关联决议：ADR-0072（任务明示要求由宿主度量）、ADR-0070（数字员工）、ADR-0116（派活并发）、ADR-0067（会话内编排）、ADR-0068（派活归属）

> **为什么补记**：ADR-0072 定义了「宿主度量、评审员判定」的原则与四类度量项，
> 但**实现层的六个细节**——中文数字归一、可计数扩展名、检索量工具白名单、
> 线程池约束、`generic` 档实际并入 strict、幂等键格式——零记录。
> 其中检索量白名单在 2026-12-08 刚扩过（Semantic Scholar 核实工具）。

## 一、度量实现细节（`doclens/web_v2/employee_requirements.py`）

### 1. 中文数字归一（:202-239）

`_normalize_cn_numerals` 把紧跟单位词的中文数字替换为阿拉伯数字：
「不少于一万字」→「不少于 10000 字」。

**支持口语省略尾单位**：「一万二」= 12000（省略「千」，:229 注释）、
「十万」= 100000（:215）。

**为什么在解析前归一**：让后续正则只处理阿拉伯数字，省掉位置映射（:239 注释）。

### 2. 可计数扩展名（:43-46）

| 集合 | 扩展名 | 读取方式 |
|---|---|---|
| `TEXT_EXTS` | `.md` / `.markdown` / `.txt` / `.rst` | 直接按文本读 |
| `PARSER_EXTS` | `.docx` / `.pdf` / `.html` / `.htm` / `.pptx` | 走 treesearch 解析器取纯文本 |
| 其余 | — | **不可计数**，跳过并注明 |

### 3. 排除子目录（:40）

`EXCLUDED_SUBDIRS = {"tmp", "论文"}`——临时文件与下载的论文工作副本不计入字数与章节
（ADR-0117 §2）。

### 4. 检索量工具白名单（:48-62）——**搜索不算**

三组工具（按来源去重）：

| 组 | 工具 |
|---|---|
| `ARXIV_DOWNLOAD_TOOLS` | `mcp__arxiv__download` / `download_pdf` / `download_many` |
| `WEB_FETCH_TOOLS` | `mcp__anysearch__extract` / `webfetch` |
| `S2_VERIFY_TOOLS` | `mcp__semantic_scholar__verify` / `verify_many` |

**关键口径**（:48-50 注释）：

> 计入「互联网检索量」的工具（按来源去重）。**搜索调用不算——只拿到摘要，没有取到正文**；
> 本地读取与知识库搜索一律不算。

**2026-12-08 扩充 S2 核实工具**（:57-61 注释）：

> 核实候选论文真实性也是「取到资料」，计入检索量。此前员工用 bash 直调 S2 API 时
> 核实工作对宿主不可见——**32 份资料落盘被记成 0 检索量**。

即：员工绕过 MCP 走 bash 调 API 时，宿主无法从工具名识别——这是工具白名单机制的固有局限。

### 5. 图表度量不走工具调用记录（:74-76）

> 图表产出不在工具调用记录里（绘图脚本经 shell 运行，**工具名无法区分画图与其他命令**），
> 按**产物目录里的图片文件 + 正文内嵌引用**度量。

`IMAGE_EXTS`（:69-71）7 种 + `FIGURE_WORDS` 正则（:73）匹配「图表/配图/插图/图片/组图/图」。

### 6. 档位：`generic` 实际并入 strict

`MEASURABLE_TIERS = {"strict", "flex", "generic"}`（:64），
但 `Requirement.tier` 注释仍列 `vague` / `generic`——解析层**不产生 `generic`**，
它实际并入 `strict` 处理（代码与注释有偏差）。

`FLEX_TOLERANCE = 0.10`（:37）——`flex` 档容差 ±10%。

### 7. 度量必须在线程池跑（:20-22）

> treesearch 解析器是 async、同步驱动用 `asyncio.run`，
> 故 `measure()` **不能在事件循环线程内调用**——调用方须经 `asyncio.to_thread`。

### 8. 度量只在「先做后评」下适用（:18-19）

> **只在先做后评下适用**（先评后做完全不做）：既有对象本来就有字数和章节，
> 预检时达标不代表员工做了事；「新增了多少字」在非 git 目录无法有意义地度量。

## 二、派活幂等键与来源前缀（`employee_service.py`）

### 1. 幂等键格式（:24）

```python
_REQUEST_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
```

首字符必须字母数字（防以 `.` / `-` 开头），总长 ≤128。

### 2. 每键一把锁（:26-27,110-111）

`_dispatch_locks: dict[tuple[str, str], asyncio.Lock]`——键是 `(origin_scope, request_id)`，
用 `threading.Lock` 保护字典本身（`setdefault` 原子获取）。

**幂等真相源**不是内存锁，而是持久 `assignment_start` 事件的 `origin_scope + request_id`
（`employee_service.py:92-126`）——锁只防并发，判定靠持久事件（重启后仍有效）。

### 3. 来源前缀三种（:228-258）

| 前缀 | 含义 |
|---|---|
| `session:<id>` | 主会话内派活（ADR-0067/0068） |
| `http:<emp_id>` | HTTP 端点直接派活（无来源会话） |
| `mcp:<client_scope>` | 经 MCP stdio 派活（ADR-0069），`client_scope` 缺省 `"default"` |

只有 `session:` 前缀能反查来源会话（:253-255）。

### 4. `wait_assignment` 轮询（:188-209）

上限 60s、**250ms 轮询**、`timeout=0` 为纯查询。
`employees/server.py` 的 HTTP 超时 = 等待超时 + 30s（:43-46,176-187）。

## 后果

- **检索量依赖工具白名单**：员工绕过 MCP 用 bash 调 API 时宿主不可见——
  2026-12-08 的 32 份资料记成 0 就是这个问题的表现（已通过加 S2 工具部分缓解）。
- **中文数字归一降低解析复杂度**：只处理阿拉伯数字。
- **不可计数扩展名会跳过**：`.xlsx` / `.ppt`（旧格式）等不在两个集合里，度量时标 `skipped`。
- **度量必须走线程池**：调用方漏了会在事件循环里 `asyncio.run` 报错。
- **`generic` 档注释与实现不符**：`Requirement.tier` 注释列 `generic`，解析层不产生。
- **验证**：`tests/test_employee_requirements.py`、`tests/test_employee_orchestration.py`、
  `tests/test_employees_api.py`、`tests/test_employees_stdio_mcp.py`。
  **中文数字归一与 S2 工具扩充无专门测试**。
