---
kind: software
brand: doclens
lang: zh-CN + en（双语）
stack: static
primary_action: View on GitHub
pages: [/, vibe-coding/, kb-qa/, files/, install/]
page_tree_source: README.md 顶层章节，取面向用户的三章 + 安装（2026-12-21 定：配置 / 更新 / 开发不建页，联系方式放首页）
---

# doclens 官网 — 产品简报

## 待定清单

- 字段 2 给谁 / 不给谁：「不给谁」待定（「给谁」已定）
- 字段 6 数字：待定（用户指示先空着；README 与演讲稿的环形备份数不一致——三份 vs 十份——补数字时须先核实）
- 字段 8 古怪的真实细节：待定
- 字段 9 一个限制：待定
- 字段 10 一个敌人：待定
- 字段 11 报价：待定（开源免费的事实见字段 4 与「安装」素材；价格页不建）
- 客户自有颜色：待定，由下游发牌
- about/ 页独有素材（是否放手机号 / 第二邮箱）：待定

## 全站事实表

| # | 字段 | 值 |
|---|---|---|
| 1 | 这是什么 | 跑在本机的个人助理：知识库、vibe coding（**数字员工暂不提**，2026-12-21 用户指示；README 原文含「科研数字员工」，页面以本表为准） |
| 2 | 给谁 / 不给谁 | 面向全球的个人开发者与研究人员（含测试、文档岗）；不给谁待定 |
| 3 | 现在用什么替代 | Claude Code 一类终端 coding agent；Workbuddy 一类公有云 AI 助手；靠嵌入 / 向量库的 RAG 工具；独立的文件管理器与终端 |
| 4 | 真正的差异 + 证据 | 零嵌入、无向量库、完全离线的结构感知检索，加一个从 0 自研的 harness agent——检索、编程、文件管理、技能、MCP 在一个网页里。证据：全仓零 Claude Code 运行时依赖；全仓无遥测回传代码；对标 Claude Code（演讲稿《自研 AI Coding Agent》）；`pip install doclens` 一条命令装完，无 Docker、无数据库服务 |
| 5 | 客户原话 | 不适用（PRODUCT.md 明示：无客户证言、案例、新闻稿，不得虚构） |
| 6 | 数字（带单位与来源） | 待定 |
| 7 | 人 | Lianghao —— 维护者，zhlhao@163.com，github.com/zhlhaohao/doclens |
| 8 | 古怪的真实细节 | 待定 |
| 9 | 一个限制 | 待定 |
| 10 | 一个敌人 | 待定 |
| 11 | 报价 | 待定 |

值与材料冲突时在格内注「（材料写的是 X）」。`待定` / `不适用` 直接写进格内。

## 全站元数据

- 品牌名：doclens
- 语言：zh-CN + en 双语（面向全球用户）
- 技术栈：静态 HTML
- 主操作：View on GitHub —— 指向 https://github.com/zhlhaohao/doclens
- 客户自有颜色：待定，由下游发牌
- 素材清单：logo `doclens/web_v2/static/assets/app_icon.svg`；截图 **17 张，`docs/site-assets/screenshots/`，含桌面主界面 / 文件管理 / AI 编码 / 手机端四组**——其中四组真实截图 11 张：桌面主界面 P4、文件管理 P5、AI 编码 P6 各 1 张 1600×1000；手机端 8 张 828×1792 竖版（P7 助手首页 + 会话聚焦 / P8 会话信息 + 模型配置 / P9 技能管理 + MCP 连接 / P10 文件管理 + 深色预览）；其余 **示意图 6 张**（文件名带「示意 / 示例」，1600×1000 或 1600×600，slides-gen 用即梦生成的插画，非真实 UI：P13 全端可用 / P16 模型随插随换 / P23 slides-gen 产物流程 / P24 内置代码工作台 / P26 知识库取材 / P28 AI 配图示例）。示意图**不得冒充产品界面**（taste-skill `photos.md` 禁 AI 图当 UI），只能放「概念示意」位或不放。桌面截图 1600 宽：够 `app-frame` 1x，retina 2x 要 2880 会糊——hero 大图位放 P4 时 gate 的 `photo-upscale` 可能拦，拦了就降到 screenshot strip（卡片小图够用）。演讲稿主题色 `#1B4F8A` 蓝 + `#E8622D` 橙（仅登记，不是品牌色决定）；安装镜像链接 3 个（Git / PowerShell 7 / Python 3.13）——**README 原文的域名是 `www.doclens.com.cn/doclens_download/files/`，不是 doclens.art（材料写的是 doclens.art，页面以 README 为准）**
- 站点目录：**2026-12-22 起官网独立为 `../doclens-site` 仓库**（与 1125-1 同级）；首页 `index.html`，子页 `<页>/index.html`，kit 与全部图片共享在 `assets/`（子页引用 `../assets/…`）。**BRIEF.md 以那个仓库里的为准**，本仓库这份是历史副本
- **首页是总入口**：首页只负责跳转，不展开任何子页的内容；子页的 logo 与页脚「首页」回指 `../index.html`。
- **建站规则见下节「建站规则」**（2026-12-21 定，全站适用；站点地图、首页形态、示意图、段落高度、布局都在那里，本节不重复）


## 建站规则（2026-12-21 定，用户逐条确认；建任何页之前先读）

### A. 站点地图
1. **页面层次取自 README.md 顶层章节，只建面向访客的四章**：Vibe coding、知识库问答、文件管理、安装。README 的「配置」「更新」「开发」是装好之后的事，指向 README 对应节（GitHub 锚点），不建页；「License」「联系方式」放首页页尾；README 没有的主题不单独成页（对比、数字员工不建页）。
2. **一个节点 = 一个独立页面地址**。站点地图里不出现锚点；导航不做下拉，导航词直接链到页。
3. **首页只做跳转**。首页 = README「功能特性」总览：八个特性分五段（一段一个 h2 领两个 h3 卡，每卡一张文生图示意图），section 内不放按钮、不展开机制；跳转只靠导航条、hero 按钮和页脚。结构规格见首页节。
4. **一页一义**。一个页面只表达一个主题；README 章内的小节留在该页内，不拆页。
5. **数字员工暂不出现**：不建页、不进导航、不进首页总览；已建页面里的员工内容在重做时移除。
6. **配置 / 更新 / 开发不建页**：首页脚注与安装页用一句话链到 README 对应节。
7. 子页的 logo 与页脚「首页」回指 `../index.html`。

### B. 页面形态与布局
8. **hero 内容高，不撑满一屏**：左侧 h1 + 一句 + 两个按钮，右侧 16:9 框放图（按真实主界面重建的示意图），`object-fit: cover`，框 `aspect-ratio: 16/9`，无黑边无留白；1024 以下图全宽出血。整个 hero ≈0.6 屏，下方紧接第一段内容。
9. **section 一律内容高**（`height:auto; min-height:0`，上下 `--s-8` 内边距），不按整屏撑；kit 默认每段 `min-height:100svh`，页面 CSS 显式覆盖。**读当前段时，下一段的标题要能露出来**。
10. **16:9 的图不进竖框**：放进竖框会上下留黑边、左边一行字对着一大块空。图保持自然高度；两个主题用两列并排装，或一个 h2 领两个 h3 卡。
11. **一屏一个 h2，h2 在左线**；并列主题用 h2 领 h3 卡，不要两个 h2 并排。
12. 特性卡 = h3 + 一句 + 16:9 示意图（628×353，`object-fit: cover`），两卡左右并排（span-6 × 2），1024 以下上下堆叠；单卡段（只有一张卡）不拉伸，保持自然高度。

### C. 示意图
13. **真实界面的示意图，先读图再重建**：`inspect_image` 读原图（布局 / 主题色 / 面板占比 / 可见文字）→ 按读到的结构写 prompt 生成 → 生成后再 `inspect_image` 核对（结构是否齐、有没有冒出伪文字）。不凭像素取样或想象重建。
14. **风格统一**：即梦文生图，近黑底 `#18191b`、米白线 `#eff0f1`、橙 `#ff4a1f`、扁平矢量、16:9；原图 `site/index-assets/`，页面用 `site/assets/img/feat-*.webp`（1600w + 800w srcset）。
    - **抽象示意图**（机制类：文档树、循环、对比）：图内**不出现文字**，只用图形与占位条。
    - **真实界面重建图**（界面类：主界面、文件管理）：**必须带真实文字**——读原图里能看清的中文标签、文件名、按钮文字，照抄进 prompt 生成；这类图**不算**「冒充界面」（它就是界面）。
15. BRIEF 里的 6 张示意图（P13/P16/P23/P24/P26/P28）**不得冒充产品界面**。

### D. 验收与 gate
16. 以上规则与 kit 的整屏节奏（`one-section` / `section-height` / `neighbour` / `hero-screen`）冲突时，**规则优先**，gate 记 OPEN 并在首页节写明原因；perf 必须 0 FAIL；copy-lint 0 FAIL。
17. 豁免上限 5 条（gate 硬限）。已占：中文 h1 压力测试 ×2、中文标题判空 ×1、hero 内容高 ×2。新建页若需豁免，先真修。
18. 批量改 HTML 用脚本时，每处替换必须 `assert`，否则静默漏改会白跑一轮验收。
## 已建页面（2026-12-18）

| 页 | 文件 | 状态 |
|---|---|---|
| `/` | `site/index.html` | 已重做（2026-12-21）：hero + 四屏八特性（h2 领两个 h3 卡，即梦示意图）+ statement + 页尾联系方式，7 屏；GATE PASS（豁免 3）；perf 0 FAIL |
| `install/` | `site/install/index.html` | 信笺风格，已验收（2026-12-21）；perf 0 FAIL；gate OPEN 17（形态冲突，见页节） |
| `features/` | `site/features/index.html` | 已建但不在 README 层次里，**拆入 vibe-coding/ kb-qa/ files/ 后删除** |
| `vibe-coding/` | `site/vibe-coding/index.html` | 重建并验收（2026-12-22）：triptych hero（滑动轮播）+ 四段两卡；perf 0 FAIL；gate OPEN 23（形态冲突） |
| `kb-qa/` | `site/kb-qa/index.html` | 已建（2026-12-21）：hero + pinned 三步 + 三段两卡；perf 0 FAIL |
| `files/` | `site/files/index.html` | 已建并验收（2026-12-21）；perf 0 FAIL；gate OPEN 27（形态冲突，见页节） |

## 站点地图

页面层次取自 README.md 的面向访客的三章 + 安装；每个节点是独立页面，页内小节不进地图。导航条每页相同，无下拉：logo→/ ｜ Vibe coding ｜ 知识库问答 ｜ 文件管理 ｜ 安装 ｜ View on GitHub。

```mermaid
flowchart TD
  H["/ 首页<br/>README「功能特性」总览表<br/>+ 联系方式"]
  H --> V["/vibe-coding/<br/>README「Vibe coding」"]
  H --> Q["/kb-qa/<br/>README「知识库问答」"]
  H --> F["/files/<br/>README「文件管理」"]
  H --> I["/install/<br/>README「安装」"]
  V -. 页尾 .-> Q
  Q -. 页尾 .-> I
  H -. 总览表脚注 .-> R["README §配置 / §更新 / §开发<br/>GitHub 锚点，不建页"]
```

| 页 | README 章 | 入口 | 出口（导航以外） |
|---|---|---|---|
| / | 功能特性 + License + 联系方式 | — | 四个子页（导航 + hero 按钮 + 页脚）；README 配置 / 更新 / 开发（总览表脚注） |
| /vibe-coding/ | Vibe coding | / 导航 | /kb-qa/（页尾） |
| /kb-qa/ | 知识库问答 | / 导航 | /install/（页尾） |
| /files/ | 文件管理 | / 导航 | — |
| /install/ | 安装 | / 导航、hero 按钮 | — |

## 页面

### /

- 目的：= README「功能特性」总览。三秒钟说清「本机跑的个人助理」；每个特性一张示意图，不展开机制、section 内不放按钮；跳转只靠导航、hero 两个按钮和页脚。页尾带 License（Apache 2.0）与联系方式（字段 7）
- h1：本机个人助理：知识库与 vibe coding（已建）
- 独有素材：app_icon.svg；P4 主界面一张（hero collage 里的窗口拼贴）；8 张即梦示意图
- 页面长度：hero ≈0.6 屏 + 特性 5 段（每段 0.8–1.0 屏）+ 数据不出本机 0.7 + 页尾 1；已建，gate OPEN（见下），perf 0 FAIL
- **结构规格**（2026-12-21 定）：
  - hero：collage 形式但**内容高**（规则 8；≈524px@1440）：h1 + 一句 lead + 「看安装步骤」/「View on GitHub」；右侧 16:9 框放**按 P4 真实主界面重建的示意图**（`assets/img/feat-web-ui.webp`，`object-fit: cover`，框 `aspect-ratio:16/9`，无 data-fx 效果），notify 小卡叠左下（手机隐藏）；1024 以下图全宽出血。下方紧接特性第一屏（标题在首屏内露出）
  - 特性 **四屏，每屏一个 h2 + 一行 lead + 两个 h3 卡**；每张卡 = h3 + 一句说明 + 16:9 示意图（自然高度 628×353，`object-fit: cover`，**不撑满屏高、不上下留空**）；两卡左右并排（span-6 × 2），1024 以下上下堆叠
  - **五段分组**（2026-12-21 改）：①搜索与索引（结构感知搜索 / 多格式）②**零嵌入（文档树上的 FTS5/BM25 / 索引是一个本机 SQLite 文件）**③**桌面、手机同一应用**（直接用两张真实截图 P6 AI 编码 1600×1000 + P7 会话聚焦 828×1792，**不加框不圆角**，左桌面右手机并排、等高对齐、顶边对齐）④助手与监控（内置 AI 个人助手 / 后台监控）⑤日记与文件（日记 / Web 文件管理）。共 10 张卡
  - statement「数据不出本机」**作为普通一段**（h2 用页面自己的标题字号，不套 letters-assemble 时刻的 56–208px 巨字——内容高页面里巨字会破坏节奏）+ 三行事实（索引 / 会话与记忆 / 遥测）+ 脚注「配置、更新与开发见 README」
  - close-word「看安装步骤」+ 页脚四列（功能 / 上手 / 项目 / 协议）+ 维护者邮箱 mailto
- **示意图**：规格与规程见「建站规则」C 节。八张题与类型：
  - 界面重建（**带真实中文文字**，照抄原图可见标签）：`feat-search-ui`（桌面检索页：搜索框「索引 节点 树」、列表八行文件名 + 锚点 + 分数、底部「命中 18 条，落在 6 个文件的标题与函数上」）、`feat-main-ui`（桌面主界面：侧栏「全库搜索 / 个人助手 / 文件管理」、欢迎卡「你的个人 AI 助手」+「知识库问答」「AI Coding」+ 路径 + 说明 + 三个推荐、历史会话十行、底部「问助手任何问题… / 发送」）、`feat-web-ui`（手机端文件管理：「搜索文件」、六个文件名带大小、底部「搜索 / 文件 / 对话 / 员工」）、`feat-files`（桌面文件管理：目录树 + 列表「名称 / 大小 / 修改时间」八行 + 预览「月度总结」+「拖拽上传」）、`feat-diary`（便签碎片 → 「2026/11/02 周报」五条）
  - 抽象示意（**无文字**）：`feat-search`（文档树 + 命中节点）、`feat-formats`（十二种文件汇入解析器）、`feat-no-embed`（切块-嵌入-向量库打叉 vs 文档树-FTS5）、`feat-agent`（规划-调工具-读结果循环）、`feat-watch`（一个文件变色 → 对应节点更新）、`feat-sqlite`（目录树 → 带锁的本机 SQLite 文件，文件里是橙色节点树）
  - hero 右侧用 `feat-main-ui`（桌面主界面），与「手机端」卡（`feat-web-ui`）、桌面端卡（`feat-search-ui`）都不同图
结构感知搜索（文档树 + 关键词命中节点）/ 多格式（12 种文件汇入一个解析器）/ 零嵌入（分块-嵌入-向量库打叉 vs 文档树-FTS5 直线）/ Web 界面（**按 P4 真实主界面重建**：先 `inspect_image` 读图，再文生图——窄侧栏三个入口中间橙高亮、欢迎卡带两个胶囊 + 路径 + 建议 chip、历史会话列表、底部输入栏 + 橙发送键；原图 `site/index-assets/A-clean-flat-vector-illustrati-20261221-164805.png`）/ 内置 AI 助手（规划-调工具-读结果循环）/ 后台监控（一个文件变色→对应节点更新）/ 日记（碎片便签→次日成稿）/ 文件管理（目录树-列表-预览三栏）
- 豁免（5，上限）：中文 h1 压力测试 ×2；「doclens 的 Web 界面」h3 中文判空；hero 内容高导致的 `screen-short` / `hero-fold`。**gate 状态 OPEN**：kit 的整屏节奏（one-section / section-height / neighbour / hero-screen）以整屏 hero 为前提，hero 改为内容高后这些检查在后续四屏连锁报错——这是用户要求（横图不撑屏、不留空）与 kit 假设的冲突，不是页面缺陷；perf 0 FAIL，布局检查 1440/1024/390 无发现

### vibe-coding/

- 目的：README「Vibe coding」章——harness agent
- h1：沉浸式编码体验（2026-12-21 改，原「Vibe coding：说需求就动手」；页面待替换）
- 独有素材：P6 AI 编码实拍（hero 右侧，不加框）；P7 会话聚焦（「全端与接力」卡，16:9 框内 contain）；`feat-agent` 循环示意（复用首页）；`vc-compact` 压缩与缓存示意；`code` ×2 / `integrations` / `toggles` / `window` 片段
- 页面长度：hero 0.6 屏 + 四段（每段两卡）+ 页尾；已建（2026-12-21），perf 0 FAIL，gate 按首页同一规则 OPEN
- **文案（2026-12-21 定，以 README 为准；每条 = 标题 + 浓缩 ≤30 字，页面照抄，不改写、不扩写）**：

| 位置 | 标题 | 浓缩（≤30 字） | README 来源行 |
|---|---|---|---|
| hero | 沉浸式编码体验 | 与 Codex、Claude Code 对标的 harness agent，构建在自研 planify 上：规划、调工具、读结果、再迭代。 | 首段 + 用户定位 |
| 卡 1-1 | 对话即编程 | 自主规划、调工具、读结果、继续迭代；每一步轨迹可展开，全程可见。 | 对话即编程 |
| 卡 1-2 | harness 工具箱 | read / write / edit、bash、powershell，长任务后台跑；索引树上 grep / glob。 | 工作目录工具箱 |
| 卡 2-1 | 长期记忆 | 说「记住这个」当场写入，「不用记了」立即退役；记忆库在本机可审计。 | 长期记忆 |
| 卡 2-2 | 技能与 MCP | 兼容社区技能与 MCP：现成 SKILL.md 直接用，任意 MCP 服务器填地址即挂。 | 技能系统 + MCP 生态 |
| 卡 3-1 | 改前快照回退 | 轮首快照 + 写前备份，选一个时间点，把文件恢复成当时的样子。 | 改前快照回退 |
| 卡 3-2 | 安全门禁 | 工作目录外读写：确认 / 放行 / 拦截三态；任务中途可暂停问你。 | 安全门禁 + 询问用户 |
| 卡 4-1 | 上下文压缩与缓存 | 两级自动压缩，长会话保持在窗口内；system prompt 跨轮命中缓存。 | 上下文压缩 + Prompt caching |
| 卡 4-2 | 全端可用与接力 | LLM 循环在后端，桌面与手机无缝切换；关掉页面任务照跑，回来接管现场。 | 全端可用 + 工作接力 + 用户补充 |
| 段 4 下 | 模型随插随换 | Anthropic 与 OpenAI 兼容双协议，填个地址即用，可指向内网。 | 模型随插随换 |
| 页尾前 | 可审计可带走 | 每一步留痕；会话可整份导出；自动三份环形备份。 | 可审计可带走 |

- 没单独成卡、以**段落引导句**带过（卡片里只放浓缩句）：深度代码库理解（段 1 引导句）、CLAUDE.md 兼容（段 2 引导句）、任务清单跟踪（段 3 引导句）
- **重建两次（2026-12-22）**：① 第一次发牌 film hero + word-highlight 定位句，用户不满意；② 第二次发牌（用户要求「不要征求我的同意」）——hero = **`triptych`**（左标题说明 / 中**幻灯片轮播**：四张图（P6 AI 编码、循环示意、P5 文件管理、P7 手机会话）在一条轨道上每 4s **滑入滑出**（transform 0.8s，首张加载时从右滑入），底部四个短横线指示器可点选，指针悬停暂停，图注一行 / 右一个大按钮 View on GitHub），moment = **`liquid-type`**（hero h1，指针划过有水波，software 适配）。素材：P6 AI 编码（拼贴 + 工具箱卡）、P7 手机会话、P5 文件管理、`feat-agent` 循环示意、`vc-compact` 压缩缓存示意（新生成）、`code` ×2 / `integrations` / `toggles` / `window` 片段。6 屏：hero + 四段两卡 + 页尾。文案沿用本表 11 条；卡片里只有浓缩句，三项补充能力在段落引导句。**已验收（2026-12-22，滑动轮播版）**：perf 0 FAIL（CLS 0）；**gate OPEN 23**——18 条内容高/中文冲突（规则 16）；4 条幻灯片固有结构（`bleed-one-side` ×3 轨道待入场的 slide、`visual-empty` 隐藏态的 slide）；1 条 kit 片段内 code 提示行 390 截字。验收时修掉：图上的图注（house rule 不允许）、390 下 #loop 标题被首屏切、hero 按钮高度、路径列省略号、拼贴图 srcset
- 教训：`meta.json` 的 `fits` 是段落类型（hero/statement/section），`pages` 才是页面类型——`headline-arrives` / `lines-rise` 的 pages 不含 software，误用会被 moments check 拒

### kb-qa/

- 目的：README「知识库问答」章——提问、全库搜索、正则 grep、五因子排序、索引更新、启动补扫、文档树、答案带出处
- h1：知识库问答：答案自带出处（已建）
- 独有素材：`feat-search-ui`（hero，桌面检索页重建）；pinned-chapters 三步图：`feat-search-ui`（全库搜索）/ `kb-read`（逐个深读，新）/ `kb-answer`（综合成答案，新）；`feat-search` / `feat-watch` / `feat-no-embed` / `feat-sqlite`（复用首页）；`code` 片段（ripgrep 结果）
- 页面长度：hero 0.6 屏 + pinned「怎么答」2 屏（sticky 持续一屏滚动，三步逐开）+ 三段两卡 + 页尾；已建（2026-12-21），perf 0 FAIL（CLS 0.002）
- 已建结构：hero → 怎么答：三步（**pinned-chapters**，页面唯一 moment）→ 在哪找（文档树索引 / 正则 grep）→ 怎么排、怎么保持新（五因子 / watchdog）→ 零嵌入，索引在本机（两张示意）→ 页尾「看文件管理」
- 注：`feat-search-ui` 在本页出现 3 次（hero / pinned 第一步 / 五因子卡）——同一对象的不同用途，gate 的 photo-set 若报重复，五因子卡改用 `feat-main-ui`

### files/

- 目的：README「文件管理」章——目录树、列表、文件操作、语法高亮、多格式预览、TOC、md 编辑、Git 改动、工作目录
- h1：文件管理：不用切回终端（已建）
- 独有素材：`feat-files`（hero，桌面文件管理重建）；P10 手机端两张（文件管理 / 深色预览，16:9 框内 contain）；P5 桌面文件管理真实截图（「切工作目录」卡）；`code` 片段 ×3（列表 / md 编辑 / diff）
- 页面长度：hero 0.6 屏 + 三段两卡 + **marquee-row**（27 个扩展名横向滚动，页面唯一 moment）+ 页尾；已建并验收（2026-12-21），perf 0 FAIL
- 验收（2026-12-21）：**gate OPEN 27**——内容高 vs 整屏（~17）、marquee 设计（bleed / row-lines / sparse，~6）、中文 h1/h3（3）——按规则 16 不修。真修掉的：marquee 外层要是 `section > .wrap`（裸 div 会被当 section 量边线）；橙色扩展名在深底 4.08:1 → 改 ink 字 + 橙色圆点前缀；390 代码块 tabs 只留一个、chip 隐藏、字号 11px、pre-wrap；最后一段 padding-bottom 收紧
- 已建结构：hero → 目录树、列表、文件操作（列表 code / 手机文件管理）→ 扩展名 marquee → 预览与编辑（手机深色预览 / md 编辑 code）→ Git 改动与工作目录（diff code / P5 截图）→ 页尾「看安装步骤」
- 注：marquee 外层必须 `overflow: clip`，否则克隆轨道让页面横向滚动

### features/（待删除）

- 已建但不在 README 层次里；内容拆入 vibe-coding/ kb-qa/ files/ 后删除目录，删除前把首页导航、页脚、页尾链接都改指向新页

### install/

- README 章：「安装」——四个 `###` 小节原样搬到页面，不拆页、不重排
- **形态（2026-12-21 改）：朴实的信笺风格**——一栏正文，README 安装章的文字、标题层级、代码块、要点列表照抄，像一封安装说明信；**不做卡片、不做终端动画、不做 statement 时刻、不做厂商表、不做 FAQ**。唯一的页面加工：三个安装包链接做成超链接（README 里本就是链接），代码块用等宽字体加浅边框
- h1：安装 doclens（= README 章名）
- 主操作：`pip install doclens`（代码块里的那一行，不做按钮；导航仍保留 View on GitHub）
- 独有素材：README 安装章原文；三个下载链接（Git-2.56.1.2-64-bit.exe / PowerShell-7.6.10-win-x64.msi / python-3.13.16-amd64.exe，域名 `www.doclens.com.cn/doclens_download/files/`）
- 页面长度：内容高，一栏，约 2–3 屏
- 结构：导航 → h1「安装」→ §1 Windows 附加安装（Git Bash、PowerShell 7 两段 + 两个下载链接）→ §2 安装 Python 3.13（Windows 链接、Linux 代码块、确认命令）→ §3 安装 Doclens（pip 代码块 + 两段说明）→ §4 快速开始（cd + doclens 两段代码块）→ 页尾「配置、更新见 README」+ 页脚
- 配置 / 厂商接入表：**不在本页**，README「配置」节管；页尾一句话链过去
- 升级说明：不在本页，README「更新」节管
- 现状：已按本节重建并验收（2026-12-21）。一栏信笺 720px 居中，桌面 4.1 屏 / 手机 5.1 屏；perf 0 FAIL；**gate OPEN 17**——全是信笺形态与 kit 假设的冲突（纯文字无图 `no-visual`、无按钮 `cta`、无时刻 `moment-none`、一封信多个 h2 `one-section`/`one-heading`、文字居中不在 80 左线 `container-edges`、中文 h1 `copy-headline`），按规则 16 规则优先，不修。验收时修掉的真问题：assets 曾被误删（CSS 404）、信笺容器不能叫 `.wrap`（会让检查器把 720 当全页左线）、`data-motion` 要接 motion.js、390 代码块 pre-wrap

## 修改记录

<!-- 用户对站点的每一条修改意见都记一行：日期 · 页 · 用户原话 · 归类 · 处置。
     归类四种：事实（进事实表 / 页节 / 站点地图）、表现（只改页面）、验收（等用户叫「验收」）、拒绝/搁置（写原因）。
     处置写结果：改了哪个字段 / 哪页哪个 section / 待验收 / 已验收。
     用户的原话照抄，不改写——它比归纳更准，也是回溯「为什么这样改」的唯一依据。 -->

| 日期 | 页 | 用户原话 | 归类 | 处置 |
|---|---|---|---|---|
| 2026-12-21 | 全站 | 「为什么 taste skill 会不问我意见，就一次性花两个小时一口气把网站建完了呢」 | 表现（流程） | 已在 taste-site 加 S1/S2/建完停三个停点，首页先确认再铺其余页 |
| 2026-12-21 | 全站 | 「我不想改brief，agent却自动帮我重建了页面，耗费了大量时间」 | 表现（流程） | 已加纪律：改 brief 的那一轮不碰页面文件；复述后必须问「现在重建吗」并停 |
| 2026-12-21 | 全站 | 「把这个质量验收的工作都移到一个单独的环节中，用命令触发」 | 表现（流程） | 已加「验收环节」：建站不跑 gate/截图/检查脚本，只在用户说「验收 <页>」时执行 |
| 2026-12-21 | 全站 | 「只需要在1440和390两个宽度渲染以及验收即可」 | 表现（流程） | consistency --widths 1440,390；check --sizes 1440x900,390x844；shoot 只 1440/390 |
| 2026-12-21 | 全站 | 「用户对站点的所有修改的意见，要记录在 brief」 | 流程 | 已加本节与「修改意见先记录，再动作」纪律 |
| 2026-12-21 | install/ | 「install 页面，采用朴实的信笺风格，将 README 中的内容展示在页面上，对软件的下载地址加上超链接即可，无需复杂的交互」 | 事实（页节形态） | install 节重写：信笺风格一栏正文、README 安装章照抄、只给下载链接加超链接；去掉卡片/动画/厂商表/FAQ。已重建并验收（2026-12-21）；gate OPEN 17 为形态冲突 |
| 2026-12-21 | vibe-coding/ | 「将 vibe-coding/ 页面的文案明确下来，以readme为准，标题+浓缩的内容（30字）」 | 事实（页节文案） | vibe-coding 节新增文案表：11 条标题 + ≤30 字浓缩，每条标 README 来源行；页面待替换 |
| 2026-12-21 | vibe-coding/ | 「将 vibe-coding/ 页面的文案明确下来，以readme为准，标题+浓缩的内容（30字）」 | 事实（页节文案） | vibe-coding 节新增文案表：11 条标题 + ≤30 字浓缩，每条标 README 来源行；页面待替换 |
| 2026-12-21 | vibe-coding/ | 「hero要说明是与codex、claude code对标的产品」 | 事实（定位） | hero 浓缩句加「与 Codex、Claude Code 对标」；README 无此句，以用户为准 |
| 2026-12-21 | vibe-coding/ | 「Vibe coding：说需求就动手 改成 沉浸式编码体验」 | 事实（页节文案） | h1 与 hero 行改为「沉浸式编码体验」；页面待替换 |
| 2026-12-21 | vibe-coding/ | 「技能与 MCP -- 要强调与网上的大量的技能与mcp兼容（怎么说你自己优化）」 | 事实（页节文案） | 卡 2-2 改写：强调开放标准（SKILL.md 开放格式、MCP 开放协议）与社区生态可直接装，不泛称「兼容大量」 |
| 2026-12-21 | vibe-coding/ | 「全端可用与接力 改文案 -- LLM循环在后端，桌面端和手机端可以无缝切换，关掉页面任务照跑，回来接管现场」 | 事实（页节文案） | 卡 4-2 浓缩句改写：点明 LLM 循环在后端、桌面与手机无缝切换 |
| 2026-12-21 | vibe-coding/ | 「工作目录工具箱 , 这个标题令人迷惑，请修改」…「就写harness」 | 事实（页节文案） | 卡 1-2 标题改为「harness」 |
| 2026-12-22 | vibe-coding/ | 「hero的图片我希望用幻灯片轮播」 | 表现 | hero 中栏由三组拼贴硬切改为四张图的交叉淡化轮播（4s / 指示器 / 悬停暂停），图注随图切换 |
| 2026-12-22 | vibe-coding/ | 「要自动滑动入画的动画效果」 | 表现 | 轮播由交叉淡化改为轨道滑动（transform .8s），首张加载时从右滑入；轨道右侧待入场的 slide 会被 layout 检查量成 bleed-one-side，属幻灯片固有结构 |

## 下游说明

- 页面 build 顺序：首页先建、过 gate、截图定 tokens；其余页复用首页的 `:root` 与字体配对，**不重新 deal**（重新 deal 会发不同配色）。首页发牌结果：调色板 `graphite-safety-orange`，字体 `host`（Host Grotesk + JetBrains Mono），`data-ground="sand"`，`data-buttons="arrow"`。
- **产物位置**：`site/<页>/index.html`，kit 副本 `site/assets/`（子页各拷一份，引用改为 `assets/…`；回指首页用 `../index.html`、`../assets/img/app_icon.svg`）。
- 每页单独 arm，**在 `site/` 目录下跑**（marker 在 `site/.taste-skill/`；在子页目录下 arm 会找不到 build）：
  `node <skill>/scripts/gate.mjs --start <页>/index.html --kind software --category "跑在本机的个人助理：知识库与 vibe coding" --primary "<主操作>" --new`
- gate 的 PASS 会关闭 build；之后改动要重新 `--start … --new`。3 轮用尽即 `OPEN`，按技能规则停修、把开放项写进报告。
- 检查器对中文的两处已知误判，走豁免（`.taste-skill/waivers.json`，最多 5 条）：h1 压力测试按拉丁字母数填到 maxChars（中文一字约两字母宽）；时刻（`line-carries-colour` 等）的内缩层会被当成「段落内容」。
- 5 页写完一起跑 `copy-lint.mjs <各页文件>`，看首页标题与各页标题是否共享句式。
- 双语：每页 zh-CN / en 各一份，主操作两份都写 `View on GitHub`（同词）。
- 对每页单独说「用 taste-skill 建 <页>」即可起下一页。
- **建页顺序**：vibe-coding → kb-qa → files，每页过 gate；再按「首页只做跳转」重做首页（含联系方式）；最后删 features/ 并部署。中途不要删 features/，线上会有死链。
- 对比内容（字段 3 / 4）不单独成页：在 vibe-coding/ 和 kb-qa/ 各放一小段「和向量库 RAG / 终端 agent 的差别」，首页总览表「零嵌入」行链到 kb-qa/。
- **部署**：线上地址 `https://www.doclens.com.cn/doclens/`（腾讯云，nginx `location /doclens/` alias 到 `/home/lianghao/doclens_release/site`）。改完页面跑 `./scripts/deploy-site.sh` 一条命令上传并校验（原子替换、留 3 份备份、不需要 sudo）；用户说「部署官网」即执行它。根路径 `/` 与 `/doclens_download/` 是别的站点，部署脚本不碰。
- **教训**：批量改 HTML 用脚本时，每处替换必须 `assert`，否则静默漏改会白跑一轮 10 分钟的验收。
