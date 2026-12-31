# 数字员工预置母本（设置页「新增员工」的拷贝源）

**运行时唯一预置来源是全局数据目录 `<数据目录>/employee_presets/`**（发行版 `~/.doclens/employee_presets/`，
开发版 `~/.cortex/employee_presets/`；ADR-0141，修订 ADR-0135）。本仓库根目录的 `employee_presets/` 只是
版本管理的**母本**，不随 wheel 分发、不被代码直接读取；新机器或新环境需把本目录拷到上述全局数据目录下。

用户点「新增员工」时，只把预置 `employee.json`（展开 `@prompt.md` / `@review.md` 后）拷进 `digital_employees.json`；
**技能不复制**：预置自带的技能留在 `<数据目录>/employee_presets/<预置>/skills/` 内由运行时直接加载，
同一预置的多个实例（如工蜂-1…工蜂-6）天然共用同一份技能。预置本身**不是员工**，不自动入库；
改预置 `skills/` 内的技能会即时影响引用该技能的在册员工。单实例预置已入库不可再新增；
工蜂（`worker-bee`）可反复新增，名字自动 `工蜂-N`。

已随 2026-12-31 的员工库整体重建归入预置，代码中**已删除该回退逻辑**，目录不再被读取、可直接删除。

## 来源

源自废弃分支 `1123-1` 的 `planify/roles/`（Pi Bot 角色，Apache-2.0），见 `NOTICE` 与
`LICENSE-PiBot`。本目录是「哪些角色适合迁移」结论的落地：先做 researcher 与 social-media，
其余角色的归宿见下「角色归宿」表。

## 目录结构

```
employee_presets/
  NOTICE  LICENSE-PiBot  README.md
  researcher/
    employee.json                     # prompt / review_criteria 用 @prompt.md / @review.md 引用（全部预置同此）
    prompt.md                         # 身份提示词（Markdown 直接写）
    review.md                         # 评审标准（原则层：什么是好产物；操作细节在评审技能）——唯一已去重的预置
    skills/
      source-notes/SKILL.md           # → 资料卡片.md
      research-report/SKILL.md        # → 调研报告.md
      competitive-analysis/SKILL.md   # → 竞品分析.md
      fact-check/SKILL.md             # → 事实核查.md
      periodic-brief/SKILL.md         # → 简报.md
      matplotlib-charts/SKILL.md      # 数据图表（matplotlib；任务要求带图时按需加载，无独立产物）
      review-research/SKILL.md        # 评审技能（新写）
  social-media/
    employee.json
    prompt.md / review.md            # 同上；内容原样迁出，尚未按「原则层」去重
    skills/
      content-pack/SKILL.md           # → 内容包.md（主产物，按需调用下面三个）
      copy-framework/SKILL.md         # → 文案.md
      image-prompt-writing/SKILL.md   # → 配图提示词.md（含 references/style-vocabulary.md）
      platform-formats/SKILL.md       # → 平台稿.md
      review-social-media/SKILL.md    # 评审技能（新写）
  code-fixer/
    employee.json                     # work_mode=review_first（先评后做）
    prompt.md / review.md            # 同上；内容原样迁出，尚未按「原则层」去重
    skills/
      code-review/SKILL.md            # 评审技能（预检/复审共用；合并上游三技能方法论）
      code-fix/SKILL.md               # 修复技能（新写——上游 code-reviewer 不改代码）
  paperbanana/
    employee.json                     # 学术配图（方法示意图走即梦生图 / 统计图走 matplotlib）
    prompt.md / review.md            # 同上；内容原样迁出，尚未按「原则层」去重
    skills/
      method-diagram/SKILL.md         # 工作技能：写描述 → 即梦生图 → inspect_image 审图 → 出候选
      matplotlib-charts/SKILL.md      # 工作技能：统计图（与 researcher 共用同一文件）
      review-diagram/SKILL.md         # 评审技能：四维红线 + 分层聚合 + 文档一致性
  worker-bee/                         # 工蜂：通用型员工的具名实例（ADR-0134），**多实例**，见下「工蜂的实例化」
    employee.json                     # workdir_write=true / unconditional_pass=false（2026-12-15 改，原 true）/ tools_allow=[]（全量授权）
    prompt.md / review.md            # 同上；内容原样迁出，尚未按「原则层」去重
    skills/
      general-work/SKILL.md           # 工作技能：通用工作法（只写与产物类型无关的纪律）
      review-general/SKILL.md         # 评审技能：通用评审（以任务 + 验收标准 + 申报交付物为线索）
  literature-reviewer/                # 论文流水线三员工之一（另两个：outline-planner / paper-writer）
    employee.json
    prompt.md / review.md            # 同上；review.md 是**契约层**（cite key 合法 / 池利用率 / 六轴口径），与评审技能有复述，去重需整条流水线验证后再做
    skills/
      literature-review/SKILL.md      # → citation_map.json + references.bib + template.tex（Intro + Related Work）
      review-literature/SKILL.md      # 评审技能（六轴加权 + 硬上限）
  outline-planner/
    employee.json
    prompt.md / review.md            # 同上；review.md 是契约层（outline.json 三 key / citation_hints 穷尽 / 三条护栏）
    skills/
      paper-outline/SKILL.md          # → outline.json
      review-outline/SKILL.md         # 评审技能
  paper-writer/
    employee.json
    prompt.md / review.md            # 同上；review.md 是契约层（数值对照 log / cite key / 可编译 / 六轴）
    skills/
      latex-writing/SKILL.md          # → template.tex
      rebuttal-via-revision/SKILL.md  # 精修回合
      review-paper/SKILL.md           # 评审技能
```

### Agency Agents 改写的软件开发流水线预置（2026-12-28，19 个）

由 `~/github/agency-agents` 的 agent 经 `agency-to-employee` 技能改写而来，配套 `startup-mvp`
编排技能（阶段 -1 → 6）。每个预置同样 5 文件；评审技能 H1–H4 / Q1–Q5 / N1–N4，每项可工具核实。

| 预置 | 员工 | 产物 | 模式 / 授权 |
|---|---|---|---|
| `spec-writer` | 产品规格师 | 规格.md | 只读；先列假设再写规格，含糊需求重述为可测判据，多能力出能力地图 |
| `qa-tester` | 验收测试员 | 验收测试报告.md + evidence/ 截图 | bash（起真实程序、鼠标键盘脚本）+ inspect_image；**禁单测冒充端到端**，零失败零未测才给 READY |
| `spec-to-tasks` | 任务拆解员 | 任务清单.md | 只读；**输入 = 规格 + 架构方案**（2026-12-28 修订：任务拆解移到架构之后） |
| `sprint-planner` | 冲刺规划员 | 冲刺计划.md | 只读 |
| `backend-architect` | 后端架构师 | 后端架构方案.md | 只读 |
| `ux-architect` | 前端架构师 | 前端架构方案.md | 只读 |
| `brand-guardian` | 品牌规范师 | 品牌规范.md | 只读 |
| `content-planner` | 内容策划 | 内容计划.md | 联网 |
| `social-planner` | 社媒策略师 | 社媒策略.md | 联网 |
| `growth-planner` | 增长规划师 | 增长计划.md | 联网 |
| `data-analyst` | 数据分析师 | 分析报告.md + figures/ | bash（复算） |
| `infra-planner` | 运维规划师 | 运维方案.md | 只读 |
| `market-analyst` | 竞品分析师 | 竞品分析.md | 联网；**禁 arXiv**（商业调研，区别于研究员） |
| `tech-scout` | 技术侦察员 | 技术侦察报告.md | bash（clone 只读）+ 联网 `code` 垂直 |
| `frontend-developer` | 前端开发 | 源码 + 实现说明.md | **workdir_write** + bash；评审跑点名的 build / lint |
| `backend-developer` | 后端开发 | 源码 + 实现说明.md | workdir_write + bash |
| `devops-engineer` | devops工程师 | CI 配置 + 实现说明.md | workdir_write + bash；**不执行部署** |
| `rapid-prototyper` | 原型开发 | 原型 + 实现说明.md | workdir_write + bash；评审按说明真跑一次 |
| `ai-engineer` | 算法工程师 | 代码 + 实现说明.md | workdir_write + bash；**不调未授权付费 API** |
| `code-reviewer` | 代码评审员 | 代码评审.md | bash（git 只读）；只评不改，评审回源码核报告位置 |

代码类（后 5 个）是**双交付物**模式：`workdir_write=true`，交付 = 项目内源码 + 产物目录的
`实现说明.md`；评审技能跑任务书**点名**的验证命令，不自己发明。

两个已知事项：① 员工名经 `_normalize_name` casefold——`DevOps工程师` 入库变小写，纯中文名不受影响；
② `submit_deliverables` 申报路径会重复拼前缀（`员工产物/.../员工产物/...`），`delivery_verified=false`
但文件实际在——三次真机均复现，待修。

技能为**单层单语（zh）**，放在各自预置的 `skills/<名>/SKILL.md` 下，运行时直接从预置目录聚合加载，
不复制到任何内部技能库（ADR-0141）。评审技能与工作技能同层——不区分目录，靠员工的
`skills_allow` / `review_skill` 字段区分。各预置的技能目录相互独立；跨预置同名技能按预置目录名序先者胜。

## 工蜂的实例化（与其他预置不同）

其他预置是「一个员工一个目录」；工蜂是**同一配置的多个具名实例**（`工蜂-1` / `工蜂-2` / …），
同一只同一时刻只接一单，并行靠多只。实例化时：

1. `employee.json` 的 `name` 是基名「工蜂」，入库时改成 `工蜂-N`（数字，不用花名——配置相同可互换，
   花名会误导编排者去挑）。其余字段逐字复制，**不要给不同实例配不同的提示词或技能**，那它就不是工蜂了。
2. 技能不复制：两只工蜂共用预置目录 `worker-bee/skills/` 里的同一批文件。
3. `model_preset_id` 留空 = 跟随主会话模型。多只同时打同一模型可能撞限流，需要时给部分实例配不同预设。
4. 编排技能 `employee-orchestrator` 的选人规则：用户点名工蜂即直派；没有专用员工明确对应时派工蜂兜底。
   **派工蜂必须传 `acceptance_criteria`**——它没有固定的产物契约，明确的验收标准是质量标尺（工蜂预置 2026-12-15 起默认 `unconditional_pass=false`，正常按分数门槛评审返工；若用户显式开启免检通过，验收标准更是唯一约束）。

员工库按运行形态分两份独立文件（开发版 `~/.cortex/digital_employees.json`、发行版 `~/.doclens/`），
互不同步，哪一版要用工蜂就得在哪一份里建。

## 角色归宿（拆解结论）

| 归宿 | 角色 | 理由 |
|---|---|---|
| **已移植为员工** | researcher、social-media | 产物是有独立价值的 md 文档；质量可结构化评审；无人值守可完成 |
| **已移植为先评后做员工** | code-reviewer → code-fixer | **先评后做解锁了「产物即判断」类角色**（2026-12-01）：先做后评下它无交付物可评，先评后做下产物 = 对既有代码的修复（真实改动），预检的判断变成修复清单。只迁方法论（审查清单/安全审查/缺陷记录纪律），persona 重写（上游「我不改代码」与修复互斥），改名 code-fixer |
| 可迁，未做 | qa-engineer、data-analyst、copywriter | qa 产物全是文档、有「未执行」合法出口；copywriter 与 social-media 重叠待定 |
| 不适合员工模型 | fullstack-dev（要改用户代码树）、personal-assistant（对话助手形态，todo-followup 依赖 Pi Bot 工具） | 方法论可拆作对话技能或评审技能骨架 |
| 暂缓 | presentation-designer | 技能核心是 Office 工具操作流程，md-only 下无意义 |
| 不迁 | plugin-builder（Pi Bot 产品绑定）、general-assistant（空壳）、default（团队兜底） | |
| **非 Pi Bot 来源** | paperbanana | 2026-12-07 新建，**不来自 `planify/roles/` 迁移**——按论文 arXiv 2601.23265（PaperBanana）的方法自建：图种分流（方法示意图走即梦生图 / 统计图走 matplotlib）、提示词规避数学符号（即梦渲染不了花体/下标/⊕⊗，纯文本标签实测 19/19 正确）、`inspect_image` 看图通道（ADR-0073）。真机验收 8 项全过，未达标的根因是即梦画不了细粒度箭头方向 |
| **非 Pi Bot 来源** | worker-bee（工蜂） | 2026-12-12 自建，**不来自迁移**——通用型数字员工的具名实例（ADR-0134）：不预设产物类型，接其他员工专业领域之外的任务。核心授权是**全库可写 + 全量授权**；**免检通过**为可选开关（2026-12-15 起预置默认 `false`，正常按分数门槛返工）。**多实例**（`工蜂-N` 同配置可互换），与其他「一员工一目录」的预置不同，实例化见上 |

## 环境相关字段（模板不能直接导入）

`employee.json` **不是合法的 `EmployeeCreate` 请求**：`model_preset_id` 为空字符串
（`min_length=1`），这是故意的——防止未经审视直接导入。

### 长文本字段用 `@文件` 引用（2026-12-28 起）

`prompt` 与 `review_criteria` 可以写成 `"@prompt.md"` / `"@review.md"`——从预置新增员工时，
宿主读预置目录下的该文件正文**内联展开**后入库（`employees_store._expand_preset_text`）。
入库后员工库存的是展开后的字符串；但**技能与预置目录保持运行时绑定**——技能文件就在预置的 `skills/` 里被直接加载。

- 只认预置目录内的**相对文件名**：含 `/`、`\`、`..` 一律 `PRESET_INVALID`；缺文件 / 空文件同。
- **只对预置生效**：用户经 API 直接创建员工时 `@` 开头按字面值，不展开。
- 其他字段不展开（`description` / `artifact_root` 等照旧）。
- 全部 27 个预置均已改为文件引用（`@prompt.md` / `@review.md`）。**新预置一律用文件引用**——Markdown 直接写，不用在 JSON 里转义换行与引号；
也便于与外部 agent 人设文件（如 agency-agents 的 `.md`）逐段对照。

### `review_criteria` 与评审技能的分界

两者都在评审回合注入 LLM，写重复了改一处忘另一处会打架。分工：

| | 回答的问题 | 放什么 | 不放什么 |
|---|---|---|---|
| `review_criteria`（员工配置，用户可改） | **什么是好产物** | 跨产物的价值判断、用户的偏好与红线（来源纪律、绝对化用语禁令、证据强度要求） | 操作细节：文件名判型、抽查次数、扣分档位、`submit_review` |
| `review-<角色>/SKILL.md`（随包分发） | **怎么查、怎么扣分** | 流程步骤、工具预算、三档扣分、分类型必备小节表、结束方式 | 复述 criteria 的原则（只写「评审标准见指令」） |

researcher 预置是示范：`review.md` 收缩到 4 条原则，`review-research/SKILL.md` 保留全部硬性项 / 质量项 / 分类型表。

| 字段 | 模板值 | 创建时怎么处理 |
|---|---|---|
| `model_preset_id` | `""` | 空 = 跟随主会话当前激活模型（`models/employee.py` 语义）；入库不强制填。建议新增后在设置页选定，避免跟随到不能联网的模型 |
| `artifact_root` | `员工产物/researcher` | 可改；相对知识库工作目录 |
| `review_model_presets` | `[]` | 空 = 工作模型自评（ADR-0065 §6） |
| `thinking_depth` | `low` | 照上游 `thinking_level` |
| `token_budget` | `6000000` | 真机验证可覆盖联网研究 + 评审；200 万默认值在两次调研中超支 |
| `max_tool_rounds` | `28` | 真机验证配置；工作技能内另有读取范围纪律 |
| `review_tool_rounds` | `7` | 真机验证配置；评审技能也限最多 7 次工具调用 |
| `review_criteria` | 跨产物的研究纪律 | 用户可改；分类型的检查清单在评审技能里，不在此 |
| `template_path` | `null` | 无模板 |

**code-fixer（先评后做）字段差异**：
| 字段 | 模板值 | 说明 |
|---|---|---|
| `work_mode` | `review_first` | 预检 → 修复 → 复审 |
| `review_scope` | `null` | **本期忽略**——审查范围固定 = 知识库工作目录（ADR-0071 修订）；派活时从任务文本提取目录的三层解析留待以后 |
| `artifact_root` | `员工产物/code-fixer` | **工作台**（预检报告/笔记/tmp），不是交付物——交付物是对既有代码的修改 |
| `skills_allow` | `["code-fix"]` | 修复技能（工作回合用） |
| `review_skill` | `code-review` | 预检/复审共用同一技能 |
| `thinking_depth` | `medium` | 审查 + 修复需要推理 |
| `score_threshold` | `85` | 预检分数不判结局（零 issues 且 ≥85 直接达标）；复审 ≥85 才达标 |
| `token_budget` | `2000000` | 本地审查 + 修复，比联网研究省 |
| 写入权限 | 整个工作目录 | 先评后做 = 问题导向写入：审查说哪里有问题就可改哪里，复审 diff 核实改动面 |

## 真机验证记录

2026-11-30 在开发版 1125-1 完成五个模拟派活，五种工作技能均跑通并由 `review-research`
正常提交评审：调研报告 / 竞品分析 / 事实核查各 97 分，周期简报 / 资料卡片各 90 分。
最后一轮稳定组合：**工作模型 Kimi-k3，评审模型 MiniMax-M3.1-Flash**；预算 600 万 token、
工作 28 轮、评审 7 轮。模型名称仅作选型参考，模板不绑定具体预设 id。

回归发现后已修订：资料卡片显式标注事实 / 推断 / 观点；周期简报允许「目录检索事实」
用检索范围与结果代替文档引文；来源编号实行「一编号 = 一个 URL 或本地文件」；竞品分析
增加搜索与抓取上限；anysearch 补授 `get_sub_domains` / `score` 配套工具。

## 改造要点（相对上游）

- **产物一律 Markdown**：删除 `office_*` 工具引用与 Word/Excel/PPT 操作节。不授 craft 工具。
- **产物固定专名**：上游 `source-notes` / `research-report` / `competitive-analysis` 都叫
  `报告.md`（一次派单只用一技能故不撞）；员工一员工多技能会撞，改为专名。评审技能按文件名
  判定产物类型。
- **去团队语境**：删 `group_plan` 拆批、程序账本、`task_update`、派单给其他角色、交给演示
  设计师、程序验收等句。员工是独立单元，协作工具在 `FORBIDDEN_TOOLS` 内。
- **合同 → 评审标准**：上游 `contract.acceptance` 的机器检查（exists / sections / minCitations /
  sectionsSourced / tableColumns）转写进评审技能的分类型检查表；`contract` 字段本身删除
  （员工模型无消费方）。
- **权限**：`tools_allow` = 上游原单 + 知识库四件（研究资料常是 pdf/docx，`read_file` 读不了）
  + arXiv 两件（`search` 结构化检索论文、`download` 落盘后 `read_document` 读全文——
  2026-12-04 加，此前 13 篇论文只读到 abs 摘要页）；
  `tools_deny` = `bash` / `powershell` / `background_run`（研究员不跑命令是身份边界）。
- **论文下载落产物目录，不落知识库**（用户裁决）：`employee_runner.bind_write_boundary`
  对 `mcp__arxiv__download*` 做参数级约束——`output_dir` 缺省或越界一律改写为
  `<产物目录>/论文/`。论文是本次调研的工作副本，不是长期知识库资产；来源表登记
  arXiv 链接而非本地路径。
- **评审技能新写**：Pi Bot 没有 LLM 评审技能（验收是程序校验）。每员工一个 `review-<角色>`，
  三档扣分（硬性 −30 / 质量 −10 / 瑕疵 −3），内含分类型检查表（按产物文件名判型），`submit_review` 结束。
  只查能用工具核实的项；创意/文风类判断明确排除，留给用户。
- **员工各一份技能目录**：技能实体留在各自预置目录内，不做跨预置 `_shared/`；若多预置放同名技能，运行时按预置目录名排序先者胜。

## 使用（现在）

1. 把本目录（母本）拷到全局数据目录下：发行版 `~/.doclens/employee_presets/`、开发版 `~/.cortex/employee_presets/`。
2. 在设置页「数字员工 → 新增员工」选择预置创建；系统自动读取 `<数据目录>/employee_presets/<预置>/skills/` 里的技能，无需手工拷技能。
3. 若要自定义新预置，直接在数据目录的 `employee_presets/` 下新建目录（含 `employee.json`、`prompt.md`、`review.md`、`skills/`）即可，并建议同步回仓库母本。

旧版 `<数据目录>/employee_skills/` 目录已不再被代码读取（其中的自定义技能 `test-plan` / `review-test-plan` 已归入 `test-planner` 预置），可安全删除或留作备份。
