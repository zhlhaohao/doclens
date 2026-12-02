import { html, css } from "lit";
import { customElement, property } from "lit/decorators.js";
import { ConfirmDialogBase } from "./confirm-dialog-base";

/** 标题截断长度（确认框预览用，与 turn-delete 锚点摘录同口径）。 */
const TITLE_EXCERPT_LEN = 160;

/**
 * <session-delete-dialog> —— 删除会话确认框（2026-12-02）。
 *
 * 从历史列表（chat / search）删除单个会话。后端 DELETE /sessions/{id}
 * 会先停掉在跑的 agent 再删行，并级联清理 AI 临时工作区、门禁授权账本、
 * 改前备份；加星会话受保护（409），前端已对加星行禁用入口，此处不再
 * 分支。确认后冒泡 session-delete-confirm；取消/ESC 冒泡 cancel。
 * 外壳走 ConfirmDialogBase（AP-4）；提交中状态由宿主回传 submitting prop
 * （同 turn-delete，AP-36 单一真相源）。
 */
@customElement("session-delete-dialog")
export class SessionDeleteDialog extends ConfirmDialogBase {
  static styles = [
    ...ConfirmDialogBase.styles,
    css`
      h2 {
        display: flex;
        align-items: center;
        gap: 8px;
        margin: 0 0 var(--cortex-space-3);
        font-size: var(--cortex-fs-lg);
      }
      h2 doclens-icon { color: var(--cortex-danger); }
      .anchor { max-height: 6em; overflow: hidden; }
      .warn doclens-icon { color: var(--cortex-danger); flex: none; }
    `,
  ];

  /** 待删除会话标题（确认框预览） */
  @property() sessionTitle = "";
  /** 会话类型（chat 显示消息数；search 只是关键词记录，不显示） */
  @property() sessionType: "search" | "chat" = "chat";
  /** 消息条数（仅 chat） */
  @property({ type: Number }) messageCount = 0;
  /** 提交中（宿主回传；失败时回填 errorMessage） */
  @property() submitting = false;
  @property() errorMessage = "";

  protected get isSubmitting(): boolean { return this.submitting; }
  protected get submitError(): string { return this.errorMessage; }

  protected get dialogTitle(): unknown {
    return html`<doclens-icon name="trash-2"></doclens-icon>删除会话`;
  }
  protected get confirmLabel(): string { return "删除"; }
  protected get danger(): boolean { return true; }

  protected renderBody() {
    const excerpt = this.sessionTitle.slice(0, TITLE_EXCERPT_LEN) || "（无标题）";
    return html`
      <div class="anchor">${excerpt}</div>
      <div class="detail">
        ${this.sessionType === "chat"
          ? html`将删除该会话及其全部 ${this.messageCount} 条消息。`
          : html`将删除该条搜索历史。`}
      </div>
      <div class="warn"><doclens-icon name="alert-triangle"></doclens-icon>
        <span>删除<b>不可撤销</b>；会话期间已产生的文件改动不会回退。</span>
      </div>
    `;
  }

  protected confirm(): void {
    if (this.submitting) return;
    this.dispatchEvent(
      new CustomEvent("session-delete-confirm", {
        bubbles: true, composed: true,
      }),
    );
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "session-delete-dialog": SessionDeleteDialog;
  }
}
