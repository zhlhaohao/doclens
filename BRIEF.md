---
kind: software
brand: doclens
lang: zh-CN + en（双语）
stack: static
primary_action: View on GitHub
pages: [/, vibe-coding/, kb-qa/, files/, install/, config/, update/, dev/, about/]
page_tree_source: README.md 顶层章节（2026-12-21 定）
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
- 站点目录：全部产物在仓库根的 `site/` 下（首页 `site/index.html`，子页 `site/<页>/index.html`），kit 副本在 `site/assets/`，子页各自拷一份
- **首页是总入口**：首页只负责跳转，不展开任何子页的内容；子页的 logo 与页脚「首页」回指 `../index.html`。
- **站点地图四条规则**（2026-12-21 定）：
  1. **页面层次 = README.md 顶层章节**。README 的每个 `##` 章对应一个页面，页名取章名的英文路径；README 没有的主题不单独成页（对比、数字员工不建页）。
  2. **一个节点 = 一个独立页面地址**。站点地图里不出现锚点；导航不做下拉，导航词直接链到页。
  3. **首页只做跳转**。首页 = README「功能特性」总览表：每行一个子页入口，不展开任何子页内容。
  4. **一页一义**。一个页面只表达一个主题；README 章内的小节留在该页内，不拆页。
5. **数字员工暂不出现**：不建页、不进导航、不进首页总览、config/ 页不放「数字员工派活」小节；已建页面里的员工内容在重做时移除。

## 已建页面（2026-12-18）

| 页 | 文件 | 状态 |
|---|---|---|
| `/` | `site/index.html` | GATE PASS，但**仍含 6 展开屏，待改为 README「功能特性」总览式跳转页**（改页档） |
| `install/` | `site/install/index.html` | 已建；GATE OPEN 7（开放项见该页报告） |
| `features/` | `site/features/index.html` | 已建但不在 README 层次里，**拆入 vibe-coding/ kb-qa/ files/ 后删除** |
| `vibe-coding/` `kb-qa/` `files/` `config/` `update/` `dev/` `about/` | 待建 | 见「页面」节 |

## 站点地图

页面层次照 README.md 的顶层章节；每个节点是独立页面，页内小节不进地图。导航条每页相同：logo→/ ｜ Vibe coding ｜ 知识库问答 ｜ 文件管理 ｜ 安装 ｜ 配置 ｜ 更新 ｜ 开发 ｜ 关于 ｜ View on GitHub。

```mermaid
flowchart TD
  H["/ 首页<br/>README「功能特性」总览"]
  H --> V["/vibe-coding/<br/>README「Vibe coding」"]
  H --> Q["/kb-qa/<br/>README「知识库问答」"]
  H --> F["/files/<br/>README「文件管理」"]
  H --> I["/install/<br/>README「安装」"]
  H --> C["/config/<br/>README「配置」"]
  H --> U["/update/<br/>README「更新」"]
  H --> D["/dev/<br/>README「开发」"]
  H --> A["/about/<br/>README「License」「联系方式」"]
  V -. 页尾 .-> Q
  Q -. 页尾 .-> I
```

| 页 | README 章 | 入口 | 出口（导航以外） |
|---|---|---|---|
| / | 功能特性 | — | 八个子页（导航 + 总览表每行 + 页脚） |
| /vibe-coding/ | Vibe coding | / 总览表 | /kb-qa/（页尾） |
| /kb-qa/ | 知识库问答 | / 总览表 | /install/（页尾） |
| /files/ | 文件管理 | / 总览表 | — |
| /install/ | 安装 | / 总览表 | — |
| /config/ | 配置 | / 总览表 | — |
| /update/ | 更新 | / 总览表 | — |
| /dev/ | 开发 | / 总览表 | — |
| /about/ | License、联系方式 | / 总览表、页脚 | — |

## 页面

### /

- 目的：= README「功能特性」总览表。三秒钟说清「本机跑的个人助理」，每一行把人送去一个子页；不展开任何子页内容
- h1：本机个人助理：知识库与 vibe coding（首页重做时改；现 h1 含「数字员工」，重做时去掉）
- 独有素材：app_icon.svg；P4 主界面一张（hero）
- 页面长度：短页（≤4 屏）
- 目标结构：hero（h1 + 两个按钮：看安装 / View on GitHub）→ 总览表（README 功能特性 7 行：结构感知搜索 / 多格式 / 零嵌入 / Web UI / 内置 AI 助手 / 后台监控 / 文件管理，每行链到对应页）→ statement「数据不出本机」→ close-word + 页脚
- **现状与差距**：已建首页有 app-frame、agent 2×2、数字员工、对比、FAQ 五屏展开，违反「首页只做跳转」；待按「改页」档重做，展开内容搬到对应子页，数字员工段直接删除

### vibe-coding/

- 目的：README「Vibe coding」章——harness agent：对话即编程、工具箱、子代理、记忆、任务板、CLAUDE.md、MCP、技能、压缩、缓存、回退、门禁、全端、接力、数据不出本机、模型随插随换
- h1：待定（下游按首页句式派生，含「vibe coding」）
- 独有素材：P6 AI 编码实拍、P7/P8 手机端会话与模型配置截图；`diff-review` / `chat` / `window` / `toggles` / `checklist` / `code` 片段；iris-opens 时刻可从 features/ 搬
- 页面长度：完整页（README 这一章 17 行能力，按 2×2 卡 + app-frame 分组）
- 来源：features/ 的 agent 段 + agent-cards 段

### kb-qa/

- 目的：README「知识库问答」章——提问、全库搜索、正则 grep、五因子排序、索引更新、启动补扫、文档树、答案带出处
- h1：待定（含「知识库问答」）
- 独有素材：P5 文件管理实拍；`window`+`doc` app-frame 可从首页搬；`search` 片段
- 页面长度：完整页（8 行能力）
- 来源：首页 app-frame 段 + features/ 检索段

### files/

- 目的：README「文件管理」章——目录树、列表、文件操作、语法高亮、多格式预览、TOC、md 编辑、Git 改动、工作目录
- h1：待定（含「文件管理」）
- 独有素材：P10 手机端两张（文件管理 / 深色预览）
- 页面长度：完整页（9 行能力）
- 来源：features/ 文件段

### features/（待删除）

- 已建但不在 README 层次里；内容拆入 vibe-coding/ kb-qa/ files/ 后删除目录，删除前把首页导航、页脚、页尾链接都改指向新页

### install/

- README 章：「安装」（四个 `###` 小节留在本页内，不拆页）
- 目的：卖上手——**严格按 README「安装」节的四步**：① Windows 附加（Git Bash 一路默认；PowerShell 7 勾选 "Add 'Open Here' context menus to Explorer"）→ ② Python 3.13（≥3.11 且 <3.15；Windows 勾选 "Add python.exe to PATH"；Linux deadsnakes 五行；`python --version` 确认）→ ③ `pip install doclens`（装的是整个应用，无 Docker/数据库）→ ④ **新开终端**（PATH 提示）→ `cd D:\your-project` → `doclens` → `Uvicorn running on 7860`
- h1：四步装好 doclens，开始 vibe coding（已建）
- 主操作：`pip install doclens`（本页独有：访客已在安装路上，按钮直接给命令；其余页仍为 View on GitHub）
- 独有素材：**三个安装包下载按钮必须都在页面上**（Git-2.56.1.2-64-bit.exe / PowerShell-7.6.10-win-x64.msi / python-3.13.16-amd64.exe，域名见全站元数据）；各厂商接入参数表（智谱 GLM / Kimi / MiniMax / DeepSeek 走 Anthropic 协议，阿里百炼走 OpenAI 兼容——README「配置」节）；升级说明（`pip install -U doclens`、重启、`~/.doclens/` 不丢）
- 页面长度：完整页（10 屏）
- 已建结构：hero（split + 终端）→ 第 1 步两张下载卡 → 第 2 步 Python → statement「一条命令装整个应用」→ 第 3 步 pip → 第 4 步启动 → 厂商表（两屏）→ FAQ → close-word + 页脚

### config/

- README 章：「配置」（其中「数字员工」小节**本页不放**）
- 目的：设置页六个分区、模型预设、各厂商接入参数
- h1：待定（含「配置」）
- 独有素材：README 配置表的变量（PLANIFY_* / CORTEX_* / JIMENG_* / BAIDU_WEATHER_AK）；五家厂商接入表（可从 install/ 页搬来，install/ 页只留一句「装好后去配置页填模型」）
- 页面长度：完整页
- 注：install/ 页现有的厂商表搬到本页；install/ 只保留四步

### update/

- README 章：「更新」
- 目的：pip 升级、重启、配置与索引不丢、源码升级（git pull + pip -e + 前端构建）
- h1：待定（含「更新」）
- 页面长度：短页

### dev/

- README 章：「开发」
- 目的：源码开发环境（venv、dev 依赖、本地覆盖 treesearch/planify、Playwright）、日常启动脚本、前端构建与测试、后端测试
- h1：待定（含「开发」）
- 页面长度：短页

### about/

- README 章：「License」「联系方式」
- 目的：Apache 2.0；维护者 Lianghao（字段 7）；GitHub / PyPI 链接
- h1：待定（含「关于」或「联系」）
- 独有素材：字段 7；手机号与第二邮箱是否出现待定
- 页面长度：短页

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
- **建页顺序**：vibe-coding → kb-qa → files → config → update → dev → about，每页过 gate；再按「首页只做跳转」重做首页；最后删 features/ 并部署。中途不要删 features/，线上会有死链。
- 对比内容（字段 3 / 4）不单独成页：在 vibe-coding/ 和 kb-qa/ 各放一小段「和向量库 RAG / 终端 agent 的差别」，首页总览表「零嵌入」行链到 kb-qa/。
- **部署**：线上地址 `https://www.doclens.com.cn/doclens/`（腾讯云，nginx `location /doclens/` alias 到 `/home/lianghao/doclens_release/site`）。改完页面跑 `./scripts/deploy-site.sh` 一条命令上传并校验（原子替换、留 3 份备份、不需要 sudo）；用户说「部署官网」即执行它。根路径 `/` 与 `/doclens_download/` 是别的站点，部署脚本不碰。
- **教训**：批量改 HTML 用脚本时，每处替换必须 `assert`，否则静默漏改会白跑一轮 10 分钟的验收。
