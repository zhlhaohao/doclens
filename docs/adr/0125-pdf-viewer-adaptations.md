# ADR-0125: PDF 预览适配三件——不可见不加载、rAF 对齐 + visualViewport、`_fitWidthMode`

- 状态：已接受
- 日期：2026-12-08（**补记**——ADR-0031 覆盖组件层，本篇补三条反直觉适配）
- 关联决议：ADR-0031（PDF 原生预览 pdf.js）、ADR-0111（预览 overlay 与全屏两个层叠陷阱）、ADR-0121（md 渲染管线）

> **为什么补记**：ADR-0031 覆盖「用 pdf.js 做原生预览」的决策，但**三条反直觉适配**零记录。
> 它们与 ADR-0111 同类——都是「看起来该这么做、实际会白屏」的经验，
> 极易在重构中被改回去。

## 决策

### 1. 组件不可见时**延迟加载**（2026-09-29 移动端灰屏的另一半）

`src/components/pdf-viewer.ts:316-334`：

> 组件不可见（keep-alive 视图隐藏 / 移动端布局未完成 / 挂载中间态）时延迟加载：
> **0 尺寸容器上初始化 pdf.js 会把适宽 scale 钉成 0**——页面 0 尺寸、loading 正常收尾、
> **无异常**，表现为真机移动浏览器灰屏（2026-09-29 修复：对话页参考资料 PDF 灰屏）。

实现：`_loadWhenVisible()` 用 **rAF 轮询**等 `getBoundingClientRect()` 非零再加载；
**代数守卫**（`_loadSeq`）防连续切文档的竞态。

**顺带收益**（注释 :323-324）：消除 keep-alive 隐藏实例的并发下载——同文档此前会加载 **3 份**。

**为什么这是 0111 的「另一半」**：ADR-0111 讲的是 z-index 层叠导致 portal 被压死（灰屏），
本条讲的是 scale 被钉成 0（同样表现为灰屏）——**同一现象有两个独立根因**。

### 2. portal 用 rAF 每帧对齐 + visualViewport 坐标补偿

`pdf-viewer.ts:432-466`：

- **不用 ResizeObserver**——注释：首次布局可能**只位移不改变尺寸**，ResizeObserver 不会触发；
- 用 **rAF 每帧对齐** portal 位置；
- **坐标补偿 `visualViewport.offset`**——iOS 动态工具栏下 portal 会被对到屏外。

### 3. `_fitWidthMode` 自有标志（pdf.js getter 在 scale≈1.0 时返回 null）

`pdf-viewer.ts:298-303`：

> `currentScaleValue === "page-width"` 判定——pdf.js 在 scale≈1.0 时把 `_currentScaleValue`
> 归一化成数字，**getter 返回 null，「适宽」身份永久丢失** → 容器宽度再变
> （如移动端 detail-overlay 弹出把桌面预览栏宽 ~800 收缩成 390）refit 分支永不重算，
> **页面保持桌面宽度 = 视口只见页面边缘灰底（白屏）**。set page-width 时置 true，用户缩放路径置 false。

即：**不能依赖 pdf.js 的状态判断「是否适宽」**，必须自己记。

### 4. viewer CSS 懒 fetch + adoptedStyleSheets

`pdf-viewer.ts:3-6,38-57`：用 `?url` 懒 fetch CSS 后走 `adoptedStyleSheets`；
失败**只降级 textLayer**（不整体放弃）。

### 5. `pdf-compat.ts`——只补实测缺失且 pdf.js 实际用到的 13 项

`src/utils/pdf-compat.ts:1-72`：

- 范围原则：**只补实测缺失且 pdf.js 实际用到的**（不是照搬某份 polyfill 清单）；
- **主线程注入即可覆盖 worker 路径**（Firefox 112 回退 fake worker）；
- **幂等标志** + **每项独立 try/catch**（一项失败不影响其余）；
- **必须在 import pdf.js 之前安装**（`pdf-viewer.ts:23-33`）。

**背景**：ADR-0031 写「pdfjs-dist 5.x 可能需 legacy build」，现为 **6.3**，
解法是这 13 项手写 polyfill 而非 legacy build。

### 6. pinch 几何收敛单源

`src/utils/pinch-gesture.ts:1-5`：pdf 与 image 两份实现曾漂移，已收敛为单一来源。

### 7. PDF 滚动锚点编码

`src/utils/scroll-memory.ts:60-76`：PDF 锚点编码为 `page × 10000 + ratio × 9999`——
**零 schema 变化**（复用行号锚点的存储格式），见 ADR-0132。

## 后果

- **三条适配都是「少做」而非「多做」**：不可见不加载、不用 ResizeObserver、不信 pdf.js getter——
  都是反直觉的，重构时最易被「优化」回去。
- **同一灰屏两个根因**：ADR-0111（z-index 层叠）+ 本 ADR §1（scale 钉成 0）。
  排查移动端 PDF 灰屏时两条都要查。
- **`pdf-compat` 的范围是实测驱动**：升级 pdf.js 时需重新实测缺失项，不是照抄清单。
- **验证**：`tests/pdf-viewer.unit.spec.ts`（**注意文件名**：ADR-0111 与 CLAUDE.md 引用的
  `tests/pdf-viewer.spec.ts` 不存在）、`tests/preview-pane.spec.ts`。
  **移动端灰屏/白屏四个根因（z-index / scale / portal 对齐 / fitWidth）均无回归测试**（需真机或 jsdom 层叠模拟）。
