# ADR-0112: 弃用 Shoelace——自建 icon.ts + 原生 `<dialog>`（Meta 设计系统改造）

- 状态：已接受
- 日期：2026-12-08（**补记**——迁移于 2026-07，本篇事后记录）
- 关联决议：ADR-0055（应用主题包）、ADR-0110（`<c-dialog>` 统一外壳）、ADR-0109（z-index 五档）

> **为什么补记**：这是一次**第三方组件库整体弃用**的决策——影响全仓每个组件，
> 但只以 git hash（`9c8bc3a9`）形式存在于 `main.ts` 注释。CLAUDE.md:150 提了「已弃用」，无 ADR。

## 背景

2026-07 的 Meta 设计系统改造（commit `9c8bc3a9`）引入自有 tokens（`tokens.css` 约 200 个 `--cortex-*` 变量），
与 Shoelace 的 `--sl-*` 体系并行。两者并存导致：

- 样式双轨（同一组件可能一半用 `--cortex-*` 一半用 `--sl-*`）；
- 主题切换要同时维护两套 token（ADR-0055 的主题包只在 `--cortex-*` 上工作）；
- 图标与弹窗走 Shoelace 的组件，与自建的 `<c-dialog>` / `icon.ts` 语义重叠。

## 决策

### 1. 全仓弃用 Shoelace（`main.ts:1-5`）

注释原文：

> Shoelace 已于 2026-07 Meta 设计系统改造（`9c8bc3a9`）后弃用——全仓零 `<sl-*>` 标签，
> 图标走自建 `components/icon.ts`（lucide-static 内联），弹窗走原生 `<dialog>`。
> 此前残留的 9 个 shoelace import 白付构建体积，已于 2026-11-17 一并清除（含 `tokens.css` 的 `--sl-*` 映射）。

**现状核实**：`package.json` 无 `@shoelace-style` 依赖（grep 命中 0）。

### 2. 替代方案

| 能力 | 替代 |
|---|---|
| 图标 | 自建 `components/icon.ts`（lucide-static **内联**）——不依赖网络/字体文件 |
| 弹窗 | 原生 `<dialog>` + `showModal()`（ADR-0110） |
| 样式 token | `tokens.css` 的 `--cortex-*`（ADR-0109 的 z-index 五档是其一部分） |
| 主题 | 主题包（ADR-0055）只在 `--cortex-*` 上工作 |

### 3. 清理分两步

1. **2026-07**（`9c8bc3a9`）：改造时弃用，全仓零 `<sl-*>` 标签；
2. **2026-11-17**：清除残留的 9 个 shoelace import + `tokens.css` 的 `--sl-*` 映射。

第二步是「白付构建体积」的清理——标签不用了但 import 还在，bundler 仍会打包。

## 后果

- **迁移期四个月（07 → 11-17）**：标签已弃用但 import 与 token 映射仍在，付了构建体积。
- **图标内联的取舍**：lucide-static 内联让图标不依赖网络/字体文件（离线可用），
  代价是包体积含全部用到的 SVG 路径。
- **勿再引入**：CLAUDE.md:150 已写明「已弃用，勿再引入」——本 ADR 补上决策背景。
- **验证**：无专门测试（迁移类决策，靠「全仓零 `<sl-*>`」的 grep 事实保证）。
  **无守卫测试防重新引入**（建议补一个源码契约测试，仿 `content-width.spec.ts`）。
