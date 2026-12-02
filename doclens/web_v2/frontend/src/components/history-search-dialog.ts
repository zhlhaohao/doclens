/** 历史会话搜索对话框（ADR-0062）：关键字输入 + 范围 select + 确定/取消。
 *
 *  外壳走 <c-dialog> 公共件（宿主在 chat-dialogs.ts 的 renderHistorySearchDialog），
 *  本组件只渲染表单体。不走 InputDialogBase——那个基类是单输入框形态，
 *  这里多一个范围 select。形态（input/select/按钮）走公共样式块。
 *
 *  事件：submit（detail { q, scope }）/ cancel，均冒泡+穿透。确定时 trim 后
 *  为空不派发（主按钮禁用）；Enter 等同确定。
 */
import { LitElement, html, css } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { buttonBaseStyles, buttonRowStyles } from "../styles/button-styles";
import { formStyles } from "../styles/form-styles";
import type { SessionSearchScope } from "../api/sessions";

@customElement("history-search-dialog")
export class HistorySearchDialog extends LitElement {
  static styles = [buttonBaseStyles, buttonRowStyles, formStyles, css`
    :host { display: block; min-width: 360px; }
    .row { margin-bottom: var(--cortex-space-4); }
    label {
      display: block; font-size: var(--cortex-fs-sm);
      color: var(--cortex-text-muted); margin-bottom: var(--cortex-space-2);
    }
    input {
      width: 100%;
      padding: var(--cortex-space-2) var(--cortex-space-3);
      font-size: var(--cortex-fs-base);
      border: 1px solid var(--cortex-border);
      border-radius: var(--cortex-radius-md);
      background: var(--cortex-surface);
      color: var(--cortex-text);
      font-family: inherit;
    }
    input:focus {
      outline: none;
      border-color: var(--cortex-primary);
      box-shadow: var(--cortex-focus-ring);
    }
    select {
      padding: var(--cortex-space-2) var(--cortex-space-3);
      font-size: var(--cortex-fs-sm);
      background: var(--cortex-surface);
      color: var(--cortex-text);
      font-family: inherit;
    }
    .scope-hint {
      margin-top: var(--cortex-space-2);
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-subtle);
    }
    .actions { margin-top: 0; }
    button.primary:disabled {
      background: transparent;
      border: 1px solid var(--cortex-border);
      color: var(--cortex-text-muted);
      opacity: 1;
      cursor: not-allowed;
    }
    @media (max-width: 1023px) {
      :host { min-width: 0; max-width: 100%; }
      input { font-size: 16px; padding: 10px; }
    }
  `];

  /** 预填关键字（搜索态下重开 = 上次的关键字）。 */
  @property() prefillQ = "";
  /** 预填范围（持久化偏好）。 */
  @property() prefillScope: SessionSearchScope = "text";

  @state() private _q = "";
  @state() private _scope: SessionSearchScope = "text";

  connectedCallback() {
    super.connectedCallback();
    this._q = this.prefillQ;
    this._scope = this.prefillScope;
  }

  private _submit() {
    const q = this._q.trim();
    if (!q) return;
    this.dispatchEvent(new CustomEvent("submit", {
      detail: { q, scope: this._scope },
      bubbles: true, composed: true,
    }));
  }

  private _cancel() {
    this.dispatchEvent(new CustomEvent("cancel", { bubbles: true, composed: true }));
  }

  render() {
    const invalid = !this._q.trim();
    return html`
      <div class="row">
        <label>关键字</label>
        <input
          autofocus
          .value=${this._q}
          placeholder="整串子串匹配，不区分大小写"
          @input=${(e: Event) => { this._q = (e.target as HTMLInputElement).value; }}
          @keydown=${(e: KeyboardEvent) => e.key === "Enter" && this._submit()}
        />
      </div>
      <div class="row">
        <label>搜索范围</label>
        <select .value=${this._scope} @change=${(e: Event) => { this._scope = (e.target as HTMLSelectElement).value as SessionSearchScope; }}>
          <option value="text">仅对话正文（用户提问 + AI 回答）</option>
          <option value="all">全部内容（含工具调用与工具返回）</option>
        </select>
        <div class="scope-hint">${this._scope === "text"
          ? "工具往返不参与匹配，结果更贴近「那次对话」。"
          : "工具输出噪音大（一条 grep 结果可命中几十个会话），按需使用。"}</div>
      </div>
      <div class="actions">
        <button class="plain" @click=${this._cancel}>取消</button>
        <button class="primary" ?disabled=${invalid} @click=${this._submit}>确定</button>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "history-search-dialog": HistorySearchDialog;
  }
}
