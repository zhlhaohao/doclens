# ADR-0111: 预览 overlay 不得设 z-index、全屏不用 Fullscreen API——两个层叠陷阱

- 状态：已接受
- 日期：2026-12-08（**补记**——修复于 2026-09-29 / 2026-10-19，本篇事后记录）
- 关联决议：ADR-0109（z-index 五档）、ADR-0110（top-layer 是正解）、ADR-0031（PDF 原生预览）

> **为什么补记**：这是两条**反直觉且代价高昂**的教训——「给浮层加 z-index 让它在上」和
> 「用原生 Fullscreen API 做全屏」都会导致 PDF 白屏/灰屏。零 ADR，
> 而 CLAUDE.md 完全没提这两条。

## 决策

### 1. 预览 overlay **不得设 z-index**（2026-09-29 修复）

`doclens/web_v2/frontend/src/styles/chat-view-styles.ts:217-229` 注释原文：

> 移动端预览 overlay。**不得设 z-index**（2026-09-29 修复：对话页参考资料 PDF 在移动浏览器**灰屏的真根因**）——
> z-index 会**创建层叠上下文**，把 `document.body` 下 `z-index:1` 的 pdf-viewer portal 整个压在下面
> （canvas 画好但被挡死）。

**机制**：z-index 不只是「排先后」，它会**创建层叠上下文**。overlay 一旦有 z-index，
它与 portal 的比较就变成「overlay 上下文 vs portal 上下文」的祖先链比较，而非同层比较——
portal（z:1）反而被压死。

**去掉 z-index 后**（注释 :222-226）：

- overlay（`position: absolute`）仍画在静态消息流之上（背景遮罩语义不变）；
- portal（定位 + z:1）**反超** overlay（z:auto）显露 canvas;
- toc-drawer（z:30）等内部浮层在**根上下文**直接比较，仍正确盖住 canvas。

### 2. 全屏不用原生 Fullscreen API（2026-10-19）

`doclens/web_v2/frontend/src/utils/preview-appearance.ts:90-94` 注释：

> 预览全屏（类视频全屏）：**CSS 覆盖层形态——不用原生 Fullscreen API**
> （pdf-viewer 的 portal 挂 `document.body`，全屏顶层元素是本组件时 **portal 会被排除在外导致 PDF 白屏**）。
> body class 联动提升 portal z-index。

**机制**：Fullscreen API 的顶层元素只包含它的子树；portal 在 `document.body` 下、
不在预览组件子树里，全屏时会被浏览器排除 → PDF 白屏。

**替代方案**：CSS 覆盖层 + body class 联动提升 portal z-index。
Esc 退出用 keydown **冒泡阶段**（注释 :94-95：避免与输入框内 Esc 冲突时被拦截）。

### 3. 预览打开时隐藏对话顶栏（同一批修复）

`chat-view-styles.ts:231-235`：

> 移动端预览打开时隐藏对话顶栏：focus-header 因 `backdrop-filter` 需 `z-index:10`，
> 会浮在 `z:auto` 的 preview-overlay 之上（预览界面露出顶栏的「新会话」返回钮——
> **点了回 initial 而非关闭预览**，2026-09-29 修复）。

即：`backdrop-filter` 强制需要 z-index，而 §1 又要求 overlay 不能有 z-index——
两者冲突时**选择隐藏顶栏**而非给 overlay 加 z-index。预览层的返回由 preview-pane 自带 mobile-header 承担。

## 被否决的方案

- **给 overlay 加高 z-index**（如 100）——这正是灰屏的根因：创建层叠上下文压死 portal。
- **用原生 Fullscreen API**——portal 被排除导致白屏。
- **把 portal 移进预览组件子树**——需重构 pdf-viewer 的挂载方式，改动面大且影响桌面端。

## 后果

- **两条规则都是「少做」而非「多做」**：不加 z-index、不用 Fullscreen API——
  反直觉，容易被后续重构「优化」回去。
- **与 z-index 五档纪律不冲突**：五档管的是「需要 z-index 的浮层如何分层」，
  本 ADR 管的是「哪些元素**不该有** z-index」。
- **`backdrop-filter` 是隐藏约束**：它强制元素需要 z-index，因此不能用在需要与 portal 共存的 overlay 上。
- **验证**：`tests/preview-pane.spec.ts`、`tests/pdf-viewer.unit.spec.ts`。
  **移动端灰屏/白屏这两个事故无回归测试**（需真机或 jsdom 层叠模拟，成本高）。
