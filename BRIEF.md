---
kind: software
brand: doclens
lang: zh-CN + en（双语）
stack: static
primary_action: View on GitHub
pages: [/, features/, compare/, install/, about/]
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
| 1 | 这是什么 | 跑在本机的个人助理：知识库、vibe coding 以及听你派遣的科研数字员工 |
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
- **首页是总入口**：首页所有「安装」入口（导航词、下拉菜单、首屏次按钮、「十分钟装好」一屏的主按钮、页尾大按钮、页脚）都链到 `install/`，不再锚到首页自身的 `#install`；首页那屏保留四步摘要 + 「看完整安装指南」+「下载 Python 3.13」两个按钮。子页的 logo 与页脚「首页」回指 `../index.html`。

## 已建页面（2026-12-18）

| 页 | 文件 | 状态 |
|---|---|---|
| `/` | `site/index.html` | GATE PASS（3 项豁免：中文 h1 压力测试 ×2、line-carries-colour 时刻内缩层） |
| `install/` | `site/install/index.html` | GATE OPEN 7（rounds 用尽；perf 0 FAIL；开放项见该页报告） |
| `features/` | `site/features/index.html` | GATE OPEN 3（rounds 用尽；豁免 3：中文 h1、mock 内按钮样式、中文标题名词）；手机端两处段尾留白待修 |

## 页面

### /

- 目的：卖品类——三秒钟说清「本机跑的个人助理」，把人送去 GitHub；**同时是全站总入口**，安装等子页都从这里点进去
- h1：本机个人助理：知识库、vibe coding、数字员工（已建）
- 独有素材：app_icon.svg；桌面主界面 + 手机端实拍（首页只用了 P4 主界面一张，做导航下拉的菜单卡）
- 页面长度：完整页（10 屏）
- 已建结构：hero（collage）→ app-frame（搜索列表 + 带出处文档）→ statement「数据不出本机」→ agent 2×2 → 安装入口屏 → 数字员工（lanes 图）→ 对比（tabs：向量库 RAG / 终端 agent）→ FAQ → close-word + 页脚

### features/

- 目的：卖机制——结构感知检索 / harness agent（对话即编程、技能、MCP、记忆）/ 文件管理 / 数字员工，四组各配一个 UI 片段
- h1：知识库、vibe coding、数字员工，一个网页（已建）
- 独有素材：11 张真实截图全部用上、每张一次（hero 拼贴 6 张：P4/P6/P7/P8/P9；检索段 P5；文件段 P10 两张；全端段 P8/P9）；示意图 6 张不用
- 页面长度：完整页（10 屏）
- 已建结构：hero（triptych 截图拼贴）→ 检索 split → vibe coding app-frame（iris-opens 时刻）→ 技能/MCP/记忆/回退 2×2 → 文件管理 → 数字员工（lanes 图）→ 全端可用 → FAQ → close-word + 页脚

### compare/

- 目的：卖差异——与「现在用什么」逐项对比：vs 向量库 RAG（嵌入 / 向量库 / 云服务 / 分块）、vs Claude Code（网页形态、全端、数据不出本机、模型随插随换）
- h1：待定（同上）
- 独有素材：对比表数据来自字段 3 + 字段 4；首页已有一版 tabs 对比可复用文案
- 页面长度：短页

### install/

- 目的：卖上手——**严格按 README「安装」节的四步**：① Windows 附加（Git Bash 一路默认；PowerShell 7 勾选 "Add 'Open Here' context menus to Explorer"）→ ② Python 3.13（≥3.11 且 <3.15；Windows 勾选 "Add python.exe to PATH"；Linux deadsnakes 五行；`python --version` 确认）→ ③ `pip install doclens`（装的是整个应用，无 Docker/数据库）→ ④ **新开终端**（PATH 提示）→ `cd D:\your-project` → `doclens` → `Uvicorn running on 7860`
- h1：四步装好 doclens，开始 vibe coding（已建）
- 主操作：`pip install doclens`（本页独有：访客已在安装路上，按钮直接给命令；其余页仍为 View on GitHub）
- 独有素材：**三个安装包下载按钮必须都在页面上**（Git-2.56.1.2-64-bit.exe / PowerShell-7.6.10-win-x64.msi / python-3.13.16-amd64.exe，域名见全站元数据）；各厂商接入参数表（智谱 GLM / Kimi / MiniMax / DeepSeek 走 Anthropic 协议，阿里百炼走 OpenAI 兼容——README「配置」节）；升级说明（`pip install -U doclens`、重启、`~/.doclens/` 不丢）
- 页面长度：完整页（10 屏）
- 已建结构：hero（split + 终端）→ 第 1 步两张下载卡 → 第 2 步 Python → statement「一条命令装整个应用」→ 第 3 步 pip → 第 4 步启动 → 厂商表（两屏）→ FAQ → close-word + 页脚

### about/

- 目的：卖人——个人维护者、开源协议、联系方式
- h1：待定（同上）
- 独有素材：字段 7（维护者与邮箱）；手机号与第二邮箱是否出现待定
- 页面长度：短页

## 下游说明

- 页面 build 顺序：首页先建、过 gate、截图定 tokens；其余页复用首页的 `:root` 与字体配对，**不重新 deal**（重新 deal 会发不同配色）。首页发牌结果：调色板 `graphite-safety-orange`，字体 `host`（Host Grotesk + JetBrains Mono），`data-ground="sand"`，`data-buttons="arrow"`。
- **产物位置**：`site/<页>/index.html`，kit 副本 `site/assets/`（子页各拷一份，引用改为 `assets/…`；回指首页用 `../index.html`、`../assets/img/app_icon.svg`）。
- 每页单独 arm，**在 `site/` 目录下跑**（marker 在 `site/.taste-skill/`；在子页目录下 arm 会找不到 build）：
  `node <skill>/scripts/gate.mjs --start <页>/index.html --kind software --category "跑在本机的个人助理：知识库、vibe coding 以及听你派遣的科研数字员工" --primary "<主操作>" --new`
- gate 的 PASS 会关闭 build；之后改动要重新 `--start … --new`。3 轮用尽即 `OPEN`，按技能规则停修、把开放项写进报告。
- 检查器对中文的两处已知误判，走豁免（`.taste-skill/waivers.json`，最多 5 条）：h1 压力测试按拉丁字母数填到 maxChars（中文一字约两字母宽）；时刻（`line-carries-colour` 等）的内缩层会被当成「段落内容」。
- 5 页写完一起跑 `copy-lint.mjs <各页文件>`，看首页标题与各页标题是否共享句式。
- 双语：每页 zh-CN / en 各一份，主操作两份都写 `View on GitHub`（同词）。
- 对每页单独说「用 taste-skill 建 <页>」即可起下一页。
- **部署**：线上地址 `https://www.doclens.com.cn/doclens/`（腾讯云，nginx `location /doclens/` alias 到 `/home/lianghao/doclens_release/site`）。改完页面跑 `./scripts/deploy-site.sh` 一条命令上传并校验（原子替换、留 3 份备份、不需要 sudo）；用户说「部署官网」即执行它。根路径 `/` 与 `/doclens_download/` 是别的站点，部署脚本不碰。
- **教训**：批量改 HTML 用脚本时，每处替换必须 `assert`，否则静默漏改会白跑一轮 10 分钟的验收。
