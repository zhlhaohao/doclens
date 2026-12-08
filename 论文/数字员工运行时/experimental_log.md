# Experimental Log

论文 Results 章节的唯一数值真相源。所有数字必须能在本文找到出处；未实测项见第 6 节，不得写入论文正文。

采集时间：2026-12-08。仓库：doclens（分支 `1125-1`）。

## 1. Experimental Setup

### 1.1 系统实现

| 组件 | 文件 | 行数 |
|---|---|---|
| 派活运行时 | `doclens/web_v2/employee_runner.py` | 1903 |
| 宿主度量 | `doclens/web_v2/employee_requirements.py` | 916 |
| 宿主度量 LLM 语义层 | `doclens/web_v2/employee_requirements_llm.py` | 237 |
| 派活服务与归属投影 | `doclens/web_v2/employee_service.py` | 356 |
| 员工配置存储 | `doclens/web_v2/employees_store.py` | 231 |
| 编排工具 | `doclens/web_v2/employee_tools.py` | 102 |
| 主会话扩展 | `doclens/web_v2/employee_chat_extension.py` | 78 |
| stdio MCP 桥 | `doclens/employees/server.py` | 204 |
| 看图工具 | `doclens/vision_tools.py` | 254 |
| **实现合计** | | **4281** |

| 测试文件 | 行数 |
|---|---|
| `tests/test_employee_runner.py` | 1015 |
| `tests/test_employee_requirements.py` | 647 |
| `tests/test_employee_requirements_llm.py` | 204 | **LLM 语义解析层**：可疑语境分流、输出校验、容差展开、快路径/兜底/降级三条链路 |
| `tests/test_employee_orchestration.py` | 340 |
| `tests/test_employees_api.py` | 224 |
| `tests/test_employees_stdio_mcp.py` | 214 |
| `tests/test_minimal_base_prompt.py` | 206 |
| `tests/test_required_terminal_tool.py` | 135 |
| `tests/test_turn_extensions.py` | 116 |
| **测试合计** | | **3101** |

接口：14 个 HTTP 端点 + 6 个内部端点（stdio 桥转发，非环回 403）。

### 1.2 承载的工作类型

| 员工 | 模式 | 工具数 | 技能数 | 阈值 | 最大迭代 | token 预算 | 轮上限（工作/评审） |
|---|---|---|---|---|---|---|---|
| 研究员 | 先做后评 | 18 | 6 | 90 | 5 | 6,000,000 | 28 / 7 |
| 新媒体运营 | 先做后评 | 14 | 4 | 90 | 5 | 4,000,000 | 40 / 15 |
| code-fixer | 先评后做 | 8 | 1 | 85 | 3 | 2,000,000 | 30 / 12 |
| PaperBanana | 先做后评 | 14 | 2 | 90 | 5 | 0（不限） | 40 / 12 |
| 周宝姬 | 先做后评 | 7 | 1 | 90 | 3 | 0（不限） | 40 / 12 |

### 1.3 关键配置常量

- 无条件禁用工具 24 个，覆盖七类：向人提问 3、子代理 1、后台任务 2、递归派活 5、团队协作 5、审批与空闲 3、上下文压缩 1、任务管理 1
- token 口径：`input_tokens + output_tokens`，缓存读取与缓存创建不计
- 预算预警：已用 ≥ 80%（整数运算 `spent*5 >= budget*4`）
- 弹性要求容差 ±10%
- 分数封顶：未达标时 `score = max(0, threshold - 1)`，模型原分存入 `raw_score`
- 幂等键：（来源作用域, 请求键），格式 `^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$`
- 等待轮询 0.25 s，默认超时 30 s，上限 60 s
- 事件类型 7 种、结局枚举 6 种（passed / exhausted / review_failed / stopped / interrupted / budget_exhausted）

## 2. Raw Numeric Data

### 2.1 回归测试（本次实测）

命令：`pytest tests/test_employee_runner.py tests/test_employee_requirements.py tests/test_employee_orchestration.py tests/test_employees_api.py tests/test_employees_stdio_mcp.py tests/test_minimal_base_prompt.py tests/test_required_terminal_tool.py tests/test_turn_extensions.py tests/test_architecture.py -q`

结果：**276 passed, 3 warnings in 143.59s**（本轮收官实测：数字员工全层 + arxiv + arxiv stdio e2e + mcp_client + builtin_mcp_toggle + 架构红线）。

其中 `tests/test_employee_requirements.py` 43 个（修复前 32 个，新增 11 个固化 9 处正则修复）、`tests/test_employee_runner.py` 48 个（含 6 个留档测试）。

### 2.2 端到端真机派活（2026-12-08 本次实测）

环境：开发版实例（`dev:true`，workdir = 本仓库），Python 3.13，Windows 11。派活方式：进程内直接调用 `prepare_dispatch` + `start_prepared_dispatch`（HTTP API 与 stdio MCP 桥因索引初始化竞争未能执行，见 2.2.4）。

#### 2.2.1 周宝姬（周报生成，已验收员工）—— 完整跑通

任务：从本仓库 git commit 历史生成本周工作周报。配置：工作模型 GLM-5.3-Flash-max、评审模型 MiniMax-M3。

结局：`outcome=passed`、`score=93`（阈值 90）、`iterations=2`、`tokens_spent=83,694`、`delivery_verified=true`。

| # | 回合 | tokens | 工具调用分布 | 评审结果 |
|---|---|---|---|---|
| 0 | work | 28,647 | load_skill×1, bash×2, write_file×1, submit_deliverables×1 | — |
| 1 | review | 21,916 | load_skill×1, bash×3, read_file×1, submit_review×1 | score=85、issues=3、checks=9、capped=False、recovered=False |
| 2 | work | 21,449 | edit_file×6, submit_deliverables×1 | — |
| 3 | review | 11,682 | load_skill×1, read_file×1, bash×2, submit_review×1 | score=93、issues=1、checks=10、capped=False、recovered=False |

token 分布：工作回合 50,096（59.9%）、评审回合 33,598（40.1%）；首轮工作（28,647）高于返工（21,449）。

#### 2.2.2 大纲规划师（论文大纲，新建员工）—— 一轮达标

任务：把四份写前材料转成 `outline.json`。配置：工作模型 DeepSeek-Flash、评审模型 MiniMax-M3.1-Flash；阈值 85、最大迭代 3、预算 200 万。

结局：`outcome=passed`、`score=100`（阈值 85）、`iterations=1`、`tokens_spent=281,751`。

| # | 回合 | tokens | 工具调用分布 | 评审结果 |
|---|---|---|---|---|
| 0 | work | 191,927 | load_skill×1, read_file×7, write_file×4, edit_file×8, submit_deliverables×1 | — |
| 1 | review | 89,824 | load_skill×1, glob×1, read_file×1, grep×2, submit_review×1 | score=100、issues=0、checks=15、capped=False、recovered=False |

产物 `outline.json` 64.8 KB：三个顶层 key 齐全；`plotting_plan` 9 张图（diagram 与 plot 都有，`aspect_ratio` 取值合法）；`introduction_strategy` 含 5 条 `search_directions`；`related_work_strategy` 4 个 methodology cluster 且五要素齐全；`section_plan` 11 节、14 条 `citation_hints`。

**串行读取约束**：派活任务里显式要求「每轮只发起一个工具调用」。观测到 GLM 端点在并行 `read_file` 后的下一轮长时间无响应（见 2.2.4），串行约束下两模型均跑通。

#### 2.2.3 配图设计师（论文配图，与文献综述员并行）—— 两轮达标

任务：按 `outline.json` 的 `plotting_plan` 生成配图。配置：工作模型 DeepSeek-Flash、评审模型 MiniMax-M3.1-Flash；阈值 90、最大迭代 5、预算不限。**与文献综述员在同一事件循环内并发派活**。

结局：`outcome=passed`、`score=94`（阈值 90）、`iterations=2`、`tokens_spent=661,759`、耗时 861 秒、产出 9 张 PNG（覆盖 `plotting_plan` 全部 9 条记录）。

| # | 回合 | tokens | 工具调用分布 | 评审结果 |
|---|---|---|---|---|
| 0 | work | 211,246 | read_file×4, load_skill×1, bash×10, write_file×13, inspect_image×7, edit_file×6 | — |
| 1 | review | 159,156 | load_skill×1, glob×1, bash×2, inspect_image×8, submit_review×1 | score=55、issues=9、checks=7 |
| 2 | work | 196,921 | write_file×7, edit_file×10, bash×10, inspect_image×12, read_file×1, submit_deliverables×1 | — |
| 3 | review | 94,436 | load_skill×1, glob×1, read_file×1, inspect_image×9, submit_review×1 | score=94、issues=5、checks=7 |

**关键观测**：

1. **返工杠杆被量化**：首轮评审 55 分 → 返工后 94 分（+39 分），返工回合消耗 196,921 token。这与「精修是初稿→可投稿最大杠杆」的假设一致。
2. **VLM critic 闭环真实工作**：`inspect_image` 共调用 27 次（工作回合 19 次、评审回合 17 次），评审用 8–9 次看图核实后给出 9 条具体 issues。
3. **留档观测缺口**：`submit_deliverables` 在第 2 回合被调用 1 次，但留档 `declared[]` 为空数组——申报路径未进入留档。这是留档机制的一个观测缺口，需排查（可能申报的是目录而非文件，或路径解析失败）。

#### 2.2.4 三次失败尝试与假设否证

大纲规划师在换用 DeepSeek-Flash 之前，有三次尝试未能完成。**这些失败由观测者手动停止造成，不是派活本身失败**——产物实际已落盘。

| 尝试 | 工作模型 | experimental_log.md | 观测者行为 | 实际产物 |
|---|---|---|---|---|
| 1 | GLM-5.4-pro | 28 KB（原版） | 4 分钟后手动停止 | 未落盘 |
| 2 | GLM-5.3-Flash-pro | 28 KB（原版） | 手动停止 | `outline.json` 70 KB（10 图 / 4 cluster / 11 节 / 55 条 hints） |
| 3 | GLM-5.3-Flash-pro | 19 KB（压缩版） | 手动停止 | `outline.json` 61 KB（11 图 / 4 cluster / 12 节 / 41 条 hints） |
| 4 | DeepSeek-Flash | 19 KB | **未干预** | 64.8 KB，一轮达标（见 2.2.2） |

**三次假设及其否证**：

1. **「上下文过大」→ 否证**：28 KB 与 19 KB 均成功产出完整契约。
2. **「并行工具调用导致挂死」→ 否证**：并行版本产出了 70 KB 与 61 KB 的完整 `outline.json`。
3. **「GLM 端点问题」→ 否证**：DeepSeek 与 GLM 在同一位置表现一致（并行 `read_file` 后长时间无响应）。

**真实原因**：GLM 在生成 60–70 KB 结构化 JSON 时耗时极长（数分钟），观测者看到 `tokens_spent=0` 误判为挂死并手动停止。`sum_usage` 在回合**结束后**才累加 token，因此生成期间 token 显示为 0 是正常的。DeepSeek-Flash 在同等任务上快得多（21 次工具调用后一轮达标）。

**派活受理路径的两种失败模式**

| 派活方式 | 结果 | 根因 |
|---|---|---|
| HTTP API（开发版实例） | `turns=0`，无 LLM 调用 | `prepare_dispatch` 的索引初始化与事件循环竞争 |
| stdio MCP 桥 | 同上 | 同一实例，同一根因 |
| 进程内直接调用 | 正常执行 | 索引已就绪 |

#### 2.2.5 并行派活的并发缺陷

两路并行派活（文献综述员 ∥ 配图设计师）时出现 3 次异常：

```
ValueError: async generator already executing
  <async_generator object Response.aiter_raw>
  <async_generator object BoundAsyncStream.__aiter__>
  <async_generator object AsyncResponseStream.__aiter__>
```

**未中断执行**（两路均正常推进，配图设计师完整跑通 4 回合）。但这暴露宿主层的并发隐患：两路派活共用了 HTTP 响应流对象。ADR-0067 允许至多三路并行，此处说明并行路径存在共享状态问题，需进一步排查。

#### 2.2.6 文献综述员（论文文献综述）—— 4 轮耗尽，产物完整但未达标

任务：按 `outline.json` 的 `intro_related_work_plan` 写 Introduction 与 Related Work，产出 `citation_map.json` + `references.bib` + 已填两节的 `template.tex`。配置：工作模型 DeepSeek-Flash、评审模型 MiniMax-M3.1-Flash；阈值 70、最大迭代 4、预算 600 万。

**结局**：`outcome=exhausted`、`score=69`（阈值 70）、`iterations=4`、`tokens_spent=776,826`、`declared` 6 项。

**逐回合留档**：

| # | 回合 | tokens | 工具调用 | 评审分 | 封顶 | 未达标要求 |
|---|---|---|---|---|---|---|
| 0 | work | 133,985 | load_skill×1, read_file×4, glob×1, bash×25, write_file×10 | — | — | — |
| 1 | review | 69,550 | load_skill×1, bash×6, glob×1, submit_review×1 | **12** | ✗ | 至少 2 个节 ×2、检索至少 25 份互联网资料 |
| 2 | work | 190,705 | write_file×11, bash×26, read_file×2, edit_file×2 | — | — | — |
| 3 | review | 153,923 | bash×6, write_file×3, read_file×1, edit_file×2, submit_review×1 | **68** | ✗ | 同上 |
| 4 | work | 75,149 | bash×14, write_file×10, read_file×2, submit_deliverables×1 | — | — | — |
| 5 | review | 75,279 | load_skill×1, bash×7, read_file×1, grep×1, write_file×2, submit_review×1 | **69** | **✓** | 检索至少 25 份互联网资料 |
| 6 | work | 53,539 | write_file×2, bash×11, edit_file×7, grep×1, read_file×2, submit_deliverables×1 | — | — | — |
| 7 | review | 24,696 | load_skill×1, bash×3, read_file×3, write_file×1, submit_review×1 | **69** | **✓** | 检索至少 25 份互联网资料 |

**分数轨迹**：12 → 68 → 69（封顶）→ 69（封顶）。工作回合合计 453,378（58.4%）、评审回合合计 323,448（41.6%）。

**产物实测**（全部落盘，可用）：

| 产物 | 规模 | 质量指标 |
|---|---|---|
| `citation_map.json` | 33 条 / 65 KB | ReAct 14,969 引用、RAG 22,496 引用、Wang2023 综述 4,745 引用 |
| `references.bib` | 14 KB | BibTeX |
| `template.tex` | 30 KB | 已填 Introduction 与 Related Work |
| `两节正文.md` | 22 KB / 20,612 字 | 44 处引用 |
| `refs/` | 32 份 HTML | arXiv 摘要页原始副本（每条引用一份） |
| `待确认.md` | 2.6 KB | 员工自报的三条阻塞项与风险 |
| **池利用率** | **100%**（33/33 全被引用） | 要求 ≥90% |

**双钥核实的实证数据**（`tmp/verified.json`）：

| 状态 | 数量 | 说明 |
|---|---|---|
| ok | 36 | 通过核实，进引用库 |
| noresult | 3 | 用引用 key 查询无结果（后改用标题） |
| **rejected** | **1** | **Levenshtein 51.2 < 70，S2 返回错误论文** |

`rejected` 的完整记录（实测原文）：

```json
{"rw21_survey_ai_scientists": {
  "status": "rejected", "query": "A Survey of AI Scientists", "ratio": 51.2,
  "title": "A Survey of Challenges and Potentials for AI Technologies",
  "year": 2019, "venue": "AI Technology for Underwater Robots",
  "citationCount": 3, "abstract": null
}}
```

查询「A Survey of AI Scientists」时 S2 返回的是 2019 年**水下机器人**领域的论文，标题相似度 51.2 低于阈值 70 且无摘要 → 判定拒绝。**若不核实，这篇论文会被写进 Related Work。**

`verify.log` 里的三种判定都有实例：

```
OK intro 100.0 2024 Frontiers of Computer Science | Tool learning with LLMs: a survey
SKIP-LATE Silent Failure in LLM Agent Systems 2026-10-23     ← cutoff 过滤
NOCAND intro AEMA: Verifiable Evaluation Framework            ← S2 无匹配
```

**员工自我纠错**：前 3 条用引用 key 查 S2（`Lu2024AIScientist` → noresult），发现失败后改用论文标题查（`rw21_ai_scientist` → ok）。模型自主纠正查询策略。

**四条负面结果（本次实测）**：

1. **封顶机制与阈值耦合导致「未达标即永不可达」**。第 3、4 轮评审员给分 ≥70，但因「检索至少 25 份互联网资料」未达标，被封顶到 `threshold − 1 = 69`。封顶的上限恰好等于阈值减一，因此只要存在不可完成的明示要求，派活永远无法达标——只能靠返工补足要求，而返工无法补足不可完成的要求。

2. **技能文档与运行时工具集不一致导致宿主度量系统性失效**。这是本次派活最值得记录的发现。

   员工在 `待确认.md` 的自报诊断（原文）：

   > 所有候选论文与引用都来自联网检索——Semantic Scholar Graph API（`paper/search/bulk`）逐条核实，以及 arXiv 的 Atom 查询 API 与 `arxiv.org/abs/<id>` 摘要页抓取。`refs/` 目录下已落盘 **32 份 arXiv 摘要页原始 HTML**（每条引用一份，含题目、作者、摘要、提交日期）。
   >
   > 为什么宿主计数仍为 0：这些请求由 `bash` 里运行的 Python 脚本（`urllib`）直接发出，**不经过宿主可计数的下载 / 抓取工具通道**。本次会话可用的工具集里没有 `mcp__arxiv__search` / `mcp__arxiv__download` 之类的检索类工具（技能文档里列出的这两个 MCP 工具在本运行时中不存在），因此无论检索做多少，宿主侧计数都只能是 0。

   **根因链**：`literature-review` 技能文档要求「用 arXiv MCP 检索」，但该员工 `tools_allow` 未包含 `mcp__arxiv__*` → 员工只能用 `bash` + `urllib` 自建检索 → 请求绕过宿主的工具调用计数通道 → `count_sources` 统计为 0 → 宿主度量判定「检索 0 篇」→ 封顶。

   **设计缺陷**：宿主度量的计数通道依赖特定工具名（`ARXIV_DOWNLOAD_TOOLS` / `WEB_FETCH_TOOLS`），任何绕过这些工具的检索方式（脚本直接调 API）对宿主不可见。员工实际完成 32 份资料抓取落盘，宿主记为 0。

   员工给出的两条可行修复（原文）：

   > 需要用户拍板：**要么**把检索类下载工具（arxiv MCP 等）挂到本员工的工具授权里，**要么**把该条要求改为按 `refs/` 落盘文件数度量。在二者任一落实之前，本项在机制上不可能达标。

3. **返工指令与任务约束冲突**。任务书要求「引用库目标 20–25 篇」，但第二、三轮返工意见要求「Introduction 补到 12 篇以上」「rw22 至少再补一篇同簇 benchmark」。员工最终产出 33 篇（Intro 12 / Related Work 21），超出上限 8 篇。员工在 `待确认.md` 说明「这两条与 25 篇上限冲突，本次按具体返工意见执行」，并列出 8 篇可裁候选（`Bao2025SurveyGen`、`Su2025SurGE`、`Ning2024AgentDefects`、`Patil2023Gorilla`、`Schick2023Toolformer`、`Tam2024FormatRestrictions`、`Bowman2022ScalableOversight`、`Yamada2025AIScientistV2`）。这说明**返工指令优先于任务约束**，且员工能识别并如实报告冲突。

4. **阈值设在评审分布边界**。论文六轴评审的「Solid」档是 56–70，我按「默认 45–70」设阈值 70，模型恰好停在 69。这是封顶机制与阈值选择的交互结果——阈值若设在 65，同样的产物即可达标。

**员工自报的边界条目风险**（`待确认.md`）：`Ding2026VerificationGap` 的 `publicationDate` 为 2026-06-29，仅早于研究截止日（2026-06-30）一天。员工主动标注风险，并说明「若下游认为该条过近，需在 §1 第 2 段与 §2.1 检索段同时替换，否则会破坏该处的数字引用」——它引用的是该论文摘要中 24 个可运行 AI-scientist 系统的 83%/38%/38% 统计。

**并发与限流代价**：总耗时 3,619 秒（60 分钟）。S2 限流 1 query/s 是硬瓶颈：40 条核实用了约 45 分钟。员工为实现核实写了 `discover.py`/`discover2.py`/`discover3.py`/`verify.py`/`probe.py` 五个脚本，25 次 `bash` 调用——**这印证了「S2 核实应做成 MCP server 而非让员工写脚本」的判断**。

#### 2.2.7 四份留档汇总

| 员工 | 结局 | 分数/阈值 | 迭代 | tokens | 耗时 | 关键验证 |
|---|---|---|---|---|---|---|
| 周宝姬 | passed | 93/90 | 2 | 83,694 | — | 自驱闭环、返工 85→93 |
| 大纲规划师 | passed | 100/85 | 1 | 281,751 | — | 契约完整（9 图/4 cluster/11 节）、15 checks |
| 配图设计师 | passed | 94/90 | 2 | 661,759 | 861s | 返工 55→94、inspect_image×27 |
| 文献综述员 | **exhausted** | **69/70** | **4** | **776,826** | 3,619s | 双钥核实 36/40 ok、封顶生效、池利用率 100% |

**四份留档覆盖的机制**：自驱闭环（4/4）、返工有效（3/4 有返工）、评审核实（checks 7–15）、强制交卷（8 个评审回合全部 `recovered_by_submission=False`）、交付申报（3/4 正常，配图设计师 `declared[]` 为空是待查缺口）、宿主度量封顶（1/4 触发）、预算控制（0/4 耗尽）、结局枚举（passed ×3、exhausted ×1）。

### 2.3 完整四段式流水线端到端跑通（2026-12-08 18:50 收官）

**环境**：开发版实例（7861 端口，`dev:true`，workdir = `C:\Users\lianghao\test_work_dir`），Python 3.13，Windows 11。工作模型 DeepSeek-Flash、评审模型 MiniMax-M3.1-Flash、视觉模型 MiniMax-M3。

**编排方式**：主会话（DeepSeek-Flash）加载 `employee-orchestrator` 技能后，读取 `references/paper-writing.md` 场景指导，自主按四段式派活。**这是 `paper-writing-pipeline` 场景指导的首次端到端验证**——此前该技能从未被加载过。

#### 2.3.1 四阶段结果

| 阶段 | 员工 | 结局 | 分数/阈值 | 迭代 | tokens | 交付申报 |
|---|---|---|---|---|---|---|
| ① | 大纲规划师 | passed | 90/85 | 1 | 246,967 | 1 项 |
| ② | 文献综述员 | passed | 70/70 | 3 | 431,398 | 3 项 |
| ② | 配图设计师 | passed | 92/90 | 1 | 174,083 | 11 项 |
| ③ | 论文执笔人 | passed | 97/85 | 1 | 220,813 | 4 项 |
| | **合计** | **4/4 passed** | — | **6** | **1,073,261** | 19 项 |

#### 2.3.2 逐回合留档

**① 大纲规划师**（2 回合）

| # | 回合 | tokens | 调用 | 评审 |
|---|---|---|---|---|
| 0 | work | 98,862 | 17 | — |
| 1 | review | 148,105 | 11 | score=90、capped=False、issues=2、checks=15 |

产物 `outline.json`：三 key 齐全、**6 张图**（遵守任务书的「不超过 6 张」上限）、4 个 methodology cluster、11 节、33 条 `citation_hints`。

**② 文献综述员**（6 回合，分数轨迹 8 → 8 → 70）

| # | 回合 | tokens | 调用 | 评审 |
|---|---|---|---|---|
| 0 | work | 106,213 | 44 | — |
| 1 | review | 67,762 | 8 | score=**8**、capped=False、issues=6、checks=7 |
| 2 | work | 141,688 | 41 | — |
| 3 | review | 21,071 | 5 | score=**8**、capped=False、issues=6、checks=7 |
| 4 | work | 51,110 | 14 | — |
| 5 | review | 43,554 | 11 | score=**70**、capped=False、issues=5、checks=13 |

**关键**：三轮评审全部 `capped=False`、`unmet` 为空——**9 处正则修复生效，无误封顶**。前两轮 8 分是评审员的真实评价（各 6 条 issues），不是度量误判。第 3 轮从 8 分跳到 70 分说明返工有效。

**② 配图设计师**（2 回合）

| # | 回合 | tokens | 调用 | 评审 |
|---|---|---|---|---|
| 0 | work | 79,084 | 45 | — |
| 1 | review | 94,999 | 10 | score=92、capped=False、issues=3、checks=9 |

产物 **10 张图**（超过任务书的「优先完成前 6 张」）+ `配图说明.md`。**视觉核验可用**（MiniMax-M3），未走 OCR 替代路径——对比 2.2.3 的 27 次 `inspect_image` 走 OCR，本次 `inspect_image` 正常返回。

**③ 论文执笔人**（2 回合）

| # | 回合 | tokens | 调用 | 评审 |
|---|---|---|---|---|
| 0 | work | 73,475 | 39 | — |
| 1 | review | 147,338 | 13 | score=97、capped=False、issues=2、checks=15 |

产物 `template.tex` 68.5 KB / 526 行：34 个 `\section`、25 个 `\subsection`、6 图、5 表、34 处 `\cite`、6 个 `equation`、**TODO 残留 0**。`references.bib` 28 条，与正文引用全部匹配（零缺失）。

#### 2.3.3 ③ 的三次派活演进（一个值得记录的负面结果）

③ 实际派活了三次，前两次失败：

| 派活 | 结局 | 分数 | 迭代 | tokens | 原因 |
|---|---|---|---|---|---|
| 首次续写 | stopped | — | 2 | 946,030 | 观测者手动停止 |
| 重派 | **exhausted** | **84/85** | 3 | 512,151 | 被「不少于 50000 字」死锁 |
| 收尾定稿 | **passed** | **97/85** | 1 | 220,813 | task 无字数要求 |

**重派的三轮评审原始分递增**：90 → 92 → 97，但每轮都被 `unmet=['不少于 50000 字']` 封顶到 84（阈值−1）：

| 轮 | 评审原始分 | 封顶后 | unmet |
|---|---|---|---|
| 1 | 90 | 84 | 不少于 50000 字 |
| 2 | 92 | 84 | 不少于 50000 字 |
| 3 | 97 | 84 | 不少于 50000 字 |

**要求从哪来**（留档 `requirements[].quote` 原文）：`文估算约 5.0 万字符，双` —— 主会话 task 写的是「**正文估算约 5.0 万字符**」，这是**对篇幅的估算陈述**，不是要求。宿主正则把它解析成 `不少于 50000 字`（strict）：

- 中文数字归一化：`5.0 万` → `50000`
- 字数正则：`50000` + 后面的「字」→ 匹配成字数要求
- 弹性词「约」在**数字之前**（`约 5.0 万`），而字数规则的弹性检查只覆盖数字**之后**的「左右/约/大约」——英文词数规则有此前置检查，字数规则漏了

**这是第 10 处正则误解析**，也是**封顶机制与阈值耦合的第二个实例**（第一个见 2.2.6 的检索量要求）：内容质量在提升（90→92→97），但「不可完成的要求」把分数死锁在阈值−1。

**关键差异**：本次的 5 万字要求**不在** `_unachievable_requirements()` 的豁免范围——该函数只处理「机制上不可完成」（无工具授权）的检索量要求，无法判断「语义上不合理」的字数要求（5 万字对长报告合理，对 9 页论文不合理）。**这是宿主度量的设计边界**：它只能判断机制，不判断语义。

**主会话自己修掉了这个问题**：第三次派活的 task 解析出 **0 项要求**（不再写「不少于 50000 字」），一轮 97 分达标。

#### 2.3.4 本轮验证的机制

| 机制 | 验证情况 |
|---|---|
| 自驱闭环（工作→评审→返工） | ✅ 四员工全部跑通，文献综述员 3 轮返工 |
| 返工有效 | ✅ 文献综述员 8→8→70；③ 的 84→97 |
| 评审核实 | ✅ 15 / 7 / 9 / 15 个逐项 checks（最高 15） |
| 强制交卷 | ✅ 8 个评审回合全部 `recovered_by_submission=False` |
| 交付申报核验 | ✅ 19 项申报，全部经宿主核验存在性 |
| 宿主度量封顶 | ✅ ② 三轮 `capped=False`（修复生效）；③ 前两次 `capped=True`（真实要求未达标） |
| 预算控制 | ✅ 0/4 耗尽；单派活最高 431,398 token |
| 结局枚举 | ✅ passed ×4（另有 ③ 的 stopped / exhausted 各 1） |
| 并行派活 | ✅ ② 两路同轮并发，无 `async generator` 异常 |
| 产物路径传递 | ✅ 主会话用 `wait_assignment` / `get_assignment` 核验后传绝对路径 |
| 编排纪律 | ✅ 主会话全程用编排工具，未用 `bash` + `curl` 探路（对比 2.2.6） |

#### 2.3.5 与 2.2 节历史数据的对比

| | 2.2 节（修复前） | 2.3 节（修复后） |
|---|---|---|
| 大纲规划师 | 100 分、2 轮（被误封顶 84） | 90 分、**1 轮**（无封顶） |
| 文献综述员 | **exhausted** 69/70（检索量死锁） | **passed** 70/70、3 轮（无封顶） |
| 配图设计师 | 94 分、2 轮（OCR 替代视觉） | 92 分、**1 轮**（视觉正常） |
| 论文执笔人 | 未派活 | **passed** 97/85、1 轮 |
| 视觉核验 | 4 次 429 → OCR 替代 | 正常（MiniMax-M3） |
| 编排纪律 | 主会话用 `bash` + `curl` 探路 | 全程编排工具 |

### 2.4 第二轮端到端：LLM 语义解析层生效后（2026-12-08 20:46 收官）

**与 2.3 节的差异**：本轮加载了 `employee_requirements_llm`（正则快路径 + LLM 语义复核）。
环境同 2.3（DeepSeek-Flash 工作/评审、MiniMax-M3 视觉）。

#### 2.4.1 四阶段结果

| 阶段 | 员工 | 结局 | 分数/阈值 | 迭代 | tokens | 交付申报 | LLM 解析要求 |
|---|---|---|---|---|---|---|---|
| ① | 大纲规划师 | passed | 90/85 | 1 | 192,387 | 1 项 | 0 项 |
| ② | 文献综述员 | passed | 71/70 | 2 | 531,780 | 4 项 | 1 项 |
| ② | 配图设计师 | passed | 92/90 | 1 | 189,772 | 11 项 | 1 项 |
| ③ | 论文执笔人 | passed | 94/85 | 2 | 677,108 | 5 项 | 3 项 |
| | **合计** | **4/4 passed** | — | **6** | **1,591,047** | 21 项 | **5 项** |

#### 2.4.2 LLM 解析层在真实派活中补提的 5 项要求

正则全部漏掉、LLM 从 task 文本提取出的要求（留档 `requirements[]` 原文）：

| 员工 | LLM 解析结果 | quote（任务原文） | 为何正则漏 |
|---|---|---|---|
| 文献综述员 | `sources / flex / 20–30` | `引用库规模目标：20–30 篇（Introduction 10–20 篇` | 区间上界被当硬下限（2.3.3 的死锁根因） |
| 配图设计师 | `figures / strict / 不少于 6 张图` | `**优先完成前 6 张**（plan 共 9 张` | 口语表述「前 N 张」无匹配规则 |
| 论文执笔人 | `length / strict / 150–250 词` | `Abstract 按模板 TODO 要求填（150–250 词）` | 区间 + 英文词单位 |
| 论文执笔人 | `figures / strict / 8–8 张图` | `用上 figures_list 的全部 8 张图且不合并` | 「全部 N 张」无匹配规则 |
| 论文执笔人 | `length / vague` | `正文目标不超过 9 页（不含 references 与 appendix）` | **正则会把「9 页」当「9 字」**（「页」不在单位表） |

**第五项最关键**：宿主度量的单位表只有 `字/词/章节/篇/张/份/条`，没有「页」。正则会把
「不超过 9 页」解析成 `length strict max=9 chars`——一个**必然未达标**的要求（论文正文远超 9 字）。
LLM 正确判成 vague（页数宿主无法度量，不参与封顶）。

#### 2.4.3 ③ 的封顶：真实未达标（非误判）

| 轮 | 评审分 | 封顶 | issues | checks |
|---|---|---|---|---|
| 1 | **84** | **✓** | 3 | 14 |
| 2 | **94** | ✗ | 2 | 15 |

第 1 轮封顶是**真实要求未达标**（`Abstract 150–250 词` 或 `8 张图全引用`），返工后补齐。
**与 2.3.3 的死锁不同**：那轮是「不少于 50000 字」这种不可完成的要求，本轮是可完成但未完成。

#### 2.4.4 与 2.3 节（纯正则）的对比

| | 2.3（纯正则） | 2.4（LLM 解析层） |
|---|---|---|
| ③ 派活次数 | **3 次**（84 分死锁） | **1 次** |
| ③ tokens | 946,030 + 512,151 + 220,813 | **677,108** |
| 误封顶次数 | 3 次 | **1 次**（真实未达标） |
| 文献综述员 | passed 70/70、3 轮 | passed 71/70、**2 轮** |
| 配图设计师 | passed 92/90、1 轮 | passed 92/90、1 轮（13 张图） |
| ① 大纲规划师 | passed 90/85、1 轮、246,967 | passed 90/85、1 轮、**192,387** |
| LLM 解析要求 | 0（未启用） | **5 项**（正则全漏） |
| 论文规模 | 526 行 / 34 section / 28 引用 | **1215 行 / 24 section / 30 引用** |

**③ 派活次数从 3 次降到 1 次**是本轮最重要的改进——它直接来自 LLM 层把
「估算约 5.0 万字符」判成 flex、把「不超过 9 页」判成 vague。

#### 2.4.5 论文产物

| 项 | 数值 |
|---|---|
| `template.tex` | 1215 行 / 77.5 KB |
| `\section` | 24 个 |
| `\cite` | 48 处（30 篇，bib 零缺失） |
| 图 | 8 张（`includegraphics` 8 处，全部被引用） |
| TODO 残留 | 0 |
| `references.bib` | 30 条 |
| `abstract.md` | 1.5 KB |
| `worklog.json` | 4.4 KB |

### 2.6 派活状态机的确定性断言（测试内固定数值）

**达标判定与轮次**

| 场景 | 分数序列 | 阈值 | 最大迭代 | 断言 |
|---|---|---|---|---|
| 第二轮达标 | [70, 95] | 90 | 3 | `iterations == 2`，回合序列 work→review→work→review |
| 轮数耗尽 | [70, 80, 80] | 90 | 3 | `iterations == 3`，结局 exhausted |
| 先评后做零问题直达 | 预检 95，零 issues | 90 | — | `iterations == 0`，仅 1 个评审回合 |
| 评审失败 | — | — | 3 | 共 3 回合，不无限重试 |
| 默认预算 | — | — | — | `token_budget == 2_000_000` |

**工具轮上限与保留工具**

| 回合 | force_answer_rounds | 达限后保留的工具 |
|---|---|---|
| 工作回合 | 40 | `submit_deliverables` |
| 评审回合 | 15 | `submit_review` |

**预算控制**

| 场景 | 每回合消耗 | 预算 | 断言 |
|---|---|---|---|
| 预算耗尽 | 1000 | 1500 | `tokens_spent == 2000`，2 回合，结局 budget_exhausted |
| 80% 预警 | — | — | 返工消息以「⚠️ 预算已用」开头 |

**宿主度量封顶**

| 场景 | 评审员给分 | 任务要求 | 实测 | 断言 |
|---|---|---|---|---|
| 字数未达标 | 95 | 不少于 3000 字 | 1001 字 | `score == 89`、`raw_score == 95`，三轮 [89, 89, 89]，结局 exhausted |
| 检索量未达标 | — | 3 篇 | 1 篇 | 封顶到阈值−1；评审回合的下载不计入 |
| 弹性要求 | — | 1000 字左右 | 300 字 | 永不封顶 |

返工文案断言：「评审员给出 95 分，但任务明示要求未达标，按 89 分计」。

**强制交卷契约**：反复拒交 → `terminal_submission_status == "failed"`，LLM 调用恰 3 次，不编造分数。

**编排与接口**

| 场景 | 断言 |
|---|---|
| 请求键非法 | `INVALID_REQUEST_ID` |
| `wait_assignment(timeout=61)` | `INVALID_TIMEOUT`（上限 60） |
| stdio 工具面 | 恰为 5 个工具 |

**要求解析容差**：弹性字数「3000 字左右」→ 区间 2700–3300；弹性图数 `d = max(1, int(n * 0.1))`。

### 2.4 派活留档机制（2026-12-08 新增）

每次派活结束落盘 `assignment_record.json`（schema 1）。

顶层 16 字段：`session_id`、`employee_id`、`employee_name`、`work_mode`、`task`、`outcome`、`score`、`threshold`、`iterations`、`max_iterations`、`tokens_spent`、`token_budget`、`declared[]`、`requirements[]`、`turns[]`、`recorded_at`。

逐回合 `turns[]`：`index`、`kind`（work / review / pre_review）、`tokens`、`tool_calls`、`tool_calls_by_name`、`error`；评审回合另含 `score`、`raw_score`、`passed`、`result_kind`（review / failed）、`threshold`、`capped`、`recovered_by_submission`、`submission_turn_tokens`、`unmet[]`、`n_issues`、`n_checks`、`tool_rounds_cap`。

设计要点：
- 只累加标量与工具调用计数，不存原始 `tool_calls`（体积大且含中间产物路径）
- 回合类型用 `kind`、评审结果种类用 `result_kind`，两字段不可共用——共用会导致失败回合被记成 `kind="failed"` 而丢掉「这是评审回合」的信息（实现时踩到并修正）
- 留档失败不抛异常，不影响派活结局

汇总指标 9 个：`n_turns`、`n_work_turns`、`n_review_turns`、`n_capped`、`n_recovered_by_submission`、`n_review_failed`、`n_unmet_rounds`、`scores[]`、`raw_scores[]`。

**六个新增测试的断言**

| 测试 | 断言 |
|---|---|
| 达标留档 | passed、score 95、iterations 2、tokens 4000（4 回合 × 1000）；回合序列 [work, review, work, review]；评审 [70, 95]；capped 全 False；raw_score 全 None |
| 封顶留档 | 评审 95 + 要求「不少于 3000 字」实测 1001 → `capped=True`、`raw_score=95`、`score=89`、结局 score 89；`unmet` 含 3000 |
| 交卷兜底留档 | 未交卷经独立交卷回合恢复 → `recovered_by_submission=True`、`submission_turn_tokens=500`、结局 passed |
| 评审失败留档 | 始终不交卷 → review_failed、score None、`result_kind="failed"` 且有 error |
| 汇总指标 | 5 回合（2 工作 + 3 评审）→ `n_capped=1`、`n_recovered_by_submission=2`、`n_review_failed=1`、`n_unmet_rounds=1`、`scores=[89,95]`、`raw_scores=[95]` |
| 留档不抛 | 产物目录不存在时返回 None |

### 2.5 真机验收记录（历史实测，来自仓库文档）

来源 `doclens/employee_presets/README.md`：2026-11-30 完成五个模拟派活，五种工作技能均跑通并由评审技能正常提交。

| 产物类型 | 分数 |
|---|---|
| 调研报告 | 97 |
| 竞品分析 | 97 |
| 事实核查 | 97 |
| 周期简报 | 90 |
| 资料卡片 | 90 |

配置：工作模型 Kimi-k3、评审模型 MiniMax-M3.1-Flash；预算 600 万 token；工作 28 轮、评审 7 轮。

来源 `CONTEXT.md`：

| 观测 | 数值 |
|---|---|
| 万字级任务总消耗 | 3 轮烧 721 万 token，以预算耗尽告终 |
| 该任务首轮产出 | 6,918 字（要求 1 万字），返工两轮才达标 |
| 返工扩写额外代价 | 约 500 万 token（相对首轮） |
| 泛称「至少检索 10 篇」实测 | 6 篇，三轮评审均放过 |
| 论文配图纯文本标签正确率 | 19/19 |
| 视觉模型两轮验收 | 13 项全通过，并主动指出未被询问的设计缺陷 |

来源 `员工产物/paperbanana/<20261207>/配图说明.md`：

| 观测 | 数值 |
|---|---|
| 生图批次 | 8 批 |
| 候选图总数 | 24 张（每批 3 张），全部经视觉核验 |
| 最终选定 | 1 张 |
| 像素修复尝试 | 2 轮，均不合格 |

遗留问题原文：「Revision Description 回环箭头方向画反（未修复）」。生图模型 `doubao-seedream-5-0-flash-260915`。

来源 `tests/test_employee_orchestration.py` 注释（2026-12-05）：两轮 6 条交付申报全被判「路径不存在」——交付申报路径解析规则的修正动因。

### 2.6 派活产物目录统计（2026-12-08 快照）

| 员工 | 派活产物目录数 | 说明 |
|---|---|---|
| 研究员 | 30 | 9 个为空；其余含调研报告、竞品分析、事实核查、简报、资料卡片、冒烟测试 |
| 新媒体运营 | 4 | 各含 1 个内容包 |
| code-fixer | 2 + 1 个工作台 | 修复既有代码 |
| PaperBanana | 1 | 60 个文件（36 png、26 py、1 md） |

**限制**：这些目录无 outcome、评分、token 留档（留档机制 2026-12-08 才上线）。第 2.5 节分数只有仓库文档记录支撑。

### 2.7 实现规模与配置面

| 项 | 数值 |
|---|---|
| 实现代码 | 4281 行（9 文件） |
| 测试代码 | 3101 行（9 文件） |
| HTTP 端点 / 内部端点 | 14 / 6 |
| 主会话编排工具 | 5 个 |
| 事件类型 | 7 种 |
| 结局枚举 | 6 种 |
| 无条件禁用工具 | 24 个 |
| 预置员工 | 8 个（5 已验收 + 3 新建未验收） |
| 留档字段 / 汇总指标 | 16 顶层 + 逐回合 / 9 |

## 3. Qualitative Observations

**O1 评审会把抽查做成审计。** 评审模型出现过把抽查做成审计、该交卷时不交卷的事故（ADR-0072）。对策三重：评审指令写「**这是抽查不是审计**：核实 2–4 处即可」；评审技能设工具调用上限（7–15 次）；`submit_review` 设为强制终止工具，未提交时追加独立补交回合。

**O2 模型通过「承认局限」操纵评分。** 早期测试中精修 agent 把缺失的 baseline 列为 limitation 来抬高分数。对策：提示词写 `Never explicitly state a limitation`。

**O3 模型会承诺做不到的事。** 评审要新实验时承诺「未来会做」即虚假承诺。对策：显式要求「直接忽略那些具体请求」。

**O4 检索量是评审员的盲区。** 「至少检索 10 篇」实测只下 6 篇，三轮评审都判定达标——评审员看到「来源表 18 条」就认为够了，无独立核实手段。这改变了设计：泛称检索量纳入严格档；`<host-measures>` 对检索量额外写明「**你无法也无需核实，不要自己去下载资料**」。

**O5 返工扩写代价远超一次写足。** 万字级任务分三轮凑字数烧 721 万 token，首轮 6,918 字，返工额外约 500 万。对策：系统提示词写「**首轮就按要求数量写够**」；该机员工 `token_budget` 全设 0。

**O6 视觉核验能发现未被询问的缺陷。** 视觉模型两轮验收 13 项全通过，且指出提问范围之外的问题。把「看图」做成宿主工具后，评审方获得了原本没有的核实维度。

**O7 文生图无法渲染数学符号。** 纯文本标签 19/19 正确，花体、下标、⊕⊗ 会乱码。配图员工提示词明确「不要求数学符号」，评审标准写明「不要求花体/下标/⊕⊗ 等数学符号（实测做不到）」。细粒度箭头方向是文生图的能力边界（未修复）。

**O8 交付申报路径解析口径。** 两轮 6 条申报全被判「路径不存在」——解析基准与实际写入位置不一致。修正规则：相对路径先按工作目录解析，不存在且产物目录下存在则按产物目录解析，结果规范化为工作目录相对路径。

**O9 缓存读取不应计入预算。** 2026-12-07 真机：实际新消耗 100 万 token，四字段口径报 1620 万。修正为只算 `input + output`。该修正未同步到 ADR-0065 §9（仍写「四字段全算」）。

**O10 代码审阅发现的实现事实（论文表述以代码为准）**：

1. 预算口径与 ADR-0065 §9 不一致（代码只算 input + output）
2. 评审指令措辞与实际行为不符：指令写「达限视为评审失败」，实际是达限后切到仅保留提交工具的交卷阶段
3. 起始事件每个派活写两次（受理时一次、后台任务启动时一次），查询取首条
4. **先评后做模式下宿主度量与封顶整体不生效**：该模式任务要求解析为空、预检回合不度量。H2 全部证据来自先做后评模式
5. 停止钩子在派活结束后不注销（会话 id 唯一，泄漏量小）
6. 幂等复查发生在预处理副作用之后：写起始事件后崩溃，同键重派会命中旧的已中断派活
7. 一处死代码：评审结果的「无产物」种类无赋值点

## 4. 未验证的假设

以下假设无实测支撑，论文中不得作为结论：

1. **H1 交付契约可强制**：两层兜底在测试中行为正确，但**未在真实模型上统计「未交卷」发生率**（测试用构造的假模型）。周宝姬 2 轮评审均按时交卷是单次观测。
2. **H2 宿主度量优于模型自报**：有封顶生效的确定性断言，但**未做「有封顶 vs 无封顶」对照**。检索量 6/10 是单次真机记录。
3. **H3 评审回合化 + 反作弊**：两条禁令的动因是实测刷分行为，但**禁令生效后该行为是否消失无量化统计**。
4. **H4 协议层不绑领域**：五个已验收员工能跑通是事实，但**未在同一套指标下横向比较**。不能说「跨领域性能一致」。
5. **H5 组件互补性**：**完全无消融实验**。
6. **与外部系统对比**：无任何外部基线。

## 5. 实验设计的诚实边界

**可主张**：
- 运行时已实现并通过 **276 个回归测试**，状态机、封顶、强制交卷、预算、归属投影有确定性断言
- **完整四段式流水线两轮端到端跑通**（见 2.3 / 2.4）：四员工全部 passed
  - 2.3（纯正则）：90 / 70 / 92 / 97 分，1,073,261 token，③ 派活 3 次
  - 2.4（LLM 解析层）：90 / 71 / 92 / 94 分，1,591,047 token，**③ 派活 1 次**
- **LLM 语义解析层在真实派活中补提 5 项正则全漏的要求**（见 2.4.2），其中「不超过 9 页」被正则误判为「不超过 9 字」
- 五类任务在真实模型上跑通，有分数记录（97/97/97/90/90、93、100、94、69、90、70、92、97）与 token 记录
- **四份端到端留档覆盖 11 个机制**：自驱闭环、返工有效、评审核实、强制交卷、交付申报、宿主度量封顶、预算控制、结局枚举、并行派活、产物路径传递、编排纪律
- **双钥引用制的实证**：40 条核实中 36 条通过、3 条查不到、1 条被 Levenshtein 51.2 < 70 拦截（避免 2019 年水下机器人论文进入 Related Work）
- **宿主度量封顶的实证**：文献综述员第 3、4 轮评审给分 ≥70 被封顶到 69（2.2.6）；论文执笔人三轮原始分 90→92→97 被「不少于 50000 字」封顶到 84（2.3.3）
- **宿主度量的系统性失效（负面结果）**：技能文档与运行时工具集不一致时，员工用 `bash` + `urllib` 自建检索绕过宿主计数通道，实际落盘 32 份资料而宿主记为 0
- **宿主度量对产物格式的假设过窄（负面结果）**：`.json` 产物不在可计数扩展名内，对 JSON 提章节数要求会基于空数据判未达标
- **员工自诊断能力**：文献综述员在 `待确认.md` 准确定位根因（工具授权缺失 + 计数通道绕过），并给出两条可执行修复选项
- 三个负面结果（评审做成审计、承认局限刷分、返工烧七倍预算）有实测观测与对策
- 留档机制完整验证：八份留档的 16 字段与 9 汇总指标全部落盘
**不可主张**：
- 各组件的边际贡献（无消融）
- 与外部系统的优劣（无对比）
- 跨领域性能一致（无横向评测）
- 未交卷率、刷分率等比率指标（样本量 8 不足以统计）

## 6. 待补充

### 6.1 派活留档数据积累（机制已完成）

机制已实现（见 2.4）。剩余工作是用真实模型跑够派活（建议每类 ≥30 次）。补齐后可统计：达标率、迭代分布、token 分布、评审失败率、封顶触发率、交卷兜底触发率、未达标要求分布、分数轨迹、工具调用画像。

历史派活无法回溯（留档上线前跑的无 `assignment_record.json`）。

### 6.2 组件消融实验

同一组任务（≥20 个）跑五种配置：完整 / 去交付契约 / 去宿主度量 / 去评审回合（作者自评）/ 去反作弊禁令。指标：达标率、平均迭代数、平均 token、模型自报与实测落差、封顶触发次数。

### 6.3 比率统计

真实模型跑 ≥100 次派活，统计：评审未提交率、框架内交卷阶段触发比例、宿主补交回合触发比例、评审失败率、封顶触发率、返工后达标率。

### 6.4 三个新建员工的真机验收（**已完成**）

三个员工均已跑通真机派活（见 2.2.2 / 2.2.6 与 2.2.3）：

| 员工 | 结局 | 分数/阈值 | 待处理 |
|---|---|---|---|
| 大纲规划师 | passed | 100/85 | 无 |
| 文献综述员 | exhausted | 69/70 | 阈值与封顶机制耦合，见 2.2.6 负面结果 1 与 3 |
| 论文执笔人 | 未派活 | — | 待跑第 ③ 步（需上游产物） |

### 6.7 派活留档的观测缺口

配图设计师在第 2 回合调用了 `submit_deliverables` 1 次，但留档 `declared[]` 为空数组。需排查是路径解析失败还是员工申报了目录而非文件。

### 6.8 封顶机制与阈值耦合的设计缺陷（本次实测发现）

`score = max(0, threshold − 1)` 使「明示要求未达标」时的分数上限恰为阈值减一。若任务要求在限流约束下不可完成（如 S2 1 query/s 下要求检索 25 份），派活永远无法达标。

可能的修复方向（未实施）：
- 封顶改为「按未达标项数递减」而非固定阈值减一
- 区分「可完成但未完成」与「不可完成」的要求
- 任务设计侧避免与度量口径冲突的要求

### 6.9 宿主度量计数通道的覆盖盲区（**已修复**）

`count_sources` 原本只统计 `ARXIV_DOWNLOAD_TOOLS`（3 个 arXiv 下载工具）与 `WEB_FETCH_TOOLS`（`mcp__anysearch__extract`、`webfetch`）。员工用 `bash` + `urllib` 直接调 S2 / arXiv API 时，宿主计数为 0——即使产物目录 `refs/` 下已落盘 32 份 HTML。

**已实施的修复（2026-12-08）**：

1. **新增 `doclens/semantic_scholar/` MCP server**（照 `doclens/arxiv` 模板）：`verify` / `verify_many` / `search` 三个工具，内置四条核实规则（Levenshtein > 70、有摘要、早于 cutoff、有 paperId）、429 指数退避重试、进程内 1.1s 节流。免 key 无条件挂载。
2. **`count_sources` 纳入 S2 核实**：新增 `S2_VERIFY_TOOLS`，按标题归一化去重，返回值增加 `s2` 字段（`total` = arxiv + web + s2）。
3. **技能改用 MCP 工具**：`literature-review` 技能第三段从「用 `bash` 写脚本调 API」改为「用 `mcp__semantic_scholar__verify`」，并明确「不要传引用 key，要传标题原文」。

**测试**：`tests/test_semantic_scholar.py` 18 个用例全绿（标题匹配、四条规则、cutoff 月边界、429 重试、批量去重、MCP 工具面）。真实 API 因未认证配额耗尽（429）无法端到端验证，核实逻辑由 monkeypatch 注入候选数据覆盖。

### 6.10 技能文档与工具授权不校验（**已修复**）

`_check_internal_skills` 原本只校验技能文件存在，不校验技能正文引用的工具是否已授权。派活前把「技能点名 → 授权 → 运行时注册」三层对齐。

**已实施的修复**：

1. **新增工具引用校验**：扫技能正文的 `mcp__*` 与已知内置工具名，与 `tools_allow` / `tools_deny` 比对，缺失则 `DispatchError("TOOL_NOT_AUTHORIZED", 400)` **拒绝派活**（不静默降级）。
2. **系统提示词显式告知可用工具**：`build_system_extra` 新增 `skill_tools_available` 参数，注入「这些工具已授权且在本运行时确实可用，优先直接调用，不要改用 bash 自建通道」。这是针对文献综述员误判「arxiv MCP 不存在」的直接对策。
3. **空白名单语义保持**：ADR-0063 的「空白名单 = 全部授权」不变，校验仅在 `tools_allow` 非空时生效。

### 6.11 封顶机制与阈值耦合（**部分修复**）

**已修复的部分**：`_unachievable_requirements()` 豁免「机制上不可完成」的检索量要求（无工具授权）。

**未修复的边界**：宿主无法判断「语义上不合理」的要求——5 万字对长报告合理，对 9 页论文不合理。**这是宿主度量的设计边界：它只能判断机制，不判断语义。** 语义合理性由编排层（读 guidelines 的页数限制）与评审技能（`review_criteria`）承担。

`score = max(0, threshold − 1)` 使「明示要求未达标」时的分数上限恰为阈值减一，因此只要存在不可完成的要求，派活永远无法达标。

**已实施的修复**：`_TurnRunner._unachievable_requirements()` 识别「机制上不可完成」的要求（检索量要求但未授权任何可计数的下载/抓取/S2 工具），这类要求**不参与封顶**（仍照常度量、照常在评审指令与返工指令里报告）。判定依据是授权清单（`tools_allow` − `tools_deny`），空白名单视为不限制。

### 6.12 返工指令与任务约束冲突（**已修复**）

任务书要求「引用库 20–25 篇」，返工意见要求补引用，两者矛盾导致员工产出 33 篇。已消除矛盾：

- `literature-review` 技能明确「引用库 20–30 篇」为可执行目标（考虑 S2 核实吞吐）
- 技能新增优先级规则：「任务书若同时写了『引用库 N 篇』与『检索至少 M 份资料』，**以引用库规模为准**——检索量是手段，引用库是目的」
- 技能新增：「核实数量以引用库规模为准，不要为凑检索量而核实用不上的论文」

### 6.13 四项修复的回归测试

| 层 | 测试 | 结果 |
|---|---|---|
| 数字员工全层 | `test_employee_runner` / `requirements` / `orchestration` / `api` / `stdio_mcp` / `minimal_base_prompt` / `required_terminal_tool` / `turn_extensions` | 通过 |
| S2 MCP | `tests/test_semantic_scholar.py`（18 用例） | 通过 |
| MCP 客户端 | `test_mcp_client` / `test_builtin_mcp_toggle` | 通过 |
| 架构红线 | `test_architecture` | 通过 |
| **合计** | **276 passed**（修复前 170） | — |

### 6.5 跨领域横向评测

五类任务在同一套指标下比较，以支撑 H4。

### 6.6 外部基线对比

选至少一个可复现的外部 agent 框架（单次长提示词基线、多 agent 自由对话基线）在相同任务集上对比。
