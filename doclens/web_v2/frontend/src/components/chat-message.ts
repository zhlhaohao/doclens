import { LitElement, html, css, unsafeCSS } from "lit";
import type { PropertyValues } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { sanitizeHtml } from "../utils/sanitize";
import { createMathMarked } from "../utils/marked-math";
import { renderMermaidBlocks } from "../utils/mermaid-diagram";
// shadow DOM 隔离全局样式，KaTeX CSS 必须内联注入组件 styles（同 md-viewer）
import katexStyles from "katex/dist/katex.min.css?inline";
import type { ChatMessage, ToolStep } from "../state/types";
import { isCoarsePointer } from "../utils/device";
import { copyText, createCopiedFlash, COPY_FEEDBACK_MS } from "../utils/clipboard";
import { fileExists } from "../api/files";
import { mermaidBlockStyles } from "../styles/mermaid-styles";
import { traceStepsOf } from "./chat-tool-trace";
import { formatElapsed, formatTokens } from "../utils/format";
import { assignmentCardsOf } from "../utils/assignment-cards";
import "./ask-card";
import "./assignment-card";

/** 消息时间格式化：今天 HH:MM:SS，非今天 MM-DD HH:MM:SS（精确到秒）。
 *  非法/缺失输入返回 ""（操作行不渲染时间位）。导出供测试。 */
export function formatMsgTime(iso: string | undefined, now = new Date()): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  if (sameDay) return `${hh}:${mm}:${ss}`;
  const M = String(d.getMonth() + 1).padStart(2, "0");
  const D = String(d.getDate()).padStart(2, "0");
  return `${M}-${D} ${hh}:${mm}:${ss}`;
}

/** 思考深度档位 → 中文标签（与设置页「思考深度」选项文案对齐）。 */
const THINKING_DEPTH_LABELS: Record<string, string> = {
  high: "高思考",
  medium: "中思考",
  low: "低思考",
  off: "无思考",
  auto: "默认",
};

/** AI bubble 模型 label 格式化：`模型label（高思考/中思考/低思考/无思考/默认）`。
 *  - depth 有合法值 → `label（深度中文）`（unknown 档位兜底原样透传）；
 *  - depth 缺省（null/undefined/""）→ 原样返回 label（向后兼容旧后端，不乱拼括号）；
 *  - label 为空 → 返回 ""（由调用方回退「思考中」占位文案）。导出供测试。 */
export function formatModelWithThinking(
  label: string | null | undefined,
  depth: string | null | undefined,
): string {
  const base = (label ?? "").trim();
  if (!base) return "";
  const d = (depth ?? "").trim().toLowerCase();
  if (!d) return base;
  return `${base}（${THINKING_DEPTH_LABELS[d] ?? d}）`;
}

/** AI 气泡专用 marked 实例（模块级单例）。不能用全局 marked：
 *  其 KaTeX 扩展注册在 md-viewer.ensureMdConfigured()，只在打开过
 *  文档预览后才生效，聊天页不能依赖那个时序。 */
const chatMarked = createMathMarked({ codeCopyBtn: true });
/** 行内代码跳转钮存在性缓存（模块级，跨消息共享）：路径 → 是否存在。
 *  文件在会话期间被删/建的概率低，且缓存只影响「是否显示跳转钮」，错了代价是一次 404 toast。 */
const _jumpPathCache = new Map<string, boolean>();
/** 测试钩子：清存在性缓存（模块级状态跨用例残留会让 mock 失效）。 */
export function _resetJumpPathCacheForTest(): void { _jumpPathCache.clear(); }
/** 代码块复制钮（2026-11-25）：renderer 本体在 marked-math.makeCodeRenderer
 *  （单源，含 mermaid 围栏分流）；这里只负责事件委托（innerHTML 内容无法用
 *  @click 模板绑定）。 */

@customElement("chat-message")
export class ChatMessageEl extends LitElement {
  static styles = [
    unsafeCSS(katexStyles),
    mermaidBlockStyles,
    css`
    :host {
      display: block;
      max-width: 78%;
    }
    :host([role="user"]) {
      align-self: flex-end;
      /* 气泡 + 重问钮 纵向堆叠并靠右对齐 */
      display: flex;
      flex-direction: column;
      align-items: flex-end;
    }
    :host([role="assistant"]) {
      align-self: flex-start;
      width: 100%;
      max-width: 100%;
      /* 气泡 + 复制钮 纵向堆叠并靠左对齐 */
      display: flex;
      flex-direction: column;
      align-items: flex-start;
    }
    .bubble {
      padding: 10px 14px;
      border-radius: var(--cortex-radius-lg);
      font-size: var(--cortex-fs-md);
      line-height: 1.6;
      word-break: break-word;
      box-shadow: var(--cortex-shadow-sm);
    }
    /* 用户气泡：淡蓝底 + 深蓝字（iMessage 风，--cortex-chat-bubble-* token）。
       满饱和钴蓝只给「动作」（发送按钮），气泡是「内容」不该比 AI 回复更响 */
    :host([role="user"]) .bubble {
      display: flex;
      align-items: center;   /* 显式垂直居中：单行文字/匿名文本节点居中显示 */
      background: var(--cortex-chat-bubble-user);
      color: var(--cortex-chat-bubble-user-text);
      border: 1px solid var(--cortex-chat-bubble-user-border);
      border-bottom-right-radius: 6px;
      /* 用户输入按纯文本展示：保留换行、不解析 markdown */
      white-space: pre-wrap;
      /* user 气泡收紧：单行纯文本不需要 .bubble 通用的 10px 内边距与 1.6 行高，
         否则短消息气泡偏高（≈44px → ≈35px）。AI 气泡保留宽松值以适配多行 markdown。 */
      padding: 7px 12px;
      line-height: 1.4;
    }
    /* 消息操作行（user：时间+重问+回退 / assistant：时间+复制）：默认隐藏，
       桌面 hover 消息 / 移动端点击气泡时浮现（.hovered class，两态复用） */
    .actions {
      display: flex;
      align-items: center;
      gap: 2px;
      margin-top: 2px;
    }
    /* 操作行行首的消息时间（今天 HH:MM，非今天 MM-DD HH:MM）：
       与按钮同律默认隐藏（opacity 0），hover/点击浮现时一起淡入 */
    .ts {
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-subtle);
      margin-right: 4px;
      white-space: nowrap;
      font-variant-numeric: tabular-nums;
      opacity: 0;
      transition: opacity var(--cortex-duration-fast);
    }
    /* AI 气泡：浅灰底、无边框（Muse 式，2026-12-16）。画布纯白，全宽气泡靠灰/白色块差辨轮廓。
       气泡内把 surface-muted 反相成白：代码块 / inline code / 表头 / trace 块原用
       surface-muted（≈气泡底色，会消失），覆写后成为「灰底里的白块」，层次反转。
       只在 .bubble 作用域内，不影响气泡外的任何元素。多子元素（trace / md）仍用普通文档流堆叠。 */
    :host([role="assistant"]) .bubble {
      --cortex-surface-muted: var(--cortex-chat-bubble-inner);
      background: var(--cortex-chat-bubble-ai);
      color: var(--cortex-text);
      border: 1px solid var(--cortex-chat-bubble-ai-border);
      border-bottom-left-radius: 6px;
      width: 100%;
      box-sizing: border-box;  /* outer 宽度计入 padding+border，不溢出 host */
    }
    /* assistant 回复的 markdown 渲染（紧凑气泡风格） */
    .md-body > :first-child { margin-top: 0; }
    .md-body > :last-child { margin-bottom: 0; }
    .md-body p { margin: 0.5em 0; }
    /* 结构化日程里的 section header：示例里是「?【周立松总经理】（今天）日程安排」
       这种带 ? 前缀的 H2 行内突出渲染为蓝色块标题 */
    .md-body h1, .md-body h2, .md-body h3, .md-body h4 {
      margin: 0.7em 0 0.4em;
      line-height: 1.4;
      color: var(--cortex-chat-section);
      font-weight: 600;
    }
    .md-body h1 { font-size: 1.05em; }
    .md-body h2 { font-size: 1em; }
    .md-body h3 { font-size: 0.95em; }
    .md-body h4 { font-size: 0.92em; }
    /* H2 内若以 ? 开头，去掉 ? 显示 + 让整行更醒目（贴近示例效果） */
    .md-body h2::before {
      content: "";
      display: inline-block;
      width: 4px;
      height: 1em;
      background: var(--cortex-chat-section);
      border-radius: 2px;
      margin-right: 8px;
      vertical-align: -2px;
    }
    .md-body ul, .md-body ol { margin: 0.4em 0; padding-left: 1.4em; }
    .md-body li { margin: 0.2em 0; }
    /* 结构化日程的"时间 + 描述"行：示例里是 09:00 日常工作 / 14:00 ... */
    .md-body li:has(> code),
    .md-body p > code:first-child {
      font-family: var(--cortex-font-mono);
    }
    .md-body .code-block {
      position: relative;   /* 代码块复制钮的定位锚 */
    }
    .md-body .code-block > pre { margin: 0.5em 0; }
    /* 代码块复制钮（2026-11-25；2026-12-16 改纯图标）：hover 代码块浮现；触屏无 hover 常显。
       无边框圆形 + 半透明底，1em 图标随 font-size；两枚 svg 叠放，按 data-state 切换显隐。 */
    .md-body .code-copy {
      position: absolute;
      top: 6px;
      right: 6px;
      display: grid;
      place-items: center;
      width: 26px;
      height: 26px;
      padding: 0;
      border: none;
      border-radius: var(--cortex-radius-circle);
      background: color-mix(in srgb, var(--cortex-surface) 72%, transparent);
      color: var(--cortex-text-muted);
      cursor: pointer;
      font-size: 14px;   /* svg 尺寸 = 1em */
      opacity: 0;
      transition: opacity var(--cortex-duration-fast), color var(--cortex-duration-fast);
    }
    .md-body .code-copy > span { grid-area: 1 / 1; display: grid; place-items: center; }
    .md-body .code-copy svg { width: 1em; height: 1em; display: block; }
    .md-body .code-copy .ico-check { display: none; }
    .md-body .code-copy[data-state="ok"] .ico-copy { display: none; }
    .md-body .code-copy[data-state="ok"] .ico-check { display: grid; }
    .md-body .code-copy[data-state="ok"] { color: var(--cortex-success-ink); }
    .md-body .code-copy[data-state="fail"] { color: var(--cortex-danger); }
    .md-body .code-block:hover .code-copy,
    .md-body .inline-code:hover .code-copy,
    .md-body .code-copy:focus { opacity: 1; }
    /* 触屏（粗指针）：点代码块本身才浮现它的钮，且只这一个（.show-copy 由 _onClick 切换） */
    .md-body .code-block.show-copy .code-copy,
    .md-body .inline-code.show-copy .code-copy { opacity: 1; }
    .md-body .code-copy:hover { color: var(--cortex-primary); background: var(--cortex-surface); }
    /* 行内代码复制钮（2026-12-16）：锚在 .inline-code 上，绝对定位到右侧不撑行高；
       22px 小一号。有跳转钮时（.code-jump）两钮并排：跳转钮贴着代码，复制钮再右移一格。 */
    .md-body .inline-code { position: relative; }
    .md-body .inline-code > code { padding-right: 0; }
    .md-body .inline-code .code-copy,
    .md-body .inline-code .code-jump {
      position: absolute;
      top: 50%;
      width: 22px;
      height: 22px;
      font-size: 12px;
      opacity: 0;
      transition: opacity var(--cortex-duration-fast), color var(--cortex-duration-fast);
    }
    .md-body .inline-code .code-copy {
      right: -4px;
      transform: translateY(-50%) translateX(100%);
    }
    .md-body .inline-code .code-jump {
      right: -4px;
      transform: translateY(-50%) translateX(100%);
      display: grid;
      place-items: center;
      padding: 0;
      border: none;
      border-radius: var(--cortex-radius-circle);
      background: color-mix(in srgb, var(--cortex-surface) 72%, transparent);
      color: var(--cortex-text-muted);
      cursor: pointer;
    }
    .md-body .inline-code .code-jump svg { width: 1em; height: 1em; display: block; }
    /* 跳转钮在前（贴代码）、复制钮在后：有跳转钮（.has-jump，不依赖 :has）时复制钮右移 24px */
    .md-body .inline-code.has-jump .code-copy { transform: translateY(-50%) translateX(calc(100% + 24px)); }
    .md-body .inline-code .code-jump:hover { color: var(--cortex-primary); background: var(--cortex-surface); }
    /* 显隐：桌面 hover / 触屏 .show-copy（与复制钮同步） */
    .md-body .inline-code:hover .code-jump,
    .md-body .inline-code.show-copy .code-jump,
    .md-body .code-jump:focus { opacity: 1; }
    /* 触屏不再常显（2026-12-16 用户要求「点击才呈现」）：粗指针下点气泡 →
       :host(.hovered) → 上面那条规则让 .code-copy 浮现；再点钮复制。 */
    .md-body pre {
      background: var(--cortex-surface-muted);
      padding: 8px 10px;
      border-radius: var(--cortex-radius-md);
      overflow-x: auto;
      font-family: var(--cortex-font-mono);
      font-size: var(--cortex-fs-sm);
      margin: 0.5em 0;
      border: 1px solid var(--cortex-border-muted);
    }
    .md-body code {
      font-family: var(--cortex-font-mono);
      font-size: 0.92em;
      color: var(--cortex-chat-section);
      background: var(--cortex-surface-muted);
      padding: 1px 6px;
      border-radius: var(--cortex-radius-sm);
    }
    .md-body :not(pre) > code {
      background: var(--cortex-surface-muted);
      padding: 0 3px;
      border-radius: var(--cortex-radius-sm);
    }
    /* mermaid 围栏：样式在 styles/mermaid-styles 公共块（与 md-viewer 文档
     * 预览共用），2026-12-12 抽出。 */
    .md-body blockquote {
      border-left: 3px solid var(--cortex-primary);
      padding-left: 12px;
      margin: 0.5em 0;
      color: var(--cortex-text-muted);
      background: var(--cortex-primary-soft);
      border-radius: 0 6px 6px 0;
      padding-top: 6px;
      padding-bottom: 6px;
    }
    .md-body table {
      border-collapse: collapse;
      margin: 0.5em 0;
      font-size: var(--cortex-fs-sm);
      display: block;
      overflow-x: auto;  /* 宽表横向滚动，避免撑破气泡 */
    }
    .md-body th, .md-body td {
      border: 1px solid var(--cortex-border);
      padding: 4px 8px;
      text-align: left;
      vertical-align: top;
    }
    .md-body th {
      background: var(--cortex-surface-muted);
      font-weight: 600;
    }
    /* 结构化引用卡片：path 来自检索工具结果（非 AI 正文），任意扩展名/格式都可点 */
    .references {
      margin-top: 8px;
      padding-top: 8px;
      border-top: 1px solid var(--cortex-border-muted);
    }
    .references-title {
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-subtle);
      margin-bottom: 4px;
    }
    .references ul {
      margin: 0;
      padding: 0;
      list-style: none;
      display: flex;
      flex-direction: column;
      gap: 2px;
    }
    .ref-link {
      color: var(--cortex-primary);
      text-decoration: none;
      cursor: pointer;
      font-weight: 500;
      font-size: var(--cortex-fs-sm);
      border-radius: var(--cortex-radius-sm);
      word-break: break-all;
    }
    .md-body .ref-link:hover {
      background: var(--cortex-primary-soft);
      text-decoration: underline;
    }
    .thinking {
      color: var(--cortex-text-subtle);
      font-style: italic;
    }
    /* 耗时计数（P2 反馈）：纯生成期秒表——长静默不再像卡死。
       分隔符「·」随文本节点走（不再用 margin 造间距），单行拼成
       「模型 · 59s · 3.5k tokens」。 */
    .thinking .elapsed {
      font-variant-numeric: tabular-nums;
      font-style: normal;
    }
    /* 生成进度（2026-12-07）：后端时间节流推 progress——长生成期间显示
       token 数，与秒表同行为视觉补充（秒表只说"在走"，token 数说"走了多少"）。 */
    .thinking .progress {
      font-variant-numeric: tabular-nums;
      font-style: normal;
      color: var(--cortex-text-subtle);
    }
    /* 思考流双行尾部滑窗（2026-10-05 二修）：可滚动容器 + JS 锚定尾部
       （updated() 里 scrollTop=scrollHeight）——超高时显示最后两行，
       不足两行时 scrollTop 赋值无效果、内容自然从顶显示。纯 CSS 方案
       均缺陷：rtl 只锚水平（纵向裁底冻结头两行）；flex-end 贴底在内容
       不足两行时把单行压到第二行位置（首行空置）。滚动条隐藏与
       chat-stream 同款。unicode-bidi:plaintext 保持中英混排阅读顺序。 */
    .thinking-stream {
      max-height: 3em;
      overflow-y: auto;
      overflow-x: hidden;
      line-height: 1.5;
      color: var(--cortex-text-subtle);
      font-style: italic;
      font-size: var(--cortex-fs-sm);
      white-space: pre-wrap;
      word-break: break-all;
      scrollbar-width: none;
      -ms-overflow-style: none;
    }
    .thinking-stream::-webkit-scrollbar { display: none; }
    .thinking-stream > span {
      unicode-bidi: plaintext;
    }
    .trace-sep {
      border-top: 1px dashed var(--cortex-border);
      margin: 8px 0;
    }
    /* 缓存失效徽标（仅当轮 SSE，不落库）：提示本轮前缀缓存未命中——
       本轮输入按全价重算。不做危险色（不是错误），用中性弱提示。 */
    .cache-miss {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      margin-top: 6px;
      padding: 2px 8px;
      border: 1px solid var(--cortex-border);
      border-radius: var(--cortex-radius-sm);
      background: var(--cortex-surface-muted);
      color: var(--cortex-text-subtle);
      font-size: var(--cortex-fs-xs);
      line-height: 1.6;
      font-variant-numeric: tabular-nums;
    }
    /* 消息操作钮见下方 .actions/.reask/.rewind/.export/.delete/.copy —— 时间戳与按钮同一行浮现 */
    .reask, .rewind, .export, .delete, .copy {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 26px;
      height: 26px;
      padding: 0;
      background: transparent;
      border: none;
      border-radius: var(--cortex-radius-sm);
      color: var(--cortex-text-subtle);
      font-size: var(--cortex-fs-sm);
      cursor: pointer;
      opacity: 0;
      transition: opacity var(--cortex-duration-fast), color var(--cortex-duration-fast),
        background var(--cortex-duration-fast);
    }
    :host(.hovered) .ts,
    :host(.hovered) .reask,
    :host(.hovered) .rewind,
    :host(.hovered) .export,
    :host(.hovered) .delete,
    :host(.hovered) .copy,
    :host(:focus-within) .ts,
    :host(:focus-within) .reask,
    :host(:focus-within) .rewind,
    :host(:focus-within) .export,
    :host(:focus-within) .delete,
    :host(:focus-within) .copy,
    .ts:focus,
    .reask:focus,
    .rewind:focus,
    .export:focus,
    .delete:focus,
    .copy:focus { opacity: 1; }
    .reask:hover, .rewind:hover, .export:hover, .delete:hover, .copy:hover {
      color: var(--cortex-primary);
      background: var(--cortex-surface-muted);
    }
    .rewind:disabled,
    .delete:disabled {
      opacity: 0.35;
      cursor: not-allowed;
    }
    /* 删轮是破坏性操作：hover 用危险色提示 */
    .delete:hover {
      color: var(--cortex-danger);
    }
    /* AI 复制钮靠右（与 user 动作区左右对称） */
    .copy { margin-left: auto; }
    /* 对话图片缩略图行（ADR-0034） */
    .chat-imgs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 6px; }
    .chat-img {
      width: 96px; height: 96px; object-fit: cover; border-radius: 8px;
      border: 1px solid var(--cortex-border); cursor: zoom-in; display: block;
    }
    /* 知识库图像内联（jimeng 生成图等，2026-10-28）：md-body 内的 kb-img */
    .md-body img.kb-img {
      max-width: min(360px, 100%); max-height: 360px; object-fit: contain;
      border-radius: 8px; border: 1px solid var(--cortex-border);
      cursor: zoom-in; display: block; margin: 8px 0;
    }
    dialog.img-preview-dialog {
      border: none; padding: 0; background: transparent; max-width: 92vw; max-height: 92vh;
    }
    dialog.img-preview-dialog img {
      max-width: 92vw; max-height: 92vh; object-fit: contain; border-radius: 8px;
      cursor: zoom-out; display: block;
    }
    dialog.img-preview-dialog::backdrop { background: rgba(0, 0, 0, 0.75); }
  `,
  ];

  @property({ reflect: true }) role: "user" | "assistant" = "user";
  @property({ attribute: false }) message: ChatMessage | null = null;
  /** 流式期间禁用回退钮（本轮快照尚未固化，与输入框禁用同律，ADR-0027）。
   *  重问不受影响（纯拷贝无服务端副作用）。 */
  @property({ type: Boolean }) rewindDisabled = false;
  /** 「展开/收起全部思考过程」全局指令（chat-stream 三钮组下发）：
   *  null = 自动（各 trace 自行管理），true/false = 强制本消息 trace 的展开态。 */
  @property({ attribute: false }) traceExpandOverride: boolean | null = null;
  /** 派活卡（ADR-0068）：停止请求在途的 assignment_id 集合（chat-view 持有，
   *  经 chat-stream 透传；卡内按钮禁用防重复点击）。 */
  @property({ attribute: false }) assignmentStopping: ReadonlySet<string> = new Set();
  @property({ type: Boolean }) interjectPending = false;
  /** 回合生成中（ADR-0048 插话入口锚点）：来自会话 streaming 态，整回合
   *  稳定为 true——插话按钮绑它而非「有 running 工具步骤」（后者在每轮
   *  工具结束到下一轮 tool_call 的 LLM 流式间隙会翻 false，按钮闪烁）。
   *  恢复态（断开续跑回页占位）同样为 true——插话入口照常可用（ADR-0048）。 */
  @property({ type: Boolean }) generating = false;
  /** 恢复态（ADR-0028 断开续跑）：占位文案从「思考中」换为后台续跑说明
   *  （无本地 SSE 流，5s 轮询接管——秒表仍走，给「仍在进行」的进展感）。 */
  @property({ type: Boolean }) recovering = false;
  /** 当前激活模型名（来自 /api/status.model_name：激活 LLM 预设名优先，回退 model id）。
   *  assistant 占位行展示「{模型} · 59s · 3.5k tokens」；**仅作回退**——progress 事件
   *  携带 model / model_label（本次实际调用及其预设名，兜底切换后不同）时优先用后者
   *  （2026-12-23）。空串/null 时仅显示「思考中...」。 */
  @property({ attribute: false }) modelName: string | null = null;
  /** 全局思考深度档位（来自 store.status.thinking_depth）：仅在 progress 尚未携带
   *  本次调用档位时作兜底，保证占位行从第一帧就带括号、3s 后不跳变。 */
  @property({ attribute: false }) thinkingDepth: string | null = null;
  /** 复制成功后的瞬时反馈：图标由 copy 变 check，1.5s 后恢复 */
  @state() private _copied = false;
  private _copiedFlash = createCopiedFlash(() => { this._copied = false; });
  /** 对话图片全屏预览（ADR-0034）：data URL，非 null 时渲染 dialog 放大图
   *  （showModal top-layer，见 updated；AP-3 例外——灯箱非卡片形态，
   *   *  自留原生 dialog）；kb-img 内联图点击复用同状态。 */
  @state() private _imgPreview: string | null = null;
  /** 思考流滑窗尾锚 rAF guard（同帧多次 updated 合并为单次） */
  private _thinkingRafPending = false;
  /** 纯生成期耗时计数（P2 反馈）：占位期间每秒 +1，正文首 token 到达即停。 */
  @state() private _elapsedSec = 0;
  private _elapsedTimer?: number;
  private _elapsedAnchor = 0;

  private _syncElapsedTimer(active: boolean): void {
    const need = active && this.message?.content === "";
    const running = this._elapsedTimer !== undefined;
    if (need && !running) {
      this._elapsedAnchor = Date.now();
      this._elapsedSec = 0;
      this._elapsedTimer = window.setInterval(() => {
        this._elapsedSec = Math.floor((Date.now() - this._elapsedAnchor) / 1000);
      }, 1000);
    } else if (!need && running) {
      window.clearInterval(this._elapsedTimer);
      this._elapsedTimer = undefined;
      this._elapsedSec = 0;
    }
  }

  firstUpdated() {
    this.addEventListener("click", this._onClick);
    /* mouseenter/leave 不冒泡且进入后代不重复触发：保证鼠标在整条消息范围内
       （气泡 + 按钮）持续显示按钮，避免移向按钮途中 CSS :hover 丢失导致消失。
       桌面 = hover 浮现/移出隐藏；移动端（粗指针）由点击切换（_onClickBubble）。 */
    this.addEventListener("mouseenter", this._onHoverChange);
    this.addEventListener("mouseleave", this._onHoverChange);
  }

  /** 行内代码跳转钮存在性校验（2026-12-16）：renderer 对「像路径」的行内代码
   *  预埋 hidden 的 .code-jump；这里逐个调 fileExists——存在 → 去 hidden 并给
   *  span 加 .has-jump（复制钮右移）；不存在 → 移除按钮（span 不变，复制钮不偏移）。
   *  同路径模块级缓存，流式重渲不重复请求。 */
  private async _verifyJumpTargets(): Promise<void> {
    const btns = [...this.renderRoot.querySelectorAll<HTMLButtonElement>(".code-jump[hidden][data-path]")];
    if (!btns.length) return;
    const results = await Promise.all(btns.map(async (b) => {
      const p = b.dataset.path ?? "";
      let ok = _jumpPathCache.get(p);
      if (ok === undefined) {
        try { ok = await fileExists(p); } catch { ok = false; }
        _jumpPathCache.set(p, ok);
      }
      return [b, ok] as const;
    }));
    // 流式期间 innerHTML 可能已被重建：按钮若已脱离文档则跳过（下一轮 updated 会再验）
    for (const [btn, ok] of results) {
      if (!btn.isConnected) continue;
      if (ok) {
        btn.removeAttribute("hidden");
        btn.closest(".inline-code")?.classList.add("has-jump");
      } else {
        btn.remove();
      }
    }
  }

  updated(changed: PropertyValues) {
    // 纯生成期秒表（P2 反馈）：占位期间计时，正文首 token / 生成结束即停
    this._syncElapsedTimer(this.generating);
    // mermaid 围栏渲染：气泡 innerHTML 重建（content 流式增量 / 换消息）后
    // 占位块的 svg 被冲掉，需重渲；renderMermaidBlocks 内部按「源码未变且
    // 已有 svg」跳过，无围栏时零开销（一次 querySelector）。
    if (changed.has("message") || changed.has("role")) {
      void this._renderMermaid();
      void this._verifyJumpTargets();
    }
    // 图片预览 dialog：showModal 进 top-layer（center + backdrop + ESC 关闭）。
    // open 状态由 _imgPreview 驱动：非 null 且尚未 open 时唤起；close 事件回落。
    const dlg = this.renderRoot.querySelector<HTMLDialogElement>("dialog.img-preview-dialog");
    if (this._imgPreview && dlg && !dlg.open) dlg.showModal();
    // 思考流滑窗尾锚（2026-10-05 二修）：thinking 增量到达 → 滚到滑窗底部，
    // 可见区恒为最后两行（最新思考）。延迟到下一帧让浏览器完成布局后再读
    // scrollHeight；不足两行时 scrollTop 赋值无效（无溢出），内容自然从顶
    // 显示，避免 flex-end 方案「单行被压到第二行、首行空置」的缺陷。
    if (this.message?.thinking && !this._thinkingRafPending) {
      this._thinkingRafPending = true;
      requestAnimationFrame(() => {
        this._thinkingRafPending = false;
        const el = this.renderRoot.querySelector<HTMLElement>(".thinking-stream");
        if (el) el.scrollTop = el.scrollHeight;
      });
    }
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._syncElapsedTimer(false); // 秒表随组件卸载停止
    this.removeEventListener("click", this._onClick);
    this.removeEventListener("mouseenter", this._onHoverChange);
    this.removeEventListener("mouseleave", this._onHoverChange);
    this._copiedFlash.dispose();
  }

  private _renderMermaid(): void {
    // 高度变化不用额外通知：chat-stream 的窗口内定时贴底已覆盖「子组件
    // 异步长高」场景（见其 updated 注释）。在途回填前校验块仍 isConnected
    // （在 renderMermaidBlocks 内），组件卸载后自然丢弃。
    void renderMermaidBlocks(this.renderRoot);
  }

  private _onHoverChange = (e: MouseEvent): void => {
    this.classList.toggle("hovered", e.type === "mouseenter");
  };

  /** 移动端（粗指针无 hover）：点击气泡切换操作行（时间+按钮）浮现，
   *  再点收起。桌面点击无此切换（hover 已覆盖，点击留给 ref-link 等委托）。
   *  命中按钮/链接等交互元素时不切换（点击目标是操作本身）。 */
  private _onClickBubble = (e: MouseEvent): void => {
    if (!isCoarsePointer()) return;
    const path = e.composedPath();
    const hitInteractive = path.some(
      (n) =>
        n instanceof HTMLElement &&
        (n.closest("button, a, [contenteditable]") !== null ||
          n.classList.contains("ref-link")),
    );
    if (hitInteractive) return;
    this.classList.toggle("hovered");
  };

  /** 点击代码块复制钮：复制该块 code 文本，按钮短暂切 check 图标；失败冒泡
   *  copy-failed（toast 与整条复制同协议）。按钮不响应期间置 disabled，防连点。
   *  块级钮取兄弟 <pre><code>；行内钮（data-inline）取同级 <code>。 */
  private _onCodeCopy = async (btn: HTMLButtonElement): Promise<void> => {
    const code = btn.hasAttribute("data-inline")
      ? btn.previousElementSibling?.textContent ?? ""   // 行内钮：<code> 紧邻在前
      : btn.parentElement?.querySelector("pre > code")?.textContent ?? "";
    btn.disabled = true;
    const ok = await copyText(code);
    // 纯图标钮（2026-12-16）：不改 textContent（会抹掉 svg），切 data-state 换图标 + title
    btn.dataset.state = ok ? "ok" : "fail";
    btn.title = ok ? "已复制" : "复制失败";
    btn.disabled = false;
    window.setTimeout(() => {
      btn.dataset.state = "idle";
      btn.title = "复制代码";
    }, COPY_FEEDBACK_MS);
    if (!ok) {
      this.dispatchEvent(
        new CustomEvent("copy-failed", { bubbles: true, composed: true }),
      );
    }
  };

  /** 事件委托：命中 .ref-link 时派发 reference-click（供 chat-view 打开预览）；
   *  命中 img.kb-img 时全屏预览（复用对话图片的 img-preview-dialog）；
   *  命中 .code-copy 时复制所在代码块；
   *  粗指针下命中 .code-block / .inline-code（非按钮）→ 切换该块的 .show-copy，
   *  只亮这一个（用户 2026-12-16：代码块图标点在其上才显示，不随气泡 hovered 全亮）；
   *  未命中时移动端走气泡点击切换（操作行浮现）。 */
  private _onClick = (e: MouseEvent): void => {
    const path_ = e.composedPath();
    const kbImg = path_.find(
      (n): n is HTMLImageElement =>
        n instanceof HTMLImageElement && n.classList.contains("kb-img"),
    );
    if (kbImg) {
      this._imgPreview = kbImg.src;
      return;
    }
    const codeCopy = path_.find(
      (n): n is HTMLButtonElement =>
        n instanceof HTMLButtonElement && n.classList.contains("code-copy"),
    );
    if (codeCopy) {
      e.stopPropagation();
      void this._onCodeCopy(codeCopy);
      return;
    }
    // 行内代码「跳转」钮：URL（data-url）→ 新窗口打开；知识库路径（data-path）→
    // 与「## 参考资料」同一通道，chat-view 打开预览
    const codeJump = path_.find(
      (n): n is HTMLButtonElement =>
        n instanceof HTMLButtonElement && n.classList.contains("code-jump"),
    );
    if (codeJump) {
      e.stopPropagation();
      const url = codeJump.getAttribute("data-url");
      if (url) {
        // noopener+noreferrer：防新页面经 window.opener 反向操作、防泄露 referrer
        window.open(url, "_blank", "noopener,noreferrer");
        return;
      }
      this.dispatchEvent(
        new CustomEvent("reference-click", {
          detail: { path: codeJump.getAttribute("data-path") ?? "" },
          bubbles: true,
          composed: true,
        }),
      );
      return;
    }
    if (isCoarsePointer()) {
      const block = path_.find(
        (n): n is HTMLElement =>
          n instanceof HTMLElement &&
          (n.classList.contains("code-block") || n.classList.contains("inline-code")),
      );
      if (block) {
        const on = !block.classList.contains("show-copy");
        this.renderRoot
          .querySelectorAll(".code-block.show-copy, .inline-code.show-copy")
          .forEach((el) => el.classList.remove("show-copy"));
        block.classList.toggle("show-copy", on);
        return;
      }
      // 点在代码块之外：收掉所有代码块钮（气泡操作行的切换交给 _onClickBubble）
      this.renderRoot
        .querySelectorAll(".code-block.show-copy, .inline-code.show-copy")
        .forEach((el) => el.classList.remove("show-copy"));
    }
    const target = path_.find(
      (n): n is HTMLElement =>
        n instanceof HTMLElement && n.classList.contains("ref-link"),
    );
    if (!target) {
      this._onClickBubble(e);
      return;
    }
    e.preventDefault();
    const path = target.getAttribute("data-path") ?? "";
    this.dispatchEvent(
      new CustomEvent("reference-click", {
        detail: { path },
        bubbles: true,
        composed: true,
      }),
    );
  };

  /** 点击「重问」：把该用户问题内容冒泡给上层（chat-view 写入输入框）。
   *  带上 seq 锚点——chat-view 据此判定该消息是否为末条（末条则先删轮再回填）。 */
  private _emitReask = (e: Event): void => {
    e.stopPropagation();
    const content = this.message?.content ?? "";
    this.dispatchEvent(
      new CustomEvent("reask", {
        detail: { content, images: this.message?.images, seq: this.message?.seq },
        bubbles: true,
        composed: true,
      }),
    );
  };

  /** 点击「回退到这里」：冒泡锚点 seq + 消息内容（chat-view 弹确认框）。 */
  private _emitRewind = (e: Event): void => {
    e.stopPropagation();
    const seq = this.message?.seq;
    if (seq === undefined) return; // 无锚点（流式新建/老数据）不可回退
    this.dispatchEvent(
      new CustomEvent("rewind", {
        detail: { seq, content: this.message?.content ?? "", images: this.message?.images },
        bubbles: true,
        composed: true,
      }),
    );
  };

  /** 点击「删除这一轮」：冒泡锚点 seq（chat-view 弹确认框后删除整轮对话对）。 */
  private _emitDeleteTurn = (e: Event): void => {
    e.stopPropagation();
    const seq = this.message?.seq;
    if (seq === undefined) return; // 无锚点（流式新建/老数据）不可删轮
    this.dispatchEvent(
      new CustomEvent("delete-turn", {
        detail: { seq },
        bubbles: true,
        composed: true,
      }),
    );
  };

  /** 点击「导出到此为止」：冒泡锚点 seq（chat-view 走截断导出，只导
   *  这条 user 消息及之前的内容，避免整段会话导出后上下文过长）。 */
  private _emitExportUpto = (e: Event): void => {
    e.stopPropagation();
    const seq = this.message?.seq;
    if (seq === undefined) return; // 无锚点（流式新建/老数据）不可截断导出
    this.dispatchEvent(
      new CustomEvent("export-upto", {
        detail: { seq },
        bubbles: true,
        composed: true,
      }),
    );
  };

  /** 对话图片缩略图行（ADR-0034）：点击放大（dialog 原生弹层，ESC/点击关闭）。 */
  private _renderImages(images: { data: string; media_type: string }[]) {
    return html`<div class="chat-imgs">${images.map((img, i) => html`
      <img class="chat-img" src="data:${img.media_type};base64,${img.data}"
           alt="图片 ${i + 1}" loading="lazy"
           @click=${() => this._imgPreview = `data:${img.media_type};base64,${img.data}`} />`)}
    </div>`;
  }

  /** 点击「复制」：把 AI 回复原文写入剪贴板，图标短暂变 check 反馈；失败冒泡 toast。 */
  private _onCopy = async (e: Event): Promise<void> => {
    e.stopPropagation();
    const text = this.message?.content ?? "";
    if (!text) return;
    const ok = await copyText(text);
    if (ok) {
      this._copied = true;
      this._copiedFlash.flash();
    } else {
      this.dispatchEvent(
        new CustomEvent("copy-failed", { bubbles: true, composed: true }),
      );
    }
  };

  /** assistant: markdown 渲染；user: 纯文本（保留换行）；空内容显示思考占位 */
  private renderBubble(content: string) {
    if (content === "") {
      // 恢复态（P2 反馈）：无本地 SSE 流、5s 轮询接管——有思考流（trace
      // 快照带出，派活/断开续跑同样可见）时照常展示模型思考；没有流才
      // 退回后台续跑说明。
      const stream = this.message?.thinking;
      // 文案精简（2026-12-08）：占位行只留「模型 · 秒表 · token 数」，去掉
      // 「思考中 / 推理中 / 生成中 / 已生成约」等状态词——思考流滑窗、秒表
      // 走动与递增的 token 数已足够表达"在跑"，状态词只是重复信息。
      // 生成进度（2026-12-07）：后端按时间节流推 progress——长思考/长生成
      // （实测单次 7.7 万 token 耗时十几分钟）期间显示 token 数，
      // 否则界面近乎静止、误判为挂起。tokens 是估算值（增量字符数 ÷4）。
      const prog = this.message?.progress;
      // 口径（2026-12-08）：优先整回合累计（round_*，工具链多次调用之间不
      // 归零）；旧 runner 不携带时回退调用级 tokens / elapsed_sec，再退回本地
      // setInterval 计数。
      const elapsed = prog
        ? (prog.round_elapsed_sec ?? prog.elapsed_sec)
        : (this._elapsedTimer !== undefined ? this._elapsedSec : null);
      const tokens = prog ? (prog.round_tokens ?? prog.tokens) : null;
      // 模型名口径（2026-12-23）：优先 progress.model_label——本次调用**实际**
      // 模型的可见名（预设名；兜底切换 ADR-0061 后为候选 label），其次裸
      // model id；旧 runner 都不携带时回退 status.model_name（激活预设名）。
      const liveModelRaw = prog?.model_label || prog?.model || this.modelName || null;
      const depth = prog?.thinking_depth ?? this.thinkingDepth ?? null;
      const liveModel = liveModelRaw ? formatModelWithThinking(liveModelRaw, depth) : null;
      const prefixWithModel = stream
        ? (liveModel ?? "思考中")
        : this.recovering
          ? "正在后台继续生成（每 5 秒检查）"
          : (liveModel ?? "思考中");
      return html`
        <div class="thinking">${prefixWithModel}${stream ? "" : "..."}${elapsed !== null
          ? html`<span class="elapsed"> · ${formatElapsed(elapsed)}</span>`
          : null}${tokens !== null
          ? html`<span class="progress"> · ${formatTokens(tokens)} tokens</span>`
          : null}</div>
        ${stream
          ? html`<div class="thinking-stream"><span>${stream}</span></div>`
          : null}
      `;
    }
    if (this.role === "assistant") {
      const htmlstr = chatMarked.parse(content, { async: false }) as string;
      // sanitize 放在 linkifyReferences 之后兜底：清除 LLM 输出里的恶意 HTML，
      // 同时保留注入的 ref-link（class/data-*/href="#" 均在白名单内）
      const clean = sanitizeHtml(this.linkifyReferences(htmlstr));
      return html`<div class="md-body" .innerHTML=${clean}></div>`;
    }
    return content;
  }

  /** 把正文「## 参考资料」章节的路径列表项渲染为可点击 .ref-link。
   *  marked 把「数字. 路径」渲染为 <h2>参考资料</h2><ol><li>path</li></ol>；
   *  这里把章节内 <li> 的路径文本包成 <a class="ref-link" data-path>，点击由 _onClick 委托。
   *  仅处理该章节，不影响正文其它列表；路径合法性由后端 evaluate_round 校验。 */
  private linkifyReferences(html: string): string {
    // 匹配 <ol>（数字列表 1.）或 <ul>（破折号列表 -），兼容 AI 不同列表写法；
    // [^>]* 容忍 marked renderer 给标签加的属性（如 data-source-line）
    const sectionRe = /(<h2[^>]*>\s*参考资料\s*<\/h2>)\s*(<(?:ol|ul)[^>]*>[\s\S]*?<\/(?:ol|ul)>)/i;
    return html.replace(sectionRe, (_m, h2: string, list: string) => {
      const linkified = list.replace(/<li>([^<]+?)<\/li>/g, (_li: string, path: string) => {
        const p = path.trim();
        const attr = p.replace(/&/g, "&amp;").replace(/"/g, "&quot;");
        return `<li><a class="ref-link" data-path="${attr}" href="#">${p}</a></li>`;
      });
      return `${h2}${linkified}`;
    });
  }

  /** 复制按钮（user/assistant 两分支共用模板，AP-40 归一）。 */
  private _renderCopyBtn() {
    return html`<button class="copy" type="button" aria-label=${this._copied ? "已复制" : "复制"} title=${this._copied ? "已复制" : "复制"} @click=${this._onCopy}><doclens-icon name=${this._copied ? "check" : "copy"}></doclens-icon></button>`;
  }

  /** 前缀缓存失效徽标（仅当轮 SSE 标记，不落库——刷新后消失）。
   *  后端已不再产生 no_cache_field（GLM 实测误判后移除）；分支保留只为
   *  兼容旧后端发来的该 reason，文案如实说明。 */
  private _renderCacheMiss() {
    const cm = this.message?.cacheMiss;
    if (!cm) return null;
    // 徽标只写结论不写百分比（2026-12-08 用户决策）：命中率数字需要解释
    // （分母口径 / 残留命中 / 半命中形态），放徽标上反而让人追问「这百分比
    // 什么意思」。明细（命中/总输入/基线）留在 hover tip 供需要时查看。
    const tip =
      cm.reason === "no_cache_field"
        ? `本轮首次调用未收到缓存字段（cache_read=0）。上一轮末尾总输入 ${cm.baseline_input} tokens。`
        : `本轮首次调用命中 ${cm.cache_read} / ${cm.total_input} tokens，上一轮末尾总输入 ${cm.baseline_input} tokens——前缀缓存已冷，本轮输入按全价重算。`;
    return html`<div class="cache-miss" title=${tip}><doclens-icon name="zap-off"></doclens-icon>缓存未命中</div>`;
  }

  render() {
    if (!this.message) return null;
    const steps = this.message.tool_steps;
    // ask_user_question 的历史 step 渲染为折叠问答卡片（复用 ask-card 摘要态），
    // 不进 tool trace；check_background（后台命令轮询检查）频繁且无信息量，
    // 一并剔除不计数（过滤口径集中在 traceStepsOf，chat-stream 统计同源）
    const askStep = steps?.find((s) => s.name === "ask_user_question");
    const traceSteps = traceStepsOf(steps);
    // 派活卡（ADR-0068）：编排工具步骤聚合为归属锚点，不进通用 trace
    const assignmentCards = this.role === "assistant" ? assignmentCardsOf(steps) : [];
    const showTrace = this.role === "assistant" && traceSteps.length > 0;
    // user 气泡走紧凑模板：render() 模板的换行+缩进会被 white-space: pre-wrap
    // 原样渲染成多余空行（textContent 混入 "\n    "，一行消息被撑成 4 行）。
    // assistant 气泡内部是 .md-body 等 block 元素，缩进空白无视觉影响，保留可读缩进。
    if (this.role === "user") {
      // 锚点 = 该 user 消息的 seq：回退 / 导出到此为止都要求有锚点
      const hasAnchor = this.message.seq !== undefined;
      const canCopy = !!this.message.content;
      const ts = formatMsgTime(this.message.created_at);
      // 对话图片（ADR-0034）：缩略图行渲染在正文之上；点击全屏复用 dialog 原生弹层
      const imgs = this.message.images ?? [];
      return html`<div class="bubble">${imgs.length > 0 ? this._renderImages(imgs) : null}${this.renderBubble(this.message.content)}</div><div class="actions">${ts ? html`<span class="ts">${ts}</span>` : null}${canCopy
        ? this._renderCopyBtn()
        : null}<button class="reask" type="button" aria-label="重问" title="重问" @click=${this._emitReask}><doclens-icon name="rotate-ccw"></doclens-icon></button>${hasAnchor
        ? html`<button class="export" type="button" aria-label="导出到此为止" title="导出到此为止（只导出这条及之前的对话）" @click=${this._emitExportUpto}><doclens-icon name="download"></doclens-icon></button>`
        : null}${hasAnchor
        ? html`<button class="delete" type="button" aria-label="删除这一轮" title="删除这一轮（这条提问及其后的回答）" ?disabled=${this.rewindDisabled} @click=${this._emitDeleteTurn}><doclens-icon name="trash-2"></doclens-icon></button>`
        : null}${hasAnchor
        ? html`<button class="rewind" type="button" aria-label="回退到这里" title="回退到这里" ?disabled=${this.rewindDisabled} @click=${this._emitRewind}><doclens-icon name="history"></doclens-icon></button>`
        : null}</div>${this._renderPreviewDialog()}`;
    }
    const canCopy = !!this.message.content;
    const tsAi = formatMsgTime(this.message.created_at);
    return html`
      <div class="bubble">
        ${showTrace
          ? html`<chat-tool-trace .steps=${traceSteps}
                                 .thinking=${this.message?.thinking ?? ""}
                                 .expandOverride=${this.traceExpandOverride}
                                 .interjectPending=${this.interjectPending}
                                 .generating=${this.generating}></chat-tool-trace><div class="trace-sep"></div>`
          : null}
        ${askStep ? this._renderAskSummary(askStep) : null}
        ${assignmentCards.map((info) => html`<assignment-card .info=${info} ?stopping=${this.assignmentStopping.has(info.assignment_id)}></assignment-card>`)}
        ${this.renderBubble(this.message.content)}
        ${this._renderCacheMiss()}
      </div>
      ${canCopy || tsAi
        ? html`<div class="actions">${tsAi ? html`<span class="ts">${tsAi}</span>` : null}${canCopy
          ? this._renderCopyBtn()
          : null}</div>`
        : null}
      ${this._renderPreviewDialog()}
    `;
  }

  /** 对话图片全屏预览弹层（ADR-0034）。与消息内容并存而非替换整个 render：
   *  dialog 需 showModal() 进 top-layer 才有遮罩/置顶——只写 open 属性时它是
   *  普通内联元素，会在消息流里原位渲染（视口外不可见，气泡又已消失，
   *  2026-10-28 修复）。showModal 在 updated() 里做（渲染后才能拿到节点）。 */
  private _renderPreviewDialog() {
    if (!this._imgPreview) return null;
    return html`<dialog class="img-preview-dialog" @click=${() => (this._imgPreview = null)}
      @close=${() => (this._imgPreview = null)}>
      <img src=${this._imgPreview} alt="图片预览" />
    </dialog>`;
  }

  /** 历史 ask_user_question step → 折叠问答卡片（tool_result output 为 JSON 答案）。
   *  解析失败（老数据/超时形态）静默跳过——trace 已剔除该 step，避免空白。 */
  private _renderAskSummary(step: ToolStep) {
    if (!step.output) return null;
    try {
      const d = JSON.parse(step.output);
      const answers = Array.isArray(d?.answers) ? d.answers : null;
      if (!answers) return null;
      return html`<ask-card .resolvedAnswers=${answers}></ask-card><div class="trace-sep"></div>`;
    } catch {
      return null;
    }
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "chat-message": ChatMessageEl;
  }
}
