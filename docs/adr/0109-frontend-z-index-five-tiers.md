# ADR-0109: 前端 z-index 五档分层与「禁裸数字」纪律（AP-4）

- 状态：已接受
- 日期：2026-12-08（**补记**——决策于 2026-11，本篇事后记录）
- 关联决议：ADR-0110（`<c-dialog>` top-layer 是正解）、ADR-0111（预览 overlay 不得设 z-index）、ADR-0055（应用主题包）

> **为什么补记**：96 篇 ADR 里**没有一篇涉及前端样式分层**，而这是前端最关键的一条纪律——
> 违反它会导致 PDF portal 被压死（移动端灰屏/白屏）。它只存在于 `tokens.css` 的注释与 CLAUDE.md:148。
> 「AP-4」是内部反模式编号，不是 ADR。

## 背景

`tokens.css:24-38` 注释记着历史：

> 裸数字散布史：10→10000 无谱系，两个 9999 互不知晓，**PDF portal 曾被意外压死（灰底实证）**。
> 约定五档，新浮层对号入座，**禁止再造裸数字**。

即：没有谱系的 z-index 会让「谁在上」变成不可推理的问题——两个 9999 互不知晓，
后写的反压先写的，PDF portal（`document.body` 下）被意外遮住。

## 决策

### 1. 五档定义（`tokens.css:36-40`）

| 档 | 值 | 语义（注释原文） |
|---|---|---|
| `--cortex-z-base` | 1 | 组件内局部微调（sticky 头部/徽章/FAB 等，**不跨组件比较**） |
| `--cortex-z-raised` | 10 | 组件内浮起层（下拉菜单/hover 卡，仍属组件内部） |
| `--cortex-z-overlay` | 100 | 跨组件覆盖层（预览栏覆盖、PDF portal 之上、app-bar 层级带） |
| `--cortex-z-toast` | 1000 | 通知/抽屉/拖放指示层（用户操作反馈，须盖过一切内容层） |
| `--cortex-z-modal` | 9999 | 全屏模态/遮罩（图片查看器/下载遮罩/换库遮罩——最顶层） |

**原生 `<dialog>` 不走 z-index**（`showModal()` 自带 top-layer）——见 ADR-0110。

### 2. 禁裸数字

`src/` 内**无一条实际 `z-index: <数字>`**（grep 命中的 3 处都是注释文本：
`c-dialog.ts:8`、`chat-view-styles.ts:220`、`:233`）。
`var(--cortex-z-*))` 共 39 处使用。

### 3. 同档决胜规则：不得与被遮挡元素同档

CLAUDE.md:148：浮层需**低于**某层时用 `calc(var(--cortex-z-raised) - 1)` 显式降档——
**不得与被遮挡元素同档**（同档按 DOM 顺序决胜，后写的反压先写的）。

全仓仅 2 处使用 `calc(... - 1)`：`focus-header.ts:36`、`pull-refresh-indicator.ts:24`。

**实证（2026-11-15 AP-4 归层回归）**：`app-bar` 与 `ptr-indicator` 曾同归 `raised`，
导致下拉刷新胶囊盖住 app-bar、收起不消失——2026-11-17 修正。

### 4. 注释数值漂移（记录，非违规）

三处注释里的数值叙述已过期（代码用的是变量）：

| 位置 | 注释说 | 实际 |
|---|---|---|
| `pdf-viewer.ts:148-152` | 「全屏时提到 101」 | `var(--cortex-z-overlay)` = 100 |
| `preview-pane.ts:191` | 「介于 app-bar(60) 与 toast(1000) 之间」 | app-bar 实为 `raised`(10) |
| `pull-refresh-indicator.ts:11` | 「低于其 50」 | — |

## 后果

- **z-index 变成可推理的**：新浮层按语义对号入座，不必知道其他层的具体值。
- **PDF portal 遮挡问题的正解是 top-layer 而非 z-index**（ADR-0110/0111）——五档不是万能的。
- **纪律靠人工遵守，无守卫测试**：`tests/` 下**无 z-index 五档 / 禁裸数字 / 1000 行红线的断言**。
  建议补一个源码文本契约测试（仿 `content-width.spec.ts` 读源文件字面断言的做法）。
- **验证**：`tests/content-width.spec.ts`（同类源码契约测试的范本）、
  `tests/c-dialog.spec.ts`。
