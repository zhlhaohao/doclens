/** 数字员工管理区块（ADR-0070/0063/0116 补记）。挂在设置页「数字员工」tab。
 *
 * 2026-12-14 重做（取消只读）：
 * - 每行 = 名字 + 模式徽标 + 描述 + 「删除」；展开后编辑**六个运行参数**：
 *   工作模型 / 评审模型 / 思考深度 / 分数阈值 / 消耗预算 / 最大迭代数。其余属性不显示。
 * - 顶栏「新增员工」：从随包分发的预置拷贝。单实例预置已入库则置灰；工蜂可反复新增（名字自动 -N）。
 *   新增会把预置自带的技能**覆盖**进内部技能库（对话框里明示）。
 * - 删除 = 真删除（没有停用态）；有进行中派活时后端 409，前端禁用按钮并提示。
 *   删除**不删技能**（可能被其他员工共用）。
 * - 评审模型在界面上是单选（与工作模型一致），数据仍是数组——只写第一个元素，
 *   已有多元素的数组不截断（ADR-0065：评审清单是额度顺延用的）。
 */
import { LitElement, html, css, nothing } from "lit";
import { customElement, state } from "lit/decorators.js";
import { settingsSectionStyles } from "../styles/settings-section-styles";
import { emptyStateStyles } from "../styles/empty-state-styles";
import { formStyles } from "../styles/form-styles";
import { dialogCardStyles, dialogHeadStyles } from "../styles/dialog-frame";
import { ToastFlashMixin } from "../utils/section-mixins";
import { ApiError } from "../api/client";
import {
  deleteEmployee, listEmployeePresets, listEmployees, updateEmployee, createFromPreset,
  type Employee, type EmployeePreset, type EmployeeRuntimePatch,
} from "../api/employees";
import { listPresets as listLlmPresets, type Preset } from "../api/presets";
import "../components/icon";
import "../components/c-dialog";

function errMsg(e: unknown, fallback: string): string {
  if (e instanceof ApiError) return e.message || fallback;
  return (e as Error)?.message || fallback;
}

const THINKING_DEPTHS: Employee["thinking_depth"][] = ["auto", "off", "low", "medium", "high"];
const MODE_BADGE: Record<string, { text: string; title: string }> = {
  review_first: { text: "先评后做", title: "预检 → 修复 → 复审（可修改审查范围外的问题相关文件）" },
};

/** 一行正在编辑的草稿：六个运行参数 + 免检开关（input 直接绑定）。 */
interface Draft {
  model_preset_id: string;
  review_model: string;        // review_model_presets[0]；"" = 用工作模型自评
  thinking_depth: Employee["thinking_depth"];
  score_threshold: number;
  token_budget: number;
  max_iterations: number;
  unconditional_pass: boolean; // ADR-0134：免检通过（评审照跑、分数不做门槛、不返工）
}

function draftOf(e: Employee): Draft {
  return {
    model_preset_id: e.model_preset_id || "",
    review_model: e.review_model_presets?.[0] || "",
    thinking_depth: e.thinking_depth || "auto",
    score_threshold: e.score_threshold,
    token_budget: e.token_budget,
    max_iterations: e.max_iterations,
    unconditional_pass: Boolean(e.unconditional_pass),
  };
}

/** 草稿 → PUT 的 patch。只带运行参数；review_model_presets 保留原数组第 2 个起的元素。 */
function patchOf(d: Draft, orig: Employee): EmployeeRuntimePatch {
  const rest = orig.review_model_presets.slice(1);
  return {
    model_preset_id: d.model_preset_id,
    review_model_presets: d.review_model ? [d.review_model, ...rest] : rest,
    thinking_depth: d.thinking_depth,
    score_threshold: d.score_threshold,
    token_budget: d.token_budget,
    max_iterations: d.max_iterations,
    unconditional_pass: d.unconditional_pass,
  };
}

function sameDraft(a: Draft, b: Draft): boolean {
  return a.model_preset_id === b.model_preset_id && a.review_model === b.review_model
    && a.thinking_depth === b.thinking_depth && a.score_threshold === b.score_threshold
    && a.token_budget === b.token_budget && a.max_iterations === b.max_iterations
    && a.unconditional_pass === b.unconditional_pass;
}

@customElement("employees-section")
export class EmployeesSection extends ToastFlashMixin(LitElement) {
  static styles = [settingsSectionStyles, emptyStateStyles, formStyles,
                   dialogCardStyles, dialogHeadStyles, css`
    :host { display: block; font-family: var(--cortex-font); color: var(--cortex-text); }
    .toolbar { display: flex; align-items: center; gap: var(--cortex-space-2); margin-bottom: var(--cortex-space-3); flex-wrap: wrap; }
    .toolbar .spacer { flex: 1; }
    .toolbar .count { font-size: var(--cortex-fs-xs); color: var(--cortex-text-muted); }
    .emp-list { display: flex; flex-direction: column; gap: var(--cortex-space-2); }
    .emp-row {
      border: 1px solid var(--cortex-border-muted); border-radius: var(--cortex-radius-lg);
      background: var(--cortex-surface); overflow: hidden;
    }
    .emp-row.open { border-color: var(--cortex-border); }
    .emp-head {
      display: flex; align-items: center; gap: var(--cortex-space-3);
      padding: var(--cortex-space-3) var(--cortex-space-4); cursor: pointer; user-select: none;
    }
    .emp-head:hover { background: var(--cortex-surface-muted); }
    .emp-head doclens-icon { font-size: 18px; color: var(--cortex-primary); flex-shrink: 0; }
    .emp-main { flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
    .emp-name { font-size: var(--cortex-fs-sm); font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
    .mode-badge {
      display: inline-block; padding: 0 6px; border-radius: var(--cortex-radius-sm);
      font-size: var(--cortex-fs-xs); font-weight: 500;
      background: var(--cortex-primary-soft); color: var(--cortex-primary);
    }
    .emp-desc { font-size: var(--cortex-fs-xs); color: var(--cortex-text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .chev { color: var(--cortex-text-subtle); transition: transform 0.15s; }
    .emp-row.open .chev { transform: rotate(90deg); }
    .emp-body { padding: var(--cortex-space-2) var(--cortex-space-4) var(--cortex-space-4); border-top: 1px solid var(--cortex-border-muted); }
    .fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: var(--cortex-space-3); }
    .field { display: flex; flex-direction: column; gap: 4px; }
    .field-label { font-size: var(--cortex-fs-xs); color: var(--cortex-text-subtle); }
    .field .input, .field .select { width: 100%; padding: 6px 8px; font-size: var(--cortex-fs-sm); background: var(--cortex-surface); }
    .field-hint { font-size: var(--cortex-fs-xs); color: var(--cortex-text-muted); }
    .emp-actions { display: flex; align-items: center; gap: var(--cortex-space-2); margin-top: var(--cortex-space-3); flex-wrap: wrap; }
    .emp-actions .spacer { flex: 1; }
    .danger { color: var(--cortex-danger); }
    .danger:hover:not(:disabled) { border-color: var(--cortex-danger); }
    /* 免检开关（2026-12-15）：占整行，toggle 样式与 mcp-servers-section 同构 */
    .field.field-wide { grid-column: 1 / -1; }
    .toggle {
      position: relative;
      width: 34px;
      height: 20px;
      flex-shrink: 0;
      cursor: pointer;
      align-self: flex-start;
    }
    .toggle input {
      position: absolute;
      inset: 0;
      opacity: 0;
      margin: 0;
      cursor: pointer;
    }
    .toggle .track {
      position: absolute;
      inset: 0;
      border-radius: var(--cortex-radius-pill);
      background: var(--cortex-surface-muted);
      border: 1px solid var(--cortex-border);
      transition: background 0.15s;
      pointer-events: none;
    }
    .toggle .thumb {
      position: absolute;
      top: 2px;
      left: 2px;
      width: 14px;
      height: 14px;
      border-radius: 50%;
      background: var(--cortex-surface);
      border: 1px solid var(--cortex-border);
      transition: left 0.15s;
      pointer-events: none;
    }
    .toggle input:checked ~ .track { background: var(--cortex-primary); border-color: var(--cortex-primary); }
    .toggle input:checked ~ .thumb { left: 16px; }
    .load-error { color: var(--cortex-danger); font-size: var(--cortex-fs-sm); }
    /* 预置列表在手机上放不下（8 行 ≈ 1250px > 对话框 810px），对话框整体 overflow:auto
       但最后一行被切一半时看不出还能滚（视觉评审 2026-12-14）。列表自身限高滚动 +
       底部渐隐，给出「下面还有」的视觉暗示。桌面端 max-height 不触发，无感。 */
    .preset-frame { position: relative; }
    .preset-scroll {
      max-height: min(56vh, 520px);
      overflow-y: auto;
      margin: 0 calc(-1 * var(--cortex-space-3));
      padding: 0 var(--cortex-space-3);
    }
    /* 渐隐贴在 frame（不滚动）的底部，不是 scroll 容器里——sticky 伪元素会随内容滚走，
       列表在顶部时它还在 1246px 处的内容末端，等于没渲染（2026-12-14 实测） */
    .preset-frame::after {
      content: "";
      position: absolute; left: 0; right: 0; bottom: 0;
      height: 32px; pointer-events: none;
      background: linear-gradient(to bottom, transparent, var(--cortex-surface));
    }
    .preset-list { display: flex; flex-direction: column; gap: var(--cortex-space-2); }
    .preset-row {
      display: flex; align-items: center; gap: var(--cortex-space-3);
      padding: var(--cortex-space-3); border: 1px solid var(--cortex-border-muted);
      border-radius: var(--cortex-radius-md); background: var(--cortex-surface);
    }
    .preset-row.off { opacity: 0.55; }
    .preset-main { flex: 1 1 auto; min-width: 0; }
    .preset-name { font-size: var(--cortex-fs-sm); font-weight: 600; }
    .preset-desc { font-size: var(--cortex-fs-xs); color: var(--cortex-text-muted); }
    .preset-meta { font-size: var(--cortex-fs-xs); color: var(--cortex-text-subtle); margin-top: 2px; }
    .warn-note {
      font-size: var(--cortex-fs-xs); margin: var(--cortex-space-2) 0;
      /* --cortex-warning 是徽标/边框色，白底当正文对比度不足（视觉评审 2026-12-14）。
         改为正文色 + 左侧 warning 色条：语义靠色条与加粗的「覆盖」，不靠文字颜色 */
      color: var(--cortex-text);
      padding-left: var(--cortex-space-2);
      border-left: 3px solid var(--cortex-warning);
    }
    /* 确认对话框里的破坏性按钮：实色红底白字（公共块的 .icon-btn.danger 常态透明、hover 才红，
       那是行内小钮的设计；确认框里是真删，要一眼看出是危险动作） */
    .icon-btn.solid-danger {
      background: var(--cortex-danger);
      border-color: var(--cortex-danger);
      color: var(--cortex-on-danger);
      font-weight: 600;
    }
    .icon-btn.solid-danger:hover:not(:disabled) { filter: brightness(1.05); }
    .preset-row .icon-btn { flex-shrink: 0; white-space: nowrap; }
    .preset-row .preset-main { flex: 1 1 0; min-width: 0; }
    @media (max-width: 1023px) {
      /* 移动端 scroll-area 无顶 padding（settings-view 单列回退后 .scroll-area overflow:visible、
         padding 被内容区接管）——本组件是 tab 面板的第一个子元素，不补顶距会让「新增员工」
         按钮顶到 tab 条分隔线。与 mcp-servers-section 的 .wrap / skills-section 的 .toolbar
         同口径取 --cortex-space-4。 */
      :host { margin-top: var(--cortex-space-4); }
      .fields { grid-template-columns: 1fr; }
    }
  `];

  @state() private _employees: Employee[] = [];
  @state() private _llmPresets: Preset[] = [];
  @state() private _loadError: string | null = null;
  /** 展开中的员工 id */
  @state() private _openId: string | null = null;
  /** 编辑草稿（按 id）；有草稿且与原值不同 → 显示「保存 / 放弃」 */
  @state() private _drafts: Record<string, Draft> = {};
  @state() private _busyId: string | null = null;
  @state() private _running: Record<string, string> = {};
  @state() private _presetDialog = false;
  @state() private _presets: EmployeePreset[] = [];
  @state() private _presetBusy = false;
  @state() private _deleteId: string | null = null;

  connectedCallback() {
    super.connectedCallback();
    void this._load();
  }

  private async _load() {
    try {
      const [emps, llm] = await Promise.all([listEmployees(), listLlmPresets("llm").catch(() => [])]);
      this._employees = emps;
      this._llmPresets = llm;
      this._loadError = null;
      this._drafts = {};
      void this._refreshRunning();
    } catch (e) {
      this._loadError = errMsg(e, "加载失败");
    }
  }

  private async _refreshRunning() {
    const next: Record<string, string> = {};
    for (const e of this._employees) {
      try {
        const res = await fetch(`/api/employees/${encodeURIComponent(e.id)}/running`, { credentials: "same-origin" });
        if (res.status === 200) next[e.id] = "进行中";
      } catch { /* 查询失败按空闲处理，删除时后端还会再拦 */ }
    }
    this._running = next;
  }

  private _toggle(id: string) {
    this._openId = this._openId === id ? null : id;
    if (this._openId === id) {
      const e = this._employees.find((x) => x.id === id);
      if (e) this._drafts = { ...this._drafts, [id]: draftOf(e) };
    }
  }

  private _setDraft(id: string, key: keyof Draft, raw: string | boolean) {
    const d = this._drafts[id];
    if (!d) return;
    let next: Draft;
    if (key === "unconditional_pass") {
      next = { ...d, unconditional_pass: Boolean(raw) };
    } else if (key === "score_threshold" || key === "token_budget" || key === "max_iterations") {
      const n = Number(raw);
      if (!Number.isFinite(n) || n < 0) return;
      next = { ...d, [key]: n } as Draft;
    } else if (key === "thinking_depth") {
      next = { ...d, thinking_depth: raw as Employee["thinking_depth"] };
    } else {
      next = { ...d, [key]: raw } as Draft;
    }
    this._drafts = { ...this._drafts, [id]: next };
  }

  private async _save(id: string) {
    const e = this._employees.find((x) => x.id === id);
    const d = this._drafts[id];
    if (!e || !d) return;
    this._busyId = id;
    try {
      const updated = await updateEmployee(id, patchOf(d, e));
      this._employees = this._employees.map((x) => (x.id === id ? updated : x));
      this._drafts = { ...this._drafts, [id]: draftOf(updated) };
      this._setFlash(`已保存「${updated.name}」`);
    } catch (err) {
      this._setFlash(errMsg(err, "保存失败"));
    } finally {
      this._busyId = null;
    }
  }

  private _revert(id: string) {
    const e = this._employees.find((x) => x.id === id);
    if (e) this._drafts = { ...this._drafts, [id]: draftOf(e) };
  }

  private async _confirmDelete() {
    const id = this._deleteId;
    if (!id) return;
    const e = this._employees.find((x) => x.id === id);
    this._deleteId = null;
    this._busyId = id;
    try {
      await deleteEmployee(id);
      this._employees = this._employees.filter((x) => x.id !== id);
      delete this._running[id];
      this._running = { ...this._running };
      this._setFlash(`已删除「${e?.name ?? id}」`);
    } catch (err) {
      this._setFlash(errMsg(err, "删除失败"));
    } finally {
      this._busyId = null;
    }
  }

  private async _openPresetDialog() {
    this._presetDialog = true;
    try {
      this._presets = await listEmployeePresets();
    } catch (e) {
      this._setFlash(errMsg(e, "预置清单加载失败"));
    }
  }

  private async _create(p: EmployeePreset) {
    if (p.installed || this._presetBusy) return;
    this._presetBusy = true;
    try {
      const created = await createFromPreset(p.preset);
      this._employees = [...this._employees, created];
      this._presets = await listEmployeePresets();
      this._setFlash(`已新增「${created.name}」${p.skills.length ? `（已覆盖 ${p.skills.length} 个技能）` : ""}`);
      if (!p.multi_instance) this._presetDialog = false;
    } catch (err) {
      this._setFlash(errMsg(err, "新增失败"));
    } finally {
      this._presetBusy = false;
    }
  }

  private _llmOptions(selected: string) {
    const known = new Set(this._llmPresets.map((p) => p.id));
    const opts = html`${this._llmPresets.map((p) => html`<option value=${p.id} ?selected=${p.id === selected}>${p.name}</option>`)}`;
    // 选中的预设已不存在（被删）→ 仍显示出来，让用户看见而不是静默变成「跟随」
    return selected && !known.has(selected)
      ? html`<option value=${selected} selected>（已失效的预设）</option>${opts}`
      : opts;
  }

  private _renderFields(e: Employee) {
    const d = this._drafts[e.id]!;
    const dirty = !sameDraft(d, draftOf(e));
    const running = Boolean(this._running[e.id]);
    const modelMissing = e.model_missing;
    return html`
      <div class="emp-body">
        <div class="fields">
          <label class="field">
            <span class="field-label">工作模型</span>
            <select class="select" .value=${d.model_preset_id} @change=${(ev: Event) => this._setDraft(e.id, "model_preset_id", (ev.target as HTMLSelectElement).value)}>
              <option value="" ?selected=${!d.model_preset_id}>跟随主会话</option>
              ${this._llmOptions(d.model_preset_id)}
            </select>
            ${modelMissing ? html`<span class="field-hint danger">当前预设已不存在</span>` : nothing}
          </label>
          <label class="field">
            <span class="field-label">评审模型</span>
            <select class="select" .value=${d.review_model} @change=${(ev: Event) => this._setDraft(e.id, "review_model", (ev.target as HTMLSelectElement).value)}>
              <option value="" ?selected=${!d.review_model}>用工作模型自评</option>
              ${this._llmOptions(d.review_model)}
            </select>
            ${e.review_model_presets.length > 1 ? html`<span class="field-hint">另有 ${e.review_model_presets.length - 1} 个顺延候选（界面不显示，保存时保留）</span>` : nothing}
          </label>
          <label class="field">
            <span class="field-label">思考深度</span>
            <select class="select" .value=${d.thinking_depth} @change=${(ev: Event) => this._setDraft(e.id, "thinking_depth", (ev.target as HTMLSelectElement).value)}>
              ${THINKING_DEPTHS.map((t) => html`<option value=${t} ?selected=${t === d.thinking_depth}>${t}</option>`)}
            </select>
          </label>
          <label class="field">
            <span class="field-label">分数阈值（0–100）</span>
            <input class="input" type="number" min="0" max="100" .value=${String(d.score_threshold)}
                   @input=${(ev: Event) => this._setDraft(e.id, "score_threshold", (ev.target as HTMLInputElement).value)} />
          </label>
          <label class="field">
            <span class="field-label">消耗预算（token / 派活，0 = 不限）</span>
            <input class="input" type="number" min="0" step="100000" .value=${String(d.token_budget)}
                   @input=${(ev: Event) => this._setDraft(e.id, "token_budget", (ev.target as HTMLInputElement).value)} />
          </label>
          <label class="field">
            <span class="field-label">最大迭代数（轮）</span>
            <input class="input" type="number" min="1" max="50" .value=${String(d.max_iterations)}
                   @input=${(ev: Event) => this._setDraft(e.id, "max_iterations", (ev.target as HTMLInputElement).value)} />
          </label>
          <div class="field field-wide">
            <span class="field-label">免检通过</span>
            <label class="toggle" title=${d.unconditional_pass
              ? "评审照跑、给分、列问题，但分数不做门槛、不返工（ADR-0134）"
              : "低于阈值返工，耗尽轮次后以 exhausted 收场"}>
              <input type="checkbox" .checked=${d.unconditional_pass}
                     @change=${(ev: Event) => this._setDraft(e.id, "unconditional_pass", (ev.target as HTMLInputElement).checked)} />
              <span class="track"></span>
              <span class="thumb"></span>
            </label>
          </div>
        </div>
        <div class="emp-actions">
          ${dirty ? html`
            <button class="icon-btn primary" type="button" ?disabled=${this._busyId === e.id} @click=${() => this._save(e.id)}>保存</button>
            <button class="icon-btn" type="button" @click=${() => this._revert(e.id)}>放弃</button>
          ` : nothing}
          <span class="spacer"></span>
          <button class="icon-btn danger" type="button" ?disabled=${running || this._busyId === e.id}
                  title=${running ? "有进行中的派活，先停止再删除" : "真删除；不会删除它引用的内部技能"}
                  @click=${() => { this._deleteId = e.id; }}>
            删除
          </button>
        </div>
      </div>`;
  }

  private _renderRow(e: Employee) {
    const open = this._openId === e.id;
    const badge = MODE_BADGE[e.work_mode];
    const running = Boolean(this._running[e.id]);
    return html`
      <div class="emp-row ${open ? "open" : ""}">
        <div class="emp-head" role="button" tabindex="0" @click=${() => this._toggle(e.id)}
             @keydown=${(ev: KeyboardEvent) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); this._toggle(e.id); } }}>
          <doclens-icon name="user-round" title="数字员工"></doclens-icon>
          <div class="emp-main">
            <div class="emp-name">${e.name}
              ${badge ? html`<span class="mode-badge" title=${badge.title}>${badge.text}</span>` : nothing}
              ${e.workdir_write ? html`<span class="mode-badge" title="可写整个知识库（ADR-0134）">全库可写</span>` : nothing}
              ${e.unconditional_pass ? html`<span class="mode-badge" title="评审不设门槛、不返工（ADR-0134）">免检通过</span>` : nothing}
              ${running ? html`<span class="mode-badge" title="有进行中的派活">进行中</span>` : nothing}
              ${e.model_missing || e.review_model_missing ? html`<span class="mode-badge danger" title="模型预设缺失，不可派活">预设缺失</span>` : nothing}
              ${e.skills_missing.length ? html`<span class="mode-badge danger" title=${`内部技能缺失：${e.skills_missing.join("、")}`}>技能缺失</span>` : nothing}
            </div>
            <div class="emp-desc">${e.description || "（无描述）"}</div>
          </div>
          <doclens-icon class="chev" name="chevron-right"></doclens-icon>
        </div>
        ${open ? this._renderFields(e) : nothing}
      </div>`;
  }

  private _renderPresetDialog() {
    return html`
      <c-dialog ?open=${this._presetDialog} minWidth=${520}
                @cancel=${() => { this._presetDialog = false; }} @close=${() => { this._presetDialog = false; }}>
        <div class="head"><h3>新增员工</h3></div><p class="dlg-sub">从随包分发的预置拷贝一份进员工库。</p>
        <p class="warn-note">新增会把预置自带的技能<strong>覆盖</strong>进内部技能库（同名技能被替换；删员工不删技能）。</p>
        <div class="preset-frame"><div class="preset-scroll"><div class="preset-list">
          ${this._presets.length === 0 ? html`<div class="empty">没有可用的预置。</div>` : nothing}
          ${this._presets.map((p) => html`
            <div class="preset-row ${p.installed ? "off" : ""}">
              <div class="preset-main">
                <div class="preset-name">${p.name}${p.multi_instance ? html`<span class="mode-badge" title="可反复新增，名字自动 -N">多实例</span>` : nothing}</div>
                <div class="preset-desc">${p.description || "（无描述）"}</div>
                <div class="preset-meta">
                  ${p.installed ? html`已在册：${p.installed_as.join("、")}——要更新请先删除再新增`
                    : html`将新增为「${p.next_name}」${p.skills.length ? ` · 覆盖 ${p.skills.length} 个技能` : ""}`}
                  ${p.installed_as.length && p.multi_instance ? html` · 已有 ${p.installed_as.length} 只` : nothing}
                </div>
              </div>
              <button class="icon-btn primary" type="button" ?disabled=${p.installed || this._presetBusy}
                      title=${p.installed ? "已在册，不可重复新增" : ""}
                      @click=${() => this._create(p)}>
                ${p.installed ? "已在册" : "新增"}
              </button>
            </div>`)}
        </div></div></div>
      </c-dialog>`;
  }

  private _renderDeleteDialog() {
    const e = this._employees.find((x) => x.id === this._deleteId);
    if (!e) return nothing;
    return html`
      <c-dialog ?open=${true} minWidth=${420}
                @cancel=${() => { this._deleteId = null; }} @close=${() => { this._deleteId = null; }}>
        <div class="head"><h3>删除「${e.name}」</h3></div>
        <p class="dlg-sub">真删除，不可撤销。它引用的内部技能不会被删除（可能被其他员工共用）。
        历史派活会话与产物保留，不受影响。</p>
        <div class="dlg-actions" style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px">
          <button class="icon-btn" type="button" @click=${() => { this._deleteId = null; }}>取消</button>
          <button class="icon-btn solid-danger" type="button" @click=${() => this._confirmDelete()}>删除</button>
        </div>
      </c-dialog>`;
  }

  render() {
    return html`
      ${this._toast ? html`<div class="msg ok">${this._toast}</div>` : nothing}
      ${this._loadError ? html`<div class="load-error">${this._loadError}</div>` : nothing}
      <div class="toolbar">
        <span class="count">${this._employees.length} 个员工</span>
        <span class="spacer"></span>
        <button class="icon-btn primary" type="button" @click=${() => this._openPresetDialog()}>
          <doclens-icon name="plus"></doclens-icon>新增员工
        </button>
      </div>
      <div class="emp-list">
        ${this._employees.length === 0 && !this._loadError
          ? html`<div class="empty">还没有数字员工。点「新增员工」从预置创建。</div>`
          : this._employees.map((e) => this._renderRow(e))}
      </div>
      ${this._presetDialog ? this._renderPresetDialog() : nothing}
      ${this._deleteId ? this._renderDeleteDialog() : nothing}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap { "employees-section": EmployeesSection; }
}
