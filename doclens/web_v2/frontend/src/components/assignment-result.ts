/** 派活结局卡（数字员工，ADR-0070）：会话末尾的「任务完成了吗 / 产物在哪」。
 *
 * 评审卡只回答「这一轮评得怎样」；结局卡回答用户真正关心的三件事：
 * 1. 派活结束了吗、什么结局、最终分数、跑了几轮、烧了多少 token；
 * 2. 产物目录在哪；
 * 3. 员工申报了哪些交付物——点一下在预览栏打开（复用 reference-click）。
 *
 * 数据全部来自会话条目（assignment_start / delivery / assignment_end），历史回放零请求。
 * 结局颜色只用 tokens：达标 → success；未达标 → warning；异常 → danger。
 * 进行中（无 end 条目）不渲染此卡——顶部员工条已有「派活进行中」。
 */
import { LitElement, html, css } from "lit";
import { customElement, property } from "lit/decorators.js";
import type { AssignmentEndEvent } from "../api/employees";
import "../components/icon";

export interface AssignmentResultData {
  end: AssignmentEndEvent;
  employeeName: string;
  artifactDir: string;
  /** 最后一次交付申报（未申报 → null）；路径相对知识库工作目录 */
  delivery: {
    summary: string;
    deliverables: { path: string; kind?: string; description?: string; exists: boolean }[];
    modified_files?: { path: string; exists: boolean }[];
  } | null;
}

const OUTCOME_LABEL: Record<string, string> = {
  passed: "已达标",
  exhausted: "轮数耗尽 · 未达标",
  review_failed: "评审失败 · 已终止",
  stopped: "已停止",
  interrupted: "已中断",
  budget_exhausted: "预算耗尽 · 未达标",
};

function fmtTokens(n: number | null | undefined): string {
  if (!n) return "";
  return n >= 10_000 ? `${(n / 10_000).toFixed(n >= 100_000 ? 0 : 1)} 万` : n.toLocaleString();
}

const IMG_EXT = /\.(png|jpe?g|webp|gif|bmp|svg)([?#].*)?$/i;

/** 产物图片 → 缩略图 URL（与 marked-math 的 kbImageUrl 同源：/api/preview/raw?path=）。 */
function thumbUrl(path: string): string | null {
  let p = (path || "").trim().replace(/\\/g, "/");
  if (!p || !IMG_EXT.test(p)) return null;
  if (/^[a-z]:/i.test(p)) p = p.slice(2);
  if (/^[a-z][a-z0-9+.-]*:/i.test(p)) return null;
  const rel = p.split(/[?#]/)[0].split("/").filter((s) => s !== "" && s !== ".").map(encodeURIComponent).join("/");
  if (!rel || rel.split("/").includes("..")) return null;
  return `/api/preview/raw?path=${rel}`;
}

function baseName(path: string): string {
  const parts = path.replace(/\\/g, "/").split("/");
  return parts[parts.length - 1] || path;
}

@customElement("assignment-result")
export class AssignmentResult extends LitElement {
  static styles = css`
    :host { display: block; }
    .card {
      margin: var(--cortex-space-3) 0;
      padding: var(--cortex-space-4) var(--cortex-space-5);
      border: 1px solid var(--cortex-border-muted);
      border-left: 3px solid var(--cortex-text-caption);
      border-radius: var(--cortex-radius-lg);
      background: var(--cortex-surface);
    }
    .card.passed { border-left-color: var(--cortex-success); }
    .card.unmet { border-left-color: var(--cortex-warning); }
    .card.error { border-left-color: var(--cortex-danger); }
    .card.unconditional { border-left-color: var(--cortex-primary); }
    .head { display: flex; align-items: center; gap: var(--cortex-space-3); flex-wrap: wrap; }
    .head doclens-icon { font-size: 18px; }
    .passed .head doclens-icon { color: var(--cortex-success); }
    .unmet .head doclens-icon { color: var(--cortex-warning); }
    .error .head doclens-icon { color: var(--cortex-danger); }
    .unconditional .head doclens-icon { color: var(--cortex-primary); }
    .title { font-size: var(--cortex-fs-sm); font-weight: 600; color: var(--cortex-text); }
    .verdict {
      font-size: var(--cortex-fs-xs); font-weight: 600; padding: 2px 8px;
      border-radius: var(--cortex-radius-pill);
    }
    .passed .verdict { background: var(--cortex-surface-muted); color: var(--cortex-success-ink); }
    .unmet .verdict { background: var(--cortex-surface-muted); color: var(--cortex-warning); }
    .error .verdict { background: var(--cortex-danger-soft); color: var(--cortex-danger); }
    .unconditional .verdict { background: var(--cortex-primary-soft); color: var(--cortex-primary); }
    .meta { margin-left: auto; font-size: var(--cortex-fs-xs); color: var(--cortex-text-subtle); }
    .hint { margin: var(--cortex-space-2) 0 0 0; font-size: var(--cortex-fs-xs); color: var(--cortex-text-subtle); }
    .section {
      margin-top: var(--cortex-space-3); padding-top: var(--cortex-space-3);
      border-top: 1px dashed var(--cortex-border-muted);
    }
    .section-title {
      display: flex; align-items: center; gap: 6px;
      font-size: var(--cortex-fs-xs); font-weight: 600; color: var(--cortex-text-subtle);
      margin-bottom: var(--cortex-space-2);
    }
    .section-title doclens-icon { font-size: 13px; }
    .dir {
      display: flex; align-items: center; gap: 6px;
      font-family: var(--cortex-font-mono); font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-muted); overflow-wrap: anywhere; line-height: 1.5;
    }
    ul { margin: 0; padding-left: 0; list-style: none; }
    li { display: flex; align-items: flex-start; gap: 6px; margin: 3px 0; font-size: var(--cortex-fs-xs); line-height: 1.5; }
    li doclens-icon { font-size: 13px; flex-shrink: 0; margin-top: 3px; color: var(--cortex-text-subtle); }
    li .file { color: var(--cortex-accent-link, var(--cortex-text)); font-family: var(--cortex-font-mono); overflow-wrap: anywhere; cursor: pointer; background: none; border: 0; padding: 0; text-align: left; }
    li .file:hover, li .file:focus-visible { text-decoration: underline; }
    li .file.missing { color: var(--cortex-text-subtle); cursor: default; text-decoration: line-through; }
    li .desc { color: var(--cortex-text-subtle); overflow-wrap: anywhere; }
    .thumbs { display: flex; flex-wrap: wrap; gap: var(--cortex-space-2); margin: var(--cortex-space-2) 0 0 0; }
    .thumb {
      width: 120px; height: 80px; border-radius: var(--cortex-radius-md); overflow: hidden;
      border: 1px solid var(--cortex-border-muted); background: var(--cortex-surface-muted);
      cursor: zoom-in; padding: 0; display: block; position: relative;
    }
    .thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .thumb:hover, .thumb:focus-visible { border-color: var(--cortex-text-subtle); }
    .thumb .cap {
      position: absolute; left: 0; right: 0; bottom: 0; padding: 1px 4px;
      font-size: 10px; color: var(--cortex-text); background: var(--cortex-surface);
      border-top: 1px solid var(--cortex-border-muted);
      white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    }
    .summary { margin: 0 0 var(--cortex-space-2) 0; font-size: var(--cortex-fs-sm); color: var(--cortex-text); line-height: 1.6; }
  `;

  @property({ attribute: false }) data!: AssignmentResultData;

  private _open(path: string) {
    this.dispatchEvent(new CustomEvent("reference-click", {
      detail: { path }, bubbles: true, composed: true,
    }));
  }

  render() {
    const d = this.data;
    const e = d.end;
    const outcome = e.outcome ?? "interrupted";
    // 免检通过（ADR-0134）：passed 不代表分数过阈值——用中性色，不用「达标」的成功色
    const unconditional = Boolean(e.unconditional);
    const cls = unconditional ? "unconditional"
      : outcome === "passed" ? "passed"
      : outcome === "exhausted" || outcome === "budget_exhausted" ? "unmet" : "error";
    const icon = unconditional ? "badge-alert"
      : outcome === "passed" ? "badge-check"
      : outcome === "stopped" || outcome === "interrupted" ? "circle-x" : "alert-triangle";
    const label = unconditional ? "免检通过 · 评审未设门槛" : (OUTCOME_LABEL[outcome] ?? outcome);
    const score = e.score !== null && e.score !== undefined ? `${e.score} 分` : "—";
    const tokens = fmtTokens(e.tokens_spent);
    const deliverables = d.delivery?.deliverables ?? [];
    // 先评后做：员工会把同一文件同时填进 deliverables 与 modified_files，去重
    const dpaths = new Set(deliverables.map((f) => f.path));
    const modified = (d.delivery?.modified_files ?? []).filter((f) => !dpaths.has(f.path));
    const hasDocs = deliverables.length > 0 || modified.length > 0;
    const summary = d.delivery?.summary ?? "";
    const summaryShort = summary.length > 160 ? summary.slice(0, 160).trimEnd() + "…" : summary;
    return html`
      <div class="card ${cls}">
        <div class="head">
          <doclens-icon name=${icon}></doclens-icon>
          <span class="title">派活结束 · ${d.employeeName}</span>
          <span class="verdict">${label}</span>
          <span class="meta">最终 ${score} · ${e.iterations} 轮${tokens ? ` · ${tokens} token` : ""}</span>
        </div>
        ${outcome === "passed" && !unconditional
          ? html`<p class="hint">会话已归还为普通对话，可以继续发消息；评审不再自动触发。</p>`
          : unconditional
            ? html`<p class="hint"><strong>这次没有设通过门槛</strong>：评审照常打分并列问题，但不据此返工。
                ${e.review_issues?.length
                  ? html`评审指出 ${e.review_issues.length} 个问题——${e.review_issues.slice(0, 3).map((i) => html`「${i}」`)}${e.review_issues.length > 3 ? " 等" : ""}。`
                  : html`评审未列出必须修正的问题。`}
                ${e.review_summary ? html`<span title=${e.review_summary}> ${e.review_summary.length > 120 ? e.review_summary.slice(0, 120) + "…" : e.review_summary}</span>` : null}
                请自行判断是否接收。</p>`
            : outcome === "exhausted" || outcome === "budget_exhausted"
              ? html`<p class="hint">以下材料是<strong>未达标交付</strong>，可参考但不是合格产物；要再试请重新派活。</p>`
              : outcome === "review_failed"
                ? html`<p class="hint">评审回合未正常提交结果，派活终止；已落盘的产物保留，可手动续聊或重新派活。</p>`
                : html`<p class="hint">已落盘的产物保留；要继续请重新派活或手动续聊。</p>`}
        <div class="section">
          <div class="section-title"><doclens-icon name="folder"></doclens-icon>产物目录</div>
          <div class="dir">${d.artifactDir}</div>
        </div>
        ${summaryShort ? html`<p class="summary" style="margin-top:var(--cortex-space-3)" title=${summary}>${summaryShort}</p>` : null}
        ${hasDocs ? html`
          <div class="section">
            <div class="section-title"><doclens-icon name="file"></doclens-icon>${modified.length && !deliverables.length ? "修改的文件" : "交付物"}（点击打开）</div>
            ${(() => {
              const imgs = deliverables.filter((f) => f.exists && thumbUrl(f.path));
              const docs = deliverables.filter((f) => !(f.exists && thumbUrl(f.path)));
              return html`
                ${docs.length ? html`<ul>
                  ${docs.map((f) => html`
                  <li>
                    <doclens-icon name=${f.exists ? "file" : "file-x"}></doclens-icon>
                    ${f.exists
                      ? html`<button class="file" type="button" @click=${() => this._open(f.path)}>${f.path}</button>`
                      : html`<span class="file missing">${f.path}</span>`}
                    ${f.kind ? html`<span class="desc">${f.kind}</span>` : null}
                    ${f.description ? html`<span class="desc">${f.description}</span>` : null}
                  </li>`)}
                </ul>` : null}
                ${imgs.length ? html`
                <div class="thumbs">
                  ${imgs.map((f) => html`
                    <button class="thumb" type="button" title=${f.description || f.path}
                            @click=${() => this._open(f.path)}>
                      <img src=${thumbUrl(f.path) ?? ""} alt=${f.description || baseName(f.path)} loading="lazy" />
                      <span class="cap">${baseName(f.path)}</span>
                    </button>`)}
                </div>` : null}
                ${modified.length ? html`<ul style="margin-top:${imgs.length || docs.length ? "var(--cortex-space-2)" : 0}">
                  ${modified.map((f) => html`
                  <li>
                    <doclens-icon name=${f.exists ? "file" : "file-x"}></doclens-icon>
                    ${f.exists
                      ? html`<button class="file" type="button" @click=${() => this._open(f.path)}>${f.path}</button>`
                      : html`<span class="file missing">${f.path}</span>`}
                  </li>`)}
                </ul>` : null}
              `;
            })()}
          </div>`
          : html`<p class="hint" style="margin-top:var(--cortex-space-3)">员工未申报交付物；产物目录里可能有文件，请自行查看。</p>`}
      </div>`;
  }
}

declare global {
  interface HTMLElementTagNameMap { "assignment-result": AssignmentResult; }
}
