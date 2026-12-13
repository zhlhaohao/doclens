/** 派活卡（ADR-0068）：主会话时间线里的「派了谁、做什么、结果如何」。
 *
 * 数据来自同一条 AI 消息的编排工具步骤（assignmentCardsOf 聚合），历史回放
 * 零额外请求。进行中卡片由宿主（chat-view）轮询 getAssignment 更新；
 * 点击卡片跳转派活会话；「停止」走主会话级联停止的同一后端入口。
 * 颜色只用 tokens（与 review-card 同语义：达标 success / 未达标 warning /
 * 失败 danger）。
 */
import { LitElement, html, css } from "lit";
import { customElement, property } from "lit/decorators.js";
import { assignmentStatusOf, taskSummary, type AssignmentInfo } from "../utils/assignment-cards";
import "./icon";

@customElement("assignment-card")
export class AssignmentCard extends LitElement {
  static styles = css`
    :host { display: block; }
    .card {
      margin: var(--cortex-space-3) 0;
      padding: var(--cortex-space-3) var(--cortex-space-4);
      border: 1px solid var(--cortex-border-muted);
      border-left: 3px solid var(--cortex-text-caption);
      border-radius: var(--cortex-radius-lg);
      background: var(--cortex-surface);
      cursor: pointer;
      transition: border-color 0.15s;
    }
    .card:hover { border-color: var(--cortex-primary); }
    .card.passed { border-left-color: var(--cortex-success); }
    .card.uncond { border-left-color: var(--cortex-primary); }
    .card.warn { border-left-color: var(--cortex-warning); }
    .card.failed { border-left-color: var(--cortex-danger); }
    .card.running { border-left-color: var(--cortex-primary); }
    .head {
      display: flex; align-items: center; gap: var(--cortex-space-2);
      flex-wrap: wrap;
    }
    .head doclens-icon { font-size: 16px; color: var(--cortex-primary); }
    .title { font-size: var(--cortex-fs-sm); font-weight: 600; color: var(--cortex-text); }
    .rid {
      font-size: var(--cortex-fs-xs); color: var(--cortex-text-subtle);
      font-family: var(--cortex-font-mono, ui-monospace, monospace);
    }
    .st {
      margin-left: auto;
      font-size: var(--cortex-fs-xs); font-weight: 600; padding: 2px 8px;
      border-radius: var(--cortex-radius-pill);
      background: var(--cortex-surface-muted); color: var(--cortex-text-muted);
    }
    .st.passed { color: var(--cortex-success-ink); }
    .st.uncond { background: var(--cortex-primary-soft); color: var(--cortex-primary); }
    .st.warn { color: var(--cortex-warning); }
    .st.failed { background: var(--cortex-danger-soft); color: var(--cortex-danger); }
    .st.running { color: var(--cortex-primary); }
    .task {
      margin: var(--cortex-space-2) 0 0 0;
      font-size: var(--cortex-fs-xs); color: var(--cortex-text-muted);
      line-height: 1.6;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .foot {
      margin-top: var(--cortex-space-2);
      display: flex; align-items: center; gap: var(--cortex-space-2);
      font-size: var(--cortex-fs-xs); color: var(--cortex-text-subtle);
    }
    .jump { display: inline-flex; align-items: center; gap: 4px; }
    .stop {
      margin-left: auto;
      display: inline-flex; align-items: center; gap: 4px;
      border: 1px solid var(--cortex-border); border-radius: var(--cortex-radius-sm);
      background: transparent; color: var(--cortex-text-muted);
      font-size: var(--cortex-fs-xs); padding: 2px 10px; cursor: pointer;
      font-family: var(--cortex-font); line-height: 1.4;
    }
    .stop:hover { color: var(--cortex-danger); border-color: var(--cortex-danger); }
    .stop:disabled { color: var(--cortex-text-subtle); cursor: default; opacity: 0.6; }
    .stop:disabled:hover { border-color: var(--cortex-border); color: var(--cortex-text-subtle); }
  `;

  @property({ attribute: false }) info!: AssignmentInfo;
  /** 停止请求在途（宿主置位；卡内禁用按钮防重复点击）。 */
  @property({ type: Boolean }) stopping = false;

  private _open(): void {
    this.dispatchEvent(new CustomEvent("assignment-open", {
      detail: { assignmentId: this.info.assignment_id },
      bubbles: true, composed: true,
    }));
  }

  private _stop(e: Event): void {
    e.stopPropagation();
    this.dispatchEvent(new CustomEvent("assignment-stop", {
      detail: { assignmentId: this.info.assignment_id },
      bubbles: true, composed: true,
    }));
  }

  render() {
    const info = this.info;
    if (!info) return null;
    const st = assignmentStatusOf(info);
    const running = !info.outcome;
    const summary = taskSummary(info.task);
    return html`
      <div class="card ${st.cls}" role="button" tabindex="0"
           title="查看派活会话"
           @click=${this._open}
           @keydown=${(e: KeyboardEvent) => {
             if (e.key === "Enter" || e.key === " ") {
               e.preventDefault();
               this._open();
             }
           }}>
        <div class="head">
          <doclens-icon name="user-round"></doclens-icon>
          <span class="title">${info.employee_name ?? "数字员工"}</span>
          ${info.request_id ? html`<span class="rid">${info.request_id}</span>` : null}
          <span class="st ${st.cls}">${st.text}</span>
        </div>
        ${summary ? html`<p class="task" title=${info.task ?? ""}>${summary}</p>` : null}
        ${info.acceptance_criteria ? html`<p class="task" style="white-space:normal;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical" title=${info.acceptance_criteria}>验收：${info.acceptance_criteria}</p>` : null}
        <div class="foot">
          <span class="jump"><doclens-icon name="arrow-right"></doclens-icon>查看派活会话</span>
          ${running
            ? html`<button class="stop" type="button" ?disabled=${this.stopping || info.stopped === true}
                    @click=${this._stop}>
                <doclens-icon name="square"></doclens-icon>${info.stopped ? "停止中…" : "停止"}
              </button>`
            : null}
        </div>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap { "assignment-card": AssignmentCard; }
}
