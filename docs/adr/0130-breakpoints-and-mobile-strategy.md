# ADR-0130: 断点体系与移动端策略——单套组件、粗指针判定、JS 侧断点重复

- 状态：已接受
- 日期：2026-12-08（**补记**——本篇汇总）
- 关联决议：ADR-0109（z-index 五档）、ADR-0129（手势——粗指针判定）、ADR-0055（主题包）

> **为什么补记**：移动端适配有三处取舍——单一 1023/1024 断点、
> **同一套组件**靠 CSS 变量切导航形态、JS 侧断点字面量四处重复。
> 且 `frontend/docs/DESIGN.md` 的断点（480/768/1024/1360）与代码**不一致**。

## 决策

### 1. 三档断点

`src/styles/breakpoints.css:1-47`：

| 断点 | 行为 |
|---|---|
| `< 360px` | 基础字号 **90%** |
| `< 1024px` | **移动与平板同行为**（单栏 + 底部 tab-bar） |
| `≥ 1024px` | 桌面（activity bar + 双栏，字号整体小约 1px） |

另有零散 **640px** 档（额度重置时间，`tests/quota-reset-breakpoint.spec.ts` 守卫）。

### 2. 同一套组件，不做两套实现

`app.ts:112-117` + `utils/nav.ts:1-27`：

- 移动/桌面**共用组件**，只靠 CSS 变量 `--cortex-show-activity-bar` / `--cortex-show-tab-bar`
  切换导航形态；
- **无两套实现**——这是「不做移动端专用组件」的明确取舍。

### 3. JS 侧断点是重复字面量（已知瑕疵）

`max-width: 1023px` 在四处各写一遍：

- `app.ts:73`
- `pull-to-refresh.ts:15`
- `chat-turn-hop-controller.ts:13`
- `input-box.ts:323`

`breakpoints.css:4-7` 说明了为什么 CSS 无法用变量（媒体查询条件不支持 `var()`），
但 JS 侧本可以共用常量——**未做**。

### 4. 粗指针判定独立于视口

`src/utils/device.ts:3-8`（ADR-0129 §4）：触屏笔记本算桌面、iPad 算移动。

### 5. 全局样式约定

`src/styles/global.css:8-13,26-34`：

- `100dvh` + `overflow: hidden` + `overscroll-behavior: none`（防页面级弹性滚动）；
- standalone（PWA）模式禁选中并适配安全区。

### 6. 移动端输入框自绘 PIN 键盘

ADR-0001 的 6 位 PIN 登录在移动端用自绘数字键盘（`auth` 相关组件）。

## 后果

- **1024 是唯一主断点**：移动与平板同行为——平板上看到的是移动布局（单栏 + 底部 tab-bar）。
- **JS 侧断点重复是维护隐患**：改断点需同步 4 处 + CSS；无守卫测试。
- **DESIGN.md 的断点与代码不符**（480/768/1024/1360 vs 359/1023/1024）——
  该文档 95% 是 meta.com 电商页面分析，与本应用无关（见 ADR-0131 的文档漂移记录）。
- **验证**：`tests/quota-reset-breakpoint.spec.ts`（640px 档的源码契约断言）。
  **主断点 1024 与 JS 侧四处字面量的一致性无守卫**。
