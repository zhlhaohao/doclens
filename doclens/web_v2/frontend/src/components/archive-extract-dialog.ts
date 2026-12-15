/**
 * archive-extract-dialog — 压缩包解压确认框（ADR-0137）。
 *
 * 与 delete-dialog 同构：先调 scan 拉数字（文件数 / 解压后大小 / 跳过分类 /
 * 落点目录名），用户看过后点「解压」才调 extract。
 *
 * 事件：
 *   - `done`    {detail: {targetDir, deletedArchive}}  解压成功（宿主刷新目录 + toast）
 *   - `cancel`  用户取消 / scan 拒绝后关闭
 *
 * scan 被拒（超限 / 路径穿越 / 非压缩包 / 空包）：不出现解压按钮，只显示
 * 原因 + 「压缩包已保留」+ 确定（cancel 语义）。
 * extract 失败（TARGET_CHANGED / EXTRACT_ABORTED / ARCHIVE_TOO_LARGE）：
 * 原地显示服务端 detail（含「已解出 N 个、压缩包已保留」），给「关闭」。
 */
import { LitElement, html, css } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { filesApi, type ArchiveScanResponse } from "../api/files";
import { ApiError } from "../api/client";
import { formatBytes } from "../utils/format";
import { buttonBaseStyles, buttonRowStyles } from "../styles/button-styles";
import { confirmStyles } from "../styles/confirm-styles";

type Phase = "scanning" | "confirming" | "extracting" | "rejected" | "failed";

@customElement("archive-extract-dialog")
export class ArchiveExtractDialog extends LitElement {
  static styles = [buttonBaseStyles, buttonRowStyles, confirmStyles, css`
    :host { display: block; min-width: 360px; }
    h3 {
      margin: 0 0 var(--cortex-space-3) 0;
      font-size: var(--cortex-fs-md);
      word-break: break-all;
      font-weight: 600;
      letter-spacing: -0.01em;
      color: var(--cortex-text);
    }
    .stats {
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text-muted);
      font-family: var(--cortex-font-mono);
      line-height: 1.6;
    }
    .stats ul { list-style: none; padding: 0; margin: var(--cortex-space-2) 0; }
    .stats li { padding: 2px 0; }
    .stats .target { color: var(--cortex-text); }
    label.opt {
      display: flex; gap: var(--cortex-space-2); align-items: center;
      padding: var(--cortex-space-2) 0;
      font-size: var(--cortex-fs-sm);
    }
    .spinner { color: var(--cortex-text-muted); padding: var(--cortex-space-4); text-align: center; }
    .detail { font-size: var(--cortex-fs-sm); line-height: 1.5; word-break: break-all; }
    @media (max-width: 1023px) {
      :host { min-width: 0; max-width: 100%; }
    }
  `];

  /** 压缩包相对路径（POSIX）。 */
  @property() path = "";
  /** 压缩包文件名（标题展示用）。 */
  @property() name = "";

  @state() private _phase: Phase = "scanning";
  @state() private _scan: ArchiveScanResponse | null = null;
  @state() private _error = "";
  @state() private _deleteArchive = false;

  connectedCallback() {
    super.connectedCallback();
    void this._load();
  }

  private async _load() {
    this._phase = "scanning";
    try {
      this._scan = await filesApi.scanArchive(this.path);
      this._phase = "confirming";
    } catch (e) {
      this._error = e instanceof Error ? e.message : "预解压失败";
      this._phase = "rejected";
    }
  }

  private _cancel() {
    this.dispatchEvent(new CustomEvent("cancel", { bubbles: true, composed: true }));
  }

  private async _extract() {
    if (!this._scan) return;
    this._phase = "extracting";
    try {
      const res = await filesApi.extractArchive(this.path, this._scan.target_dir, this._deleteArchive);
      this.dispatchEvent(new CustomEvent("done", {
        detail: { targetDir: res.target_dir, extracted: res.extracted, deletedArchive: res.deleted_archive },
        bubbles: true, composed: true,
      }));
    } catch (e) {
      this._error = e instanceof ApiError ? (e.message || e.code) : (e instanceof Error ? e.message : "解压失败");
      this._phase = "failed";
    }
  }

  render() {
    const title = this.name || this.path.split("/").pop() || this.path;
    if (this._phase === "scanning") {
      return html`<div class="spinner">预解压中…</div>`;
    }
    if (this._phase === "rejected") {
      return html`
        <h3>无法解压 ${title}</h3>
        <div class="warn"><doclens-icon name="alert-triangle"></doclens-icon> ${this._error}</div>
        <div class="detail">压缩包已保留，未解压。</div>
        <div class="actions">
          <button class="plain" @click=${this._cancel}>确定</button>
        </div>
      `;
    }
    if (this._phase === "failed") {
      return html`
        <h3>解压 ${title} 失败</h3>
        <div class="warn danger"><doclens-icon name="alert-triangle"></doclens-icon> ${this._error}</div>
        <div class="actions">
          <button class="plain" @click=${this._cancel}>关闭</button>
        </div>
      `;
    }
    const s = this._scan!;
    const skipped = s.skipped_illegal + s.skipped_symlink;
    return html`
      <h3>解压 ${title}？</h3>
      <div class="stats">
        解压后：
        <ul>
          <li>• ${s.file_count} 个文件</li>
          <li>• 总计 ${formatBytes(s.total_bytes)}</li>
          ${skipped > 0 ? html`<li>• 跳过 ${skipped} 个（文件名非法 ${s.skipped_illegal}，符号链接 ${s.skipped_symlink}）</li>` : ""}
        </ul>
        落点：<span class="target">${s.target_dir}/</span>
      </div>
      <label class="opt">
        <input
          type="checkbox"
          .checked=${this._deleteArchive}
          @change=${(e: Event) => this._deleteArchive = (e.target as HTMLInputElement).checked}
        />
        解压成功后删除压缩包
      </label>
      <div class="actions">
        <button class="plain" @click=${this._cancel} ?disabled=${this._phase === "extracting"}>取消</button>
        <button class="primary" ?disabled=${this._phase === "extracting"} @click=${this._extract}>
          ${this._phase === "extracting" ? "解压中…" : "解压"}
        </button>
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap { "archive-extract-dialog": ArchiveExtractDialog; }
}
