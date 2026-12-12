# ADR-0121: Markdown 渲染管线与 XSS 边界——DOMPurify 白名单、mermaid svg 直注

- 状态：已接受（**mermaid svg 直注是有意决策，见 §4**）
- 日期：2026-12-08（**补记**——管线分批落地，本篇事后记录）
- 关联决议：ADR-0032（服务端分词）、ADR-0046（CodeMirror）、ADR-0111（预览层叠陷阱）

> **为什么补记**：这是前端的**安全面**，零 ADR。`sanitize.ts` 的注释写明起因是
> 「**V1 存储 XSS 修复**」+「marked v18 默认对内联 HTML原样保留」——即这条管线修过真实 XSS。
> 另一处 `mermaid-diagram.ts` 把渲染出的 svg **未经 sanitize 直接 innerHTML**，
> 需要明确这是有意还是疏漏。

## 决策

### 1. 统一清洗入口：DOMPurify 默认白名单 + 两个属性

`src/utils/sanitize.ts:1-19`：

```ts
export function sanitizeHtml(html: string): string {
  return DOMPurify.sanitize(html, { ADD_ATTR: ["loading", "target"] }) as string;
}
```

注释（:4-11）写明**为什么必须清洗**：

> marked v18 默认对内联 HTML 原样保留（raw passthrough），既不转义也不过滤，
> 因此用户投递的 `<img onerror>`、`<a href="javascript:...">` 等载荷会直接生效。
> DOMPurify 默认即移除 `<script>`、`on*` 事件属性、`javascript:`/`vbscript:` 等危险 URI；
> `ADD_ATTR` 显式保留 marked renderer 用到的 `loading`（img 懒加载）与 `target`（链接）。
> **`data-*` 属性默认保留——md-viewer 的 `data-source-line` 行定位依赖它。**

**约束**：`data-*` 不能加进白名单也不能禁——它是行号锚点（§5）的载体。

### 2. 聊天与预览各用独立 `Marked` 实例

`src/utils/marked-math.ts:1-13`：

> 背景：md-viewer 的公式支持挂在**全局** marked 上（`ensureMdConfigured`），
> 只在打开过文档预览后才注册——**纯聊天场景（AI 气泡）拿不到公式渲染**。
> 这里用独立的 `new Marked()` 实例，与全局 marked 互不影响。

组件模块级创建一次（`chat-message.ts:34-37`）。
**注意**：组件还需把 `katex/dist/katex.min.css?inline` 注入 shadow styles，
否则 `.katex` 只有结构没有样式（:11-12）。

### 3. CJK 语境行内公式规则（自写，替代标准规则）

`marked-math.ts:43-76`。注释列明标准规则在中文语境**大面积失效**的两个限制：

1. `start()` 要求开 `$` 前必须是空格（或行首）——`type-$l$`、`，$W^{lk}$`、`：$\alpha$`、`→$(...)`
   这些紧贴中文/符号的写法直接被跳过；
2. 闭 `$` 的 lookahead 只认 `[\s?!\.,:？！。，：]`——`$...$（`、`$...$）`、`$...$；` 无法闭合。

**后果**（注释 :59-61）：跳过/无法闭合后 `$...$` 落入 marked 默认规则，
反斜杠转义与 `_` emphasis 会**把公式啃烂**（`\|`→`|`、`\alpha`→α 文本、`_j(...)k_`→`<em>`）。

自写规则还要防 `$100 和 $200` 的货币误判（:65）。
**注册顺序**：后注册者先匹配，须在 `marked-katex` **之后**注册。

### 4. mermaid svg **未经 sanitize 直接 innerHTML**（有意）

`src/utils/mermaid-diagram.ts:150-158`：

```ts
({ svg } = await mermaid.render(`mmd-${Date.now()}-${seq++}`, src, host));
...
block.innerHTML = svg;
```

**为什么可以不过（宿主的）sanitize**：mermaid 产出的 svg 来自 `mermaid.render()` 的
**受控渲染**，输入是 AI/用户写的 mermaid 源码文本——mermaid 自身对源码做解析，
不透传任意 HTML（与 marked 的 raw passthrough 性质不同）。

**边界**（何时需要重新评估）：若将来允许用户上传任意 `.svg` 文件并内联渲染，
或 mermaid 配置开了 `htmlLabels` 且标签内容来自不可信源，则必须过 sanitize。

**本 ADR 明确记录**：当前形态是有意决策，不是疏漏——但**依赖 mermaid 自身的安全性**，
升级 mermaid 大版本时需复核。

**复核补记（2026-12-12，接入文档预览时核对 mermaid 12.4.1）**：`securityLevel: "strict"`
下 mermaid 在序列化阶段**自己**过一遍 DOMPurify（`cleanUpSvgCode` 之后、非 loose 档位
统一执行，`ADD_TAGS`/`ADD_ATTR` 走它的白名单）。所以 svg 直注实际有**两层**防线：
mermaid 内置清洗 + 上面的受控渲染。ADR 原文「未经 sanitize」指未经**宿主的**
`sanitizeHtml`，不是无清洗——措辞以此为准。

### 4a. mermaid 围栏的两处接线（AI 气泡 / 文档预览）

围栏渲染本体单源在 `src/utils/mermaid-diagram.ts`（`isMermaidLang` / `autoFixMermaid` /
`mermaidPlaceholder` / `renderMermaidBlocks`），两个宿主各自接线：

| | AI 气泡 `chat-message.ts` | 文档预览 `md-viewer.ts` |
|---|---|---|
| marked 实例 | 独立 `createMathMarked()` | 全局 `marked` + `blockRenderer` |
| 分流位置 | `makeCodeRenderer`（`marked-math.ts`） | `blockRenderer.code` |
| 回填时机 | `updated()` → `renderRoot` | 单块：`updated()`；分页：`_renderPage(i)` 逐页 |
| 占位块属性 | 无 | `data-source-line` 行号锚点（§5） |

- 文档预览 **2026-12-12 才接线**（气泡是 2026-12-07）。在此之前 `mermaid-diagram.ts`
  头注释写「AI 气泡 / 文档预览共用」但预览侧从未接线——注释先行于实现。
- **行号锚点必须带**：占位 div 缺 `data-source-line` 会从锚点序列消失，其行跨度
  被并入前一个锚块（同 `table`/`hr` 的教训，`md-viewer.ts` renderer 注释）。
- **分页模式逐页回填**：pdf/pptx/xlsx/epub 的页是懒渲染的，滚动到才 `_renderPage`，
  回填必须挂在页级；`updated()` 只管单块模式（否则与首页在途那次重复渲染）。
- **content 未变的重渲染不丢 svg**：解析记忆化 + `innerHTML` 绑定同值跳过，DOM 不重建。
- **关键词高亮跳过 svg**：`_highlightKeyword` 的 `<mark>` 是 `createElement` 造的
  HTML 命名空间元素，插进 SVG 子树不渲染且命中词所在节点标签会整个消失。
- **样式公共块** `src/styles/mermaid-styles.ts`（`mermaidBlockStyles`）：shadow DOM 下
  两处各带一份，单源保证观感一致；依赖宿主提供 `.md-body` 包裹层。
- **验证**：`tests/chat-message-mermaid.spec.ts`（20 例）、`tests/md-viewer-mermaid.spec.ts`（7 例）。

### 5. 块级行号锚点：preprocess 缓存 + 游标顺序反推 + 前缀表二分

`src/components/md-viewer.ts:27-73,176-180`：

- marked v18 的 token **无行号**，用 preprocess 缓存源文本 + 游标顺序反推；
- 行计数用**前缀表二分**——注释：原二次方算法万行约 400ms；
- `table` / `hr` 也要注入行号，否则高大表格下插值 overshoot。

### 6. `breaks: true`（GFM 换行）

`marked-math.ts:172-176`：AI 多选项回答常无空行分隔；
预览同开，保持「所见 = 原文换行」。

### 7. 图像路径重写

`marked-math.ts:99-146,184-196`：知识库图像路径重写到 `/api/preview/raw`；
会话 `tmp` 目录走专用端点；**Windows 绝对路径的盘符优先于协议检测**（`C:` 不被当协议）。

### 8. 性能：`content-visibility` + 分页懒渲染 + 记忆化

`md-viewer.ts:429-438,620-626,669-706`：

- 块级 `content-visibility: auto` + `contain-intrinsic-size: auto 500px`（epub 14 万行）；
- 分页文档骨架先行，`IntersectionObserver` 提前 2000px 才 parse；
- 单块模式 parse + sanitize 结果**记忆化**。

### 9. 图片：icon 阈值 500px

`md-viewer.ts:90-137,194-203`：`loading="lazy"` + `<figure>`；
底层像素 ≤500 视为 icon **不放大**（6 docx / 90 图采样，500 是断层）；
相对路径按文档目录解析，越出 workdir 不重写。

## 后果

- **XSS 防线是单点**：`sanitizeHtml` 是唯一入口——任何绕过它直接 `innerHTML` 的路径都是风险
  （mermaid 是已知且有意的例外，§4）。
- **`data-*` 是白名单与功能的耦合点**：行号锚点依赖它，不能为「更严格」而禁掉。
- **两条 marked 实例**：聊天与预览互不影响，代价是配置要各自维护（公式扩展已收敛单源，AP-6）。
- **CJK 公式规则是自写**：跟随 marked-katex 上游升级时需回归。
- **验证**：`tests/md-viewer.spec.ts`、`tests/md-viewer-katex-realfile.spec.ts`（读源文件断言）、
  `tests/chat-message.spec.ts`。
  **sanitize 的 XSS 载荷回归（`<img onerror>` / `javascript:`）无专门测试**——这是 V1 事故的防护缺口。
