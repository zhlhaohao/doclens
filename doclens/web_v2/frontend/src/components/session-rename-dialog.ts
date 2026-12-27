import { html, css } from "lit";
import { customElement, property } from "lit/decorators.js";
import { InputDialogBase, type ValidationResult } from "./input-dialog-base";

/** 会话标题改名对话框（2026-09-17）。
 *  外壳复用 input-dialog-base（AP-28 归一），校验规则与文件名不同：标题是
 *  自由文本（可含任意字符），仅要求非空 + 有变化；长度上限 1000 与后端
 *  SESSION_TITLE_MAX 对齐。 */
@customElement("session-rename-dialog")
export class SessionRenameDialog extends InputDialogBase {
  static styles = [
    ...InputDialogBase.styles,
    css`
      /* 三个按钮保持同一行：清空 / 取消 / 重命名，移动端不竖排。 */
      @media (max-width: 1023px) {
        .actions { flex-direction: row; }
        .actions button { width: auto; flex: 1; }
      }
    `,
  ];

  protected get submitLabel(): string { return "重命名"; }
  protected get maxlength(): number { return 1000; }

  @property({ type: String }) currentTitle = "";

  protected get inputLabel(): unknown {
    return html`会话标题`;
  }

  protected get prefill(): string {
    return this.currentTitle;
  }

  protected validate(v: string): ValidationResult {
    if (!v.trim()) return "标题不能为空";
    // 「未变化」是尚未修改的中性状态，不是错误——降为 hint 级
    // （灰字提示，不红框；AP-28 视觉改版 2026-11-17）。
    if (v === this.currentTitle) {
      return { message: "标题未变化", level: "hint" };
    }
    return "";
  }

  protected submitDetail(v: string): Record<string, unknown> {
    return { title: v.trim() };
  }

  protected renderExtraAction(): unknown {
    return html`<button class="plain" @click=${this._clearInput}>清空</button>`;
  }

  /** 只清空标题输入框，不删除会话；用户可随后输入新标题。 */
  private _clearInput() {
    this._value = "";
    this._touched = true;
    this._err = "标题不能为空";
    this._errLevel = "error";
    this.renderRoot.querySelector("input")?.focus();
  }
}

declare global {
  interface HTMLElementTagNameMap { "session-rename-dialog": SessionRenameDialog; }
}
