# ADR-0131: 前端测试体系——jsdom polyfill、源码契约测试范式、三项守卫缺口

- 状态：已接受（**三项纪律零守卫**）
- 日期：2026-12-08（**补记**——本篇汇总）
- 关联决议：ADR-0109（z-index 五档）、ADR-0110（c-dialog）、ADR-0126（构建即交付）、CLAUDE.md「前端 · 构建为交付标准」

> **为什么补记**：前端有一套**独特做法**——11 个 spec 是「读源文件字面断言」的**源码契约测试**，
> 用来守护「纪律不复活」。但 CLAUDE.md 声明的三条红线（z-index 裸数字 / 1000 行 /
> controller 归属）**恰恰零守卫**。这个反差需要记录。

## 决策

### 1. 测试栈

`vite.config.ts:33-45`：vitest + **jsdom**（`happy-dom` 在 devDependencies 但配置用 jsdom）；
`e2e/` 12 个 Playwright spec 独立跑（`playwright.config.ts:10-47`，独立后端 7890、
`PYTHONPATH` 指回 worktree 防 serve 旧前端）。

### 2. `setup.ts` 的 polyfill 清单

`tests/setup.ts:1-83`——补 jsdom 缺口：

| polyfill | 实现要点 |
|---|---|
| `ResizeObserver` | 空实现 |
| `IntersectionObserver` | **observe 即回调 `isIntersecting=true`**——测试里懒渲染页全部立即渲染 |
| `showModal` / `close` | 原生 dialog 缺口 |
| `execCommand` | **恒 false**（CM6 的 Safari hack 依赖） |
| `Range.getClientRects` / `getBoundingClientRect` | CM6 文本测量 |

### 3. 源码契约测试范式（11 个 spec）

**做法**：读 `src/` 源文件做**字面断言**，守护「某写法不复活 / 某写法唯一」。

| spec | 断言内容 |
|---|---|
| `content-width` | 三视图限宽只用 `--content-max-width: 1080px`，无 820/720，**死 token 不复活** |
| `dialog-primary-button` | 26 个对话框内容件每按钮排恰一个 primary/danger，取消挂 plain；选择型与动态类名豁免 |
| `c-dialog` | 全仓无「裸 `<dialog>` 不 showModal」 |
| `confirm-dialog-base` | 三确认框继承基类；按钮形态只在 button-styles |
| `empty-state-styles` | 全仓无第二处 `.empty` 定义；无死样式；公共块无硬编码 px |
| `badge-styles` | 同上（`.badge`） |
| `form-styles` | 同上（`.input`） |
| `spinner` | keyframes 只有一份，消费点统一 `<c-spinner>` |
| `quota-reset-breakpoint` | 重置时间不带 `q-full`、走 640px 档 |
| `clipboard` | 读源文件（具体断言未展开） |
| `md-viewer-katex-realfile` | 读源文件（具体断言未展开） |

**`shared-styles.ts` 是空壳的原因**（:3-9）：只为让 `content-width` 的「不得复活」断言有意义而保留。

### 4. 跨语言守卫：前端硬编码颜色由 Python 测试把守

`tests/test_architecture.py:381-411`：白名单 5 个文件，
**连 `var(--token, #fallback)` 的浅色回退也禁**。

**注**：该白名单里的 `appearance-section.ts` 是**不存在的死条目**（ADR-0055 提到「设置页外观区块」，
实际唯一入口是 app-bar 循环切换钮）。

## 守卫缺口（三条红线零守卫）

| 纪律 | CLAUDE.md 声明 | 守卫 |
|---|---|---|
| **z-index 禁裸数字** | :148 | **无**（只有 `tests/focus-header.spec.ts:71-80` 查了一处 `calc(... - 1)`） |
| **组件 >1000 行红线** | :150 | **无**（当前 5 个文件越线） |
| **controller 归属**（职责域外迁） | :126 | **无** |

## 后果

- **源码契约测试是有效的纪律守护范式**：能防「死 token 复活」「样式定义重复」「裸 dialog」这类回退。
- **但三条最常被违反的红线恰好无守卫**：
  z-index 裸数字（ADR-0109）、1000 行红线（5 个文件已越线）、controller 归属。
  **建议补三个源码契约 spec**（仿 `content-width.spec.ts` 的做法）。
- **IntersectionObserver polyfill 让懒渲染测试失真**：测试里所有懒加载页立即渲染，
  可能掩盖「懒渲染未触发」的真机问题。
- **`appearance-section.ts` 死条目**应从 `test_architecture.py` 白名单移除。
- **验证**：本 ADR 即测试体系的记录；135 个 vitest spec + 12 个 Playwright e2e。
