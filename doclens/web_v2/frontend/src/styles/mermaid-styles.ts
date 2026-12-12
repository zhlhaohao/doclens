/** mermaid 围栏块公共样式（AI 气泡 chat-message / 文档预览 md-viewer 共用）。
 *
 *  mermaid 渲染 2026-12-07 先接在 AI 气泡，2026-12-12 接入文档预览（md-viewer）。
 *  shadow DOM 下各组件须自带一份样式——公共块保证两处观感一致；依赖宿主
 *  提供 `.md-body` 包裹层（两处都有）。渲染本体见 utils/mermaid-diagram.ts。
 *
 *  占位期显示源码（等宽小字），渲染后换成 svg。
 *  2026-12-07 用户反馈「字体太大无法看全」：mermaid 默认在宽画布上按 16px
 *  字号排版再整体等比缩放，手机气泡（~300px）上字相对气泡巨大、图被撑到
 *  极高。现改为 useMaxWidth:false + 离屏容器传真实宽度重排（见
 *  mermaid-diagram.ts），字号降到 13px；故这里放开 max-height——图已按容器
 *  折行，纵向滚动反而遮住内容。svg 仍保留 max-width:100% 兜底防溢出
 *  （预览栏拖窄时随容器等比缩小）。
 *
 *  `--md-font-scale` 是 md-viewer 的正文字号缩放系数（移动端 More 菜单）；
 *  源码占位文本跟随缩放，未定义该变量的宿主（chat-message）回落 1。 */
import { css } from "lit";

export const mermaidBlockStyles = css`
  .md-body .mermaid-block {
    margin: 8px 0;
    padding: 6px;
    border-radius: var(--cortex-radius-md);
    background: var(--cortex-surface-muted);
    border: 1px solid var(--cortex-border-muted);
    text-align: center;
    overflow-x: auto;
  }
  .md-body .mermaid-block svg {
    max-width: 100%;
    height: auto;
    display: block;
    margin: 0 auto;
    font-size: 13px;
  }
  /* specificity (0,3,0)：压过组件自带的 :host pre / .md-body pre 代码块样式
     （md-viewer 的 :host pre 带 padding/border/mono 字号），源码以裸文本呈现 */
  .md-body .mermaid-block .mermaid-src {
    margin: 0;
    padding: 0;
    background: transparent;
    border: none;
    text-align: left;
    font-size: calc(var(--cortex-fs-xs) * var(--md-font-scale, 1));
    color: var(--cortex-text-muted);
  }
  .md-body .mermaid-block.mermaid-error {
    border-color: var(--cortex-danger);
  }
`;
