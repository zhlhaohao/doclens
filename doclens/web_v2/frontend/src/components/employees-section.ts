/** 数字员工管理区块（ADR-0070/0063）。挂在设置页「数字员工」tab。
 *
 * 只读列表 + 启用开关：每行 = 图标 + 名字 + 描述 + toggle。增删改不在此——
 * CRUD 路由（POST/PUT/DELETE /api/employees）保留给脚本 / 其他客户端，前端
 * 不暴露编辑与删除；唯一的写入口是 ``POST /employees/{id}/enabled``。
 *
 * 停用 = 不可派活、不进对话页派活清单；进行中的派活不受影响。列表里停用项置灰。
 * 派活入口在对话页空白欢迎页的发送键菜单。
 */
import { LitElement, html, css, nothing } from "lit";
import { customElement, state } from "lit/decorators.js";
import { settingsSectionStyles } from "../styles/settings-section-styles";
import { emptyStateStyles } from "../styles/empty-state-styles";
import { ToastFlashMixin } from "../utils/section-mixins";
import { ApiError } from "../api/client";
import { listEmployees, setEmployeeEnabled, type Employee } from "../api/employees";
import "../components/icon";

function errMsg(e: unknown, fallback: string): string {
  if (e instanceof ApiError) return e.message || fallback;
  return (e as Error)?.message || fallback;
}

@customElement("employees-section")
export class EmployeesSection extends ToastFlashMixin(LitElement) {
  static styles = [settingsSectionStyles, emptyStateStyles, css`
    :host { display: block; font-family: var(--cortex-font); color: var(--cortex-text); }
    .emp-list { display: flex; flex-direction: column; gap: var(--cortex-space-2); }
    .emp-row {
      display: flex; align-items: center; gap: var(--cortex-space-3);
      padding: var(--cortex-space-3) var(--cortex-space-4);
      border: 1px solid var(--cortex-border-muted); border-radius: var(--cortex-radius-lg);
      background: var(--cortex-surface);
    }
    .emp-row.off { opacity: 0.5; }
    .emp-main { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
    .emp-name { font-size: var(--cortex-fs-sm); font-weight: 600; }
    .mode-badge {
      display: inline-block; margin-left: var(--cortex-space-2);
      padding: 0 6px; border-radius: var(--cortex-radius-sm);
      font-size: var(--cortex-fs-xs); font-weight: 500;
      background: var(--cortex-primary-soft); color: var(--cortex-primary);
      vertical-align: middle;
    }
    .emp-desc { font-size: var(--cortex-fs-xs); color: var(--cortex-text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    /* 启用开关（复用 mcp-servers-section 的 .toggle 视觉语言） */
    .toggle { position: relative; width: 34px; height: 20px; flex-shrink: 0; cursor: pointer; }
    .toggle input { position: absolute; inset: 0; opacity: 0; margin: 0; cursor: pointer; }
    .toggle .track {
      position: absolute; inset: 0; border-radius: var(--cortex-radius-pill);
      background: var(--cortex-surface-muted); border: 1px solid var(--cortex-border);
      transition: background 0.15s; pointer-events: none;
    }
    .toggle .thumb {
      position: absolute; top: 2px; left: 2px; width: 14px; height: 14px; border-radius: 50%;
      background: var(--cortex-surface); border: 1px solid var(--cortex-border);
      transition: left 0.15s; pointer-events: none;
    }
    .toggle input:checked ~ .track { background: var(--cortex-primary); border-color: var(--cortex-primary); }
    .toggle input:checked ~ .thumb { left: 16px; }
    .toggle input:focus-visible ~ .track { box-shadow: var(--cortex-focus-ring); }
    .load-error { color: var(--cortex-danger); font-size: var(--cortex-fs-sm); }
  `];

  @state() private _employees: Employee[] = [];
  @state() private _loadError: string | null = null;
  /** 正在切换中的员工 id（同一时间只允许一个 toggle 在飞） */
  @state() private _togglingId: string | null = null;

  connectedCallback() {
    super.connectedCallback();
    void this._load();
  }

  private async _load() {
    try {
      this._employees = await listEmployees();
      this._loadError = null;
    } catch (e) {
      this._loadError = errMsg(e, "加载失败");
    }
  }

  private async _toggle(e: Employee) {
    if (this._togglingId !== null) return;
    const next = !e.enabled;
    this._togglingId = e.id;
    try {
      const updated = await setEmployeeEnabled(e.id, next);
      this._employees = this._employees.map((x) => (x.id === updated.id ? updated : x));
      this._setFlash(next ? `已启用「${e.name}」` : `已停用「${e.name}」`);
    } catch (err) {
      this._setFlash(errMsg(err, "切换失败"));
    } finally {
      this._togglingId = null;
    }
  }

  private _renderRow(e: Employee) {
    const busy = this._togglingId === e.id;
    return html`
      <div class="emp-row ${e.enabled ? "" : "off"}">
        <doclens-icon name="user-round" title="数字员工"></doclens-icon>
        <div class="emp-main">
          <div class="emp-name">${e.name}${e.work_mode === "review_first"
            ? html`<span class="mode-badge" title="先评后做：预检 → 修复 → 复审（可修改审查范围外的问题相关文件）">先评后做</span>`
            : nothing}${e.workdir_write
            ? html`<span class="mode-badge" title="可写整个知识库：产物目录不再是写入边界（ADR-0134）">全库可写</span>`
            : nothing}${e.unconditional_pass
            ? html`<span class="mode-badge" title="免检通过：评审照常给分列问题，但不设通过门槛、不返工（ADR-0134）">免检通过</span>`
            : nothing}</div>
          <div class="emp-desc">${e.description || "（无描述）"}</div>
        </div>
        <label class="toggle" title=${e.enabled ? `停用「${e.name}」` : `启用「${e.name}」`}>
          <input type="checkbox" ?checked=${e.enabled} ?disabled=${busy || this._togglingId !== null}
                 aria-label=${`${e.enabled ? "停用" : "启用"} ${e.name}`}
                 @change=${() => this._toggle(e)} />
          <span class="track"></span>
          <span class="thumb"></span>
        </label>
      </div>`;
  }

  render() {
    return html`
      ${this._toast ? html`<div class="msg ok">${this._toast}</div>` : nothing}
      ${this._loadError ? html`<div class="load-error">${this._loadError}</div>` : nothing}
      <div class="emp-list">
        ${this._employees.length === 0 && !this._loadError
          ? html`<div class="empty">还没有数字员工。</div>`
          : this._employees.map((e) => this._renderRow(e))}
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap { "employees-section": EmployeesSection; }
}
