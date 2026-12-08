# ADR-0110: `<c-dialog>` 统一对话框外壳——top-layer 是正解，z-index 治不了 portal 遮挡（AP-3）

- 状态：已接受
- 日期：2026-12-08（**补记**——归一于 2026-11，本篇事后记录）
- 关联决议：ADR-0109（z-index 五档——本 ADR 说明为何五档不够）、ADR-0111（预览 overlay 不得设 z-index）、ADR-0112（Shoelace 弃用）

> **为什么补记**：对话框外壳的归一是一次**两族并存导致的 bug 修复**，注释里完整记着两族的缺陷
> 与「top-layer 是正解」这个关键判断。零 ADR。而 CLAUDE.md:125/146 把它写成「弹窗一律原生 `<dialog>`」
> ——实际上只对**卡片形态**成立。

## 背景（两族并存，`c-dialog.ts:1-20`）

**族 A**（about / backup / control-panel / watch-changes / workdir-switch）：
自管 scrim 全屏外壳——`:host` fixed + `:host([open])` 遮罩 + `.scrim` + **自绘** `<dialog>` 卡片，
各自管理 Esc。**未走 top-layer**——遇 PDF portal（`document.body` 下）会被压住。

**族 B**（chat-view / files-view / diary-view 三个宿主）：
真原生 `<dialog>` + `showModal()`（top-layer），但**样式三份近似复制**
（border-radius-xl + padding:0 + surface + shadow-lg + max-width:90vw + ::backdrop + `dialog > *` padding），
且 **23 处宿主各自手动 `showModal()`**——files-view 更是用单选 `querySelector("dialog")`
（**同页多 dialog 时只有第一个被模态化**）。

## 决策

### 1. 外壳统一为原生 `<dialog>` + `showModal()`

`c-dialog.ts:22-25` 注释原文：

> 归一：外壳统一为**原生 `<dialog>` + showModal()**（**top-layer 是正解，z-index 治不了 portal 遮挡**），
> 由本组件负责 showModal 时机、ESC/cancel 事件转发、backdrop、移动端撑满；内容用 slot 承载。

**关键判断**：portal 遮挡不能靠提高 z-index 解决——因为 portal 在 `document.body` 下，
z-index 的层叠上下文规则让「谁在上」取决于祖先链，而 top-layer 是浏览器保证的最上层。
（配合 ADR-0111：预览 overlay **不得设 z-index**，否则会创建层叠上下文把 portal 压死。）

### 2. 组件职责边界

| 由 `<c-dialog>` 负责 | 由宿主负责 |
|---|---|
| `showModal()` 时机 | 是否关闭（`cancel` 事件可拦截） |
| ESC / cancel 事件转发 | 内容与标题 |
| backdrop | — |
| 移动端撑满 | — |

**`cancel` 事件可拦截**的设计理由（:28-30）：删轮确认框在提交中要拦截关闭——
宿主决定是否真关，组件只转发。

### 3. 样式归属

- 卡片形态（边框/圆角/阴影/背景）与 backdrop 走 `styles/dialog-frame.ts` 的 `dialogCardStyles`；
- 内容内边距由组件内部 `.card` 包裹层承载——注释（:35-37）说明原因：
  **原 `dialog > *` 规则在 slot 投影下会落到 slot 而非实际内容**，故改由内部包裹层承担。

### 4. min-width 经自定义属性注入，不用内联

`c-dialog.ts:67-74`：`--c-dialog-min-width` 自定义属性注入而非内联 `style`——
**内联优先级高于媒体查询，移动端归零压不住**。

### 5. 移动端卡片内缩 32px

`dialog-frame.ts:43-55`（2026-11-18 修正）。

### 6. 两个基类：防 DRY Misuse

| 基类 | 覆盖 | 刻意不合并的理由 |
|---|---|---|
| `confirm-dialog-base.ts:1-26` | 六个确认框 | 「不主张合成一件」——各状态机确有差异 |
| `input-dialog-base.ts:1-60` | 输入框 | AP-28：未交互不报错 / error 与 hint 分级 |

### 7. 使用形态（实际口径）

- `<c-dialog>` 被 19 个文件使用；
- 32 个 `*dialog.ts` 里 **20 个自身不渲染 `<dialog>`**，是纯内容件——
  由宿主视图（`chat-dialogs.ts` 14 处 / `files-view.ts:1667-1750` 10 处 / `diary-view.ts:419` /
  `search-view.ts:706`）包 `<c-dialog>` 承载；
- **自管 showModal 的例外**：`c-dialog.ts:81` 自身、`chat-message.ts:507`（灯箱，自认「AP-3 例外——灯箱非卡片形态」）。

## 后果

- **「一律原生 dialog」只对卡片形态成立**：自绘 fixed 覆盖层不走 dialog——
  `image-viewer.ts:73`（z-modal）、`download-overlay.ts:16-36`、`drop-zone.ts:8-91`、
  `utils/side-drawer.ts:93`（`role="dialog"` 的 `<aside>`）、`app.ts` swap-overlay。
  CLAUDE.md:125/146 的表述过宽（已在 CLAUDE.md 修正中处理）。
- **top-layer 优于 z-index 的判断可复用**：任何「浮层被 portal/跨 body 元素遮挡」的问题，
  先考虑 top-layer，而非调 z-index。
- **`shared-styles.ts` 已成空壳**（只留注释给 `content-width.spec.ts` 字面断言用）；
  `dialog-frame.ts` 的 `dialogFrameStyles` 已删除，只剩 `dialogCardStyles` + `dialogHeadStyles`。
- **验证**：`tests/c-dialog.spec.ts`。
  **「同页多 dialog 只模态化第一个」这个原始 bug 的回归防护无专门测试**。
