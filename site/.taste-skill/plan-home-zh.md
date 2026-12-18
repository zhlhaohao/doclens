# doclens 官网 — 首页 `/`（zh-CN）页面计划

## 1. 类型
software（page-type software, site-kind software）

## 2. 发牌
- 调色板 `graphite-safety-orange`（近黑地面 + 红橙强调）：开发者工具的终端配色，也贴合产品自身的深夜 Web UI 与演讲稿登记的 `#E8622D` 橙；深色页属 tech 专属
- 字体 `host`（Host Grotesk + JetBrains Mono）：软件页要的安静、精确
- hero `collage`（文字 span-5，产品主窗口在亮色地面上、被框的右下切，一张小结果卡压在左下）
- nav `nav-mega` · footer `footer-columns` · close `close-word` · rhythm `surface-pairs` · buttons `arrow` · mark `wordmark`
- 亮色地面 `data-ground="sand"`；CSS 地面：hero `bg-mist`（软色晕，不计效果）；agent 段改 plain（`bg-field` 带纹理会与唯一效果冲突，按 backgrounds.md「效果规则」弃用）
- 效果（唯一一个）：`gradient-mesh`，hero 艺术框（deal 列出，slots hero）；卡片段用亮色地面 plain（cards.md 允许；同族静态纹理与效果 id 冲突故不加）
- moments：`letters-assemble`（statement「数据不出本机」，第 4 屏）+ `line-carries-colour`（install 段从 base 走到 surface，第 6 屏）；节拍 1/4/6，互不相邻，后三分之一（employees/compare/faq）安静
- 语义：hero 入场 = 名字先到，再说能做什么；letters-assemble = 把「不出本机」五个字钉进记忆；line = 安装是分界线，装完一切都在本机

## 3. 分屏
| # | id | 一个想法 | 画面 / 种类 | 屏 | moment |
|---|---|---|---|---|---|
| 1 | hero | 本机跑的个人助理：知识库 + vibe coding + 数字员工 | kit `window` 改写为 doclens 检索列表（object）+ `notify` 小卡（loop） | 1 | effect gradient-mesh |
| 2 | app | 结构感知检索：结果锚在标题/函数上 | app-frame：`window`（文件列表）+ `doc`（带标记与出处）（object） | 1 | — |
| 3 | statement | 数据不出本机 | type moment | 1 | letters-assemble |
| 4 | agent | harness agent：对话即编程、跑命令、技能、MCP | features-2x2：`diff-review` / `terminal-run` / `checklist` / `integrations`（fragments） | 2 (.g2) | — |
| 5 | install | 十分钟跑起来 | `ground-surface`，`steps` 三卡 + `terminal-run`（fragment） | 1 | line-carries-colour |
| 6 | employees | 派数字员工干活 | `lanes-agent` 图卡（diagram，脉冲）+ 文字 | 1 | — |
| 7 | compare | 与向量库 RAG、Claude Code 逐项比 | comparison-table（table） | 1 | — |
| 8 | faq | 买家的最后问题 | 文字 | 1 | — |
| 9 | footer.closing | View on GitHub | close-word + footer-columns | 1 | — |

object（`window`）出现 2 次（hero + app-frame），≤ 3 ✓；卡布局：app-frame ×1、2x2 ×1、steps ×1、split ×1 ✓。
