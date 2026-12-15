/** 自动化管理面板（ADR-0138）。
 *
 * 独立全屏视图（与设置页同级，app-bar 用户菜单「自动编排」进入）：
 * - 定时任务：增删改启停（单次 / 每天 / 每周 / 每小时 / 间隔 N 分钟）
 * - 队列与运行：并发上限、运行中（可停止）/ 排队中（可取消）/ 最近结束（可跳会话）
 * - 邮件轮询：开关 / 间隔 / 关键词 / 拉取天数（项目本地 .env；IMAP 未配时置灰）
 */
import { LitElement, html, css, nothing } from "lit";
import { customElement, state } from "lit/decorators.js";
import { formStyles } from "../styles/form-styles";
import { dialogCardStyles, dialogHeadStyles } from "../styles/dialog-frame";
import { ApiError } from "../api/client";
import {
  createTask,
  deleteTask,
  getOverview,
  stopRun,
  updateSettings,
  updateTask,
  type AutomationOverview,
  type AutomationRun,
  type AutomationTask,
  type ScheduleKind,
} from "../api/automation";
import { actions } from "../state/store";
import { router } from "../router/router";
import "../components/icon";
import "../components/c-dialog";

const POLL_MS = 5000;
const KINDS: { value: ScheduleKind; label: string }[] = [
  { value: "once", label: "单次" },
  { value: "daily", label: "每天" },
  { value: "weekly", label: "每周" },
  { value: "hourly", label: "每小时" },
  { value: "interval", label: "间隔" },
];
const WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const STATUS_LABEL: Record<string, string> = {
  queued: "排队中",
  running: "运行中",
  completed: "已完成",
  failed: "失败",
  stopped: "已停止",
  interrupted: "已中断",
  canceled: "已取消",
};
const ORIGIN_LABEL: Record<string, string> = {
  schedule: "定时触发",
  mail: "邮件触发",
};

function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString();
}

function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function describeSchedule(t: AutomationTask): string {
  const s = t.schedule as Record<string, unknown>;
  switch (t.schedule_kind) {
    case "once":
      return `单次 · ${fmtTime(s.run_at as string)}`;
    case "daily":
      return `每天 ${s.time ?? ""}`;
    case "weekly":
      return `每${WEEKDAYS[Number(s.weekday)] ?? "周?"} ${s.time ?? ""}`;
    case "hourly":
      return `每小时第 ${s.minute ?? 0} 分`;
    case "interval":
      return `每 ${s.minutes ?? 0} 分钟`;
    default:
      return t.schedule_kind;
  }
}

function errMsg(e: unknown, fallback: string): string {
  if (e instanceof ApiError) return e.message || fallback;
  return (e as Error)?.message || fallback;
}

@customElement("automation-view")
export class AutomationView extends LitElement {
  static styles = [formStyles, dialogCardStyles, dialogHeadStyles, css`
    :host {
      display: flex;
      flex-direction: column;
      flex: 1;
      min-height: 0;
      background: var(--cortex-bg);
      color: var(--cortex-text);
      font-family: var(--cortex-font);
    }
    .page-head {
      display: flex;
      align-items: center;
      gap: var(--cortex-space-3);
      padding: var(--cortex-space-4) var(--cortex-space-5);
      border-bottom: 1px solid var(--cortex-border-muted);
      background: var(--cortex-surface);
      flex-shrink: 0;
    }
    .page-head h2 { margin: 0; font-size: var(--cortex-fs-lg); white-space: nowrap; }
    .page-head .sub { color: var(--cortex-text-muted); font-size: var(--cortex-fs-xs); min-width: 0; }
    .page-head .spacer { flex: 1; }
    .scroll {
      flex: 1;
      overflow-y: auto;
      padding: var(--cortex-space-4) var(--cortex-space-5);
      display: flex;
      flex-direction: column;
      gap: var(--cortex-space-4);
      max-width: 1000px;
      width: 100%;
      margin: 0 auto;
      box-sizing: border-box;
    }
    .card {
      border: 1px solid var(--cortex-border-muted);
      border-radius: var(--cortex-radius-lg);
      background: var(--cortex-surface);
      padding: var(--cortex-space-4);
      display: flex;
      flex-direction: column;
      gap: var(--cortex-space-3);
    }
    .card-head { display: flex; align-items: center; gap: var(--cortex-space-2); }
    .card-head h3 { margin: 0; font-size: var(--cortex-fs-md); }
    .card-head .spacer { flex: 1; }
    /* 两个 tab：任务 / 配置 */
    .tabs {
      display: flex;
      gap: var(--cortex-space-2);
      padding: 0 var(--cortex-space-5);
      background: var(--cortex-surface);
      border-bottom: 1px solid var(--cortex-border-muted);
      flex-shrink: 0;
    }
    .tabs button {
      position: relative;
      display: inline-flex;
      align-items: center;
      gap: var(--cortex-space-2);
      background: transparent;
      border: none;
      border-bottom: 2px solid transparent;
      padding: var(--cortex-space-2) var(--cortex-space-3);
      font-size: var(--cortex-fs-sm);
      font-weight: 600;
      color: var(--cortex-text-muted);
      cursor: pointer;
      font-family: inherit;
      white-space: nowrap;
    }
    .tabs button:hover { color: var(--cortex-text); }
    .tabs button.active { color: var(--cortex-primary); border-bottom-color: var(--cortex-primary); }
    .task-list { display: flex; flex-direction: column; gap: var(--cortex-space-2); }
    .muted { color: var(--cortex-text-muted); font-size: var(--cortex-fs-xs); }
    .danger { color: var(--cortex-danger); }
    .btn {
      display: inline-flex; align-items: center; gap: 4px;
      border: 1px solid var(--cortex-border); border-radius: var(--cortex-radius-md);
      background: var(--cortex-surface); color: var(--cortex-text);
      padding: 4px 10px; font-size: var(--cortex-fs-xs); cursor: pointer;
      font-family: inherit;
      white-space: nowrap; flex-shrink: 0;
    }
    .btn:hover:not(:disabled) { background: var(--cortex-surface-muted); }
    .btn:disabled { opacity: 0.5; cursor: not-allowed; }
    .btn.primary {
      background: var(--cortex-btn-primary-bg); color: var(--cortex-btn-primary-text);
      border-color: var(--cortex-btn-primary-bg);
    }
    .btn.danger:hover:not(:disabled) { border-color: var(--cortex-danger); }
    .row {
      display: flex; align-items: flex-start; gap: var(--cortex-space-3);
      padding: var(--cortex-space-3);
      border: 1px solid var(--cortex-border-muted);
      border-radius: var(--cortex-radius-md);
    }
    /* 两种实体在同一个列表里：定时任务 = 定时任务定义；运行 = 一次执行实例。
       视觉上区分：定时任务左侧主题色竖条 + 浅底；运行项普通白底 + 细边框。 */
    .row.task {
      border-left: 3px solid var(--cortex-primary);
      background: color-mix(in srgb, var(--cortex-primary) 6%, var(--cortex-surface));
    }
    .row.run {
      background: var(--cortex-surface);
    }
    /* 类型标记（定时任务 / 运行）——比状态徽标更靠前，一眼分清实体种类 */
    .kind-tag {
      display: inline-flex; align-items: center; gap: 3px;
      font-size: var(--cortex-fs-xs); font-weight: 500;
      padding: 0 6px; border-radius: var(--cortex-radius-sm);
      border: 1px solid var(--cortex-border);
      color: var(--cortex-text-muted);
      background: transparent;
      white-space: nowrap;
      flex-shrink: 0;
    }
    .kind-tag doclens-icon { font-size: 12px; }
    .row.task .kind-tag {
      color: var(--cortex-primary);
      border-color: var(--cortex-primary);
    }
    .row-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
    .row-title { font-size: var(--cortex-fs-sm); font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
    .row-meta { font-size: var(--cortex-fs-xs); color: var(--cortex-text-muted); word-break: break-all; }
    .row-actions { display: flex; gap: 6px; flex-shrink: 0; flex-wrap: wrap; }
    .badge {
      display: inline-block; padding: 0 6px; border-radius: var(--cortex-radius-sm);
      font-size: var(--cortex-fs-xs); font-weight: 500;
      background: var(--cortex-primary-soft); color: var(--cortex-primary);
    }
    .badge.off { background: var(--cortex-surface-muted); color: var(--cortex-text-muted); }
    .badge.warn { background: var(--cortex-warning-soft, var(--cortex-surface-muted)); color: var(--cortex-text-muted); }
    .badge.ok { background: var(--cortex-success-soft, var(--cortex-primary-soft)); color: var(--cortex-text); }
    .empty { color: var(--cortex-text-subtle); font-size: var(--cortex-fs-sm); padding: var(--cortex-space-2) 0; }
    .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: var(--cortex-space-3); }
    .field { display: flex; flex-direction: column; gap: 4px; }
    .field-label { font-size: var(--cortex-fs-xs); color: var(--cortex-text-subtle); }
    .field-hint { font-size: var(--cortex-fs-xs); color: var(--cortex-text-muted); }
    .dlg-body { display: flex; flex-direction: column; gap: var(--cortex-space-3); min-width: 480px; max-width: 90vw; }
    .dlg-actions { display: flex; gap: 8px; justify-content: flex-end; margin-top: 8px; }
    .error-text { color: var(--cortex-danger); font-size: var(--cortex-fs-xs); }
    .flash { color: var(--cortex-success, var(--cortex-text)); font-size: var(--cortex-fs-xs); }
    @media (max-width: 640px) {
      .page-head {
        flex-wrap: wrap;
        row-gap: 4px;
        padding: var(--cortex-space-3) var(--cortex-space-4);
      }
      .page-head h2 { flex: 1 1 auto; }
      /* 说明文字另起一行放最末（否则被按钮挤成一条竖排窄列） */
      .page-head .sub { order: 10; flex-basis: 100%; }
      .page-head .spacer { display: none; }
      .tabs { padding: 0 var(--cortex-space-3); }
      .card-head { flex-wrap: wrap; row-gap: 6px; }
      .card-head .spacer { display: none; }
      .card-head .btn.primary { margin-left: auto; }
      .scroll { padding: var(--cortex-space-3) var(--cortex-space-4); gap: var(--cortex-space-3); }
      .row { flex-direction: column; align-items: stretch; }
      .row-actions { justify-content: flex-end; }
      .dlg-body { min-width: 0; width: 90vw; }
    }
  `];

  @state() private _overview: AutomationOverview | null = null;
  @state() private _tab: "tasks" | "config" = "tasks";
  @state() private _loadError = "";
  @state() private _flash = "";

  // 设置草稿（overview 刷新不覆盖脏表单）
  @state() private _maxConcurrent = 1;
  @state() private _pollEnabled = false;
  @state() private _pollInterval = 300;
  @state() private _pollKeywords = "";
  @state() private _pollDays = 7;
  @state() private _settingsDirty = false;
  private _settingsLoaded = false;

  // 任务对话框
  @state() private _dialogOpen = false;
  @state() private _editingId: string | null = null;
  @state() private _fName = "";
  @state() private _fInstruction = "";
  @state() private _fKind: ScheduleKind = "once";
  @state() private _fRunAt = "";
  @state() private _fTime = "09:00";
  @state() private _fWeekday = 0;
  @state() private _fMinute = 0;
  @state() private _fIntervalMinutes = 60;
  @state() private _fEnabled = true;
  @state() private _formError = "";
  @state() private _saving = false;

  @state() private _deleteId: string | null = null;

  private _timer?: ReturnType<typeof setInterval>;
  private _flashTimer?: ReturnType<typeof setTimeout>;

  connectedCallback() {
    super.connectedCallback();
    void this._refresh();
    this._timer = setInterval(() => {
      if (this.offsetParent !== null) void this._refresh();
    }, POLL_MS);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    if (this._timer) clearInterval(this._timer);
    if (this._flashTimer) clearTimeout(this._flashTimer);
  }

  private _showFlash(msg: string) {
    this._flash = msg;
    if (this._flashTimer) clearTimeout(this._flashTimer);
    this._flashTimer = setTimeout(() => { this._flash = ""; }, 4000);
  }

  private async _refresh() {
    try {
      const ov = await getOverview();
      this._overview = ov;
      this._loadError = "";
      if (!this._settingsLoaded || !this._settingsDirty) {
        const s = ov.settings;
        this._maxConcurrent = s.max_concurrent;
        this._pollEnabled = s.mail_poll_enabled;
        this._pollInterval = s.mail_poll_interval_seconds;
        this._pollKeywords = s.mail_poll_keywords;
        this._pollDays = s.mail_poll_days;
        this._settingsDirty = false;
        this._settingsLoaded = true;
      }
    } catch (e) {
      this._loadError = errMsg(e, "加载自动化数据失败");
    }
  }

  private _close() {
    router.navigate(router.lastMain());
  }

  // ---- 设置 ----

  private _markSettingsDirty() {
    this._settingsDirty = true;
  }

  private async _saveSettings() {
    try {
      await updateSettings({
        max_concurrent: Math.max(1, Math.floor(Number(this._maxConcurrent) || 1)),
        mail_poll_enabled: this._pollEnabled,
        mail_poll_interval_seconds: Math.max(60, Math.floor(Number(this._pollInterval) || 300)),
        mail_poll_keywords: this._pollKeywords,
        mail_poll_days: Math.max(1, Math.floor(Number(this._pollDays) || 7)),
      });
      this._settingsDirty = false;
      this._showFlash("设置已保存");
      await this._refresh();
    } catch (e) {
      this._showFlash(errMsg(e, "保存设置失败"));
    }
  }

  // ---- 任务对话框 ----

  private _openNewTask() {
    this._editingId = null;
    this._fName = "";
    this._fInstruction = "";
    this._fKind = "once";
    this._fRunAt = "";
    this._fTime = "09:00";
    this._fWeekday = 0;
    this._fMinute = 0;
    this._fIntervalMinutes = 60;
    this._fEnabled = true;
    this._formError = "";
    this._dialogOpen = true;
  }

  private _openEditTask(t: AutomationTask) {
    const s = t.schedule as Record<string, unknown>;
    this._editingId = t.id;
    this._fName = t.name;
    this._fInstruction = t.instruction;
    this._fKind = t.schedule_kind;
    this._fRunAt = toLocalInput(t.schedule_kind === "once" ? (s.run_at as string) : null);
    this._fTime = t.schedule_kind === "daily" || t.schedule_kind === "weekly"
      ? String(s.time ?? "09:00") : "09:00";
    this._fWeekday = Number(s.weekday ?? 0);
    this._fMinute = Number(s.minute ?? 0);
    this._fIntervalMinutes = Number(s.minutes ?? 60);
    this._fEnabled = t.enabled;
    this._formError = "";
    this._dialogOpen = true;
  }

  private _buildSchedule(): Record<string, unknown> | null {
    switch (this._fKind) {
      case "once": {
        if (!this._fRunAt) { this._formError = "请选择执行时间"; return null; }
        const d = new Date(this._fRunAt);
        if (Number.isNaN(d.getTime())) { this._formError = "时间格式不合法"; return null; }
        return { run_at: d.toISOString() };
      }
      case "daily":
        return { time: this._fTime };
      case "weekly":
        return { weekday: Number(this._fWeekday), time: this._fTime };
      case "hourly":
        return { minute: Number(this._fMinute) };
      case "interval":
        return { minutes: Number(this._fIntervalMinutes) };
    }
  }

  private async _submitTask() {
    const name = this._fName.trim();
    const instruction = this._fInstruction.trim();
    if (!name) { this._formError = "请填写任务名称"; return; }
    if (!instruction) { this._formError = "请填写任务指令"; return; }
    const schedule = this._buildSchedule();
    if (!schedule) return;
    this._saving = true;
    this._formError = "";
    try {
      const payload = {
        name, instruction, schedule_kind: this._fKind, schedule, enabled: this._fEnabled,
      };
      if (this._editingId) {
        await updateTask(this._editingId, payload);
      } else {
        await createTask(payload);
      }
      this._dialogOpen = false;
      this._showFlash(this._editingId ? "任务已更新" : "任务已创建");
      await this._refresh();
    } catch (e) {
      this._formError = errMsg(e, "保存任务失败");
    } finally {
      this._saving = false;
    }
  }

  private async _toggleTask(t: AutomationTask, enabled: boolean) {
    try {
      await updateTask(t.id, { enabled });
      await this._refresh();
    } catch (e) {
      this._showFlash(errMsg(e, "切换启用状态失败"));
    }
  }

  private async _confirmDelete() {
    if (!this._deleteId) return;
    try {
      await deleteTask(this._deleteId);
      this._deleteId = null;
      this._showFlash("任务已删除");
      await this._refresh();
    } catch (e) {
      this._deleteId = null;
      this._showFlash(errMsg(e, "删除任务失败"));
    }
  }

  private async _stopRun(r: AutomationRun) {
    try {
      await stopRun(r.id);
      this._showFlash(r.status === "queued" ? "已取消排队" : "正在停止…");
      await this._refresh();
    } catch (e) {
      this._showFlash(errMsg(e, "停止失败"));
    }
  }

  private _openSession(r: AutomationRun) {
    if (!r.session_id) return;
    actions.setPendingSession({
      id: r.session_id,
      type: "chat",
      title: r.title,
      preview: "",
      updated_at: new Date().toISOString(),
      message_count: 0,
      mode: "skill",
    });
    router.navigate("chat");
  }

  // ---- 渲染 ----

  private _renderTaskRow(t: AutomationTask) {
    return html`
      <div class="row task">
        <div class="row-main">
          <div class="row-title">
            <span class="kind-tag"><doclens-icon name="calendar"></doclens-icon>定时任务</span>
            <span>${t.name}</span>
            ${t.expired ? html`<span class="badge off">已过期</span>`
              : t.enabled ? html`<span class="badge ok">启用</span>`
              : html`<span class="badge off">停用</span>`}
          </div>
          <div class="row-meta">${describeSchedule(t)}</div>
          <div class="row-meta">下次：${fmtTime(t.next_run_at)} · 上次：${fmtTime(t.last_run_at)}</div>
          <div class="row-meta">${t.instruction.length > 120 ? `${t.instruction.slice(0, 120)}…` : t.instruction}</div>
        </div>
        <div class="row-actions">
          <button class="btn" type="button" @click=${() => this._openEditTask(t)}>编辑</button>
          ${t.expired ? nothing : html`
            <button class="btn" type="button" @click=${() => this._toggleTask(t, !t.enabled)}>
              ${t.enabled ? "停用" : "启用"}
            </button>`}
          <button class="btn danger" type="button" @click=${() => { this._deleteId = t.id; }}>删除</button>
        </div>
      </div>`;
  }

  private _renderRunRow(r: AutomationRun, actions: boolean) {
    return html`
      <div class="row run">
        <div class="row-main">
          <div class="row-title">
            <span class="kind-tag"><doclens-icon name="history"></doclens-icon>运行</span>
            <span>${r.title || r.id}</span>
            <span class="badge">${ORIGIN_LABEL[r.origin] ?? r.origin}</span>
            <span class="badge ${r.status === "running" ? "ok" : r.status === "queued" ? "" : "off"}">
              ${STATUS_LABEL[r.status] ?? r.status}
            </span>
          </div>
          <div class="row-meta">
            创建 ${fmtTime(r.created_at)}${r.started_at ? ` · 开始 ${fmtTime(r.started_at)}` : ""}${r.finished_at ? ` · 结束 ${fmtTime(r.finished_at)}` : ""}
          </div>
          ${r.error ? html`<div class="row-meta danger">${r.error}</div>` : nothing}
          ${r.mail_subject ? html`<div class="row-meta">邮件主题：${r.mail_subject}</div>` : nothing}
        </div>
        <div class="row-actions">
          ${r.session_id ? html`
            <button class="btn" type="button" @click=${() => this._openSession(r)}>查看会话</button>` : nothing}
          ${actions ? html`
            <button class="btn danger" type="button" @click=${() => this._stopRun(r)}>
              ${r.status === "queued" ? "取消" : "停止"}
            </button>` : nothing}
        </div>
      </div>`;
  }

  private _renderTaskDialog() {
    return html`
      <c-dialog ?open=${this._dialogOpen} minWidth=${520}
                @cancel=${() => { this._dialogOpen = false; }}
                @close=${() => { this._dialogOpen = false; }}>
        <div class="head"><h3>${this._editingId ? "编辑定时任务" : "新建定时任务"}</h3></div>
        <div class="dlg-body">
          <div class="field">
            <span class="field-label">名称</span>
            <input class="input" type="text" .value=${this._fName}
                   @input=${(e: Event) => { this._fName = (e.target as HTMLInputElement).value; }}>
          </div>
          <div class="field">
            <span class="field-label">任务指令（作为自动编排会话的首条消息）</span>
            <textarea class="textarea" rows="5" .value=${this._fInstruction}
                      @input=${(e: Event) => { this._fInstruction = (e.target as HTMLTextAreaElement).value; }}></textarea>
          </div>
          <div class="field">
            <span class="field-label">调度方式</span>
            <select class="select" .value=${this._fKind}
                    @change=${(e: Event) => { this._fKind = (e.target as HTMLSelectElement).value as ScheduleKind; }}>
              ${KINDS.map((k) => html`<option value=${k.value} ?selected=${this._fKind === k.value}>${k.label}</option>`)}
            </select>
          </div>
          ${this._fKind === "once" ? html`
            <div class="field">
              <span class="field-label">执行时间</span>
              <input class="input" type="datetime-local" .value=${this._fRunAt}
                     @input=${(e: Event) => { this._fRunAt = (e.target as HTMLInputElement).value; }}>
            </div>` : nothing}
          ${this._fKind === "daily" ? html`
            <div class="field">
              <span class="field-label">每天的时刻</span>
              <input class="input" type="time" .value=${this._fTime}
                     @input=${(e: Event) => { this._fTime = (e.target as HTMLInputElement).value; }}>
            </div>` : nothing}
          ${this._fKind === "weekly" ? html`
            <div class="form-grid">
              <div class="field">
                <span class="field-label">星期</span>
                <select class="select" .value=${String(this._fWeekday)}
                        @change=${(e: Event) => { this._fWeekday = Number((e.target as HTMLSelectElement).value); }}>
                  ${WEEKDAYS.map((label, idx) => html`<option value=${idx} ?selected=${this._fWeekday === idx}>${label}</option>`)}
                </select>
              </div>
              <div class="field">
                <span class="field-label">时刻</span>
                <input class="input" type="time" .value=${this._fTime}
                       @input=${(e: Event) => { this._fTime = (e.target as HTMLInputElement).value; }}>
              </div>
            </div>` : nothing}
          ${this._fKind === "hourly" ? html`
            <div class="field">
              <span class="field-label">每小时的第几分钟（0–59）</span>
              <input class="input" type="number" min="0" max="59" .value=${String(this._fMinute)}
                     @input=${(e: Event) => { this._fMinute = Number((e.target as HTMLInputElement).value); }}>
            </div>` : nothing}
          ${this._fKind === "interval" ? html`
            <div class="field">
              <span class="field-label">间隔（分钟）</span>
              <input class="input" type="number" min="1" .value=${String(this._fIntervalMinutes)}
                     @input=${(e: Event) => { this._fIntervalMinutes = Number((e.target as HTMLInputElement).value); }}>
            </div>` : nothing}
          <label style="display:flex;align-items:center;gap:6px;font-size:var(--cortex-fs-sm)">
            <input type="checkbox" .checked=${this._fEnabled}
                   @change=${(e: Event) => { this._fEnabled = (e.target as HTMLInputElement).checked; }}>
            启用
          </label>
          ${this._formError ? html`<div class="error-text">${this._formError}</div>` : nothing}
          <div class="dlg-actions">
            <button class="btn" type="button" @click=${() => { this._dialogOpen = false; }}>取消</button>
            <button class="btn primary" type="button" ?disabled=${this._saving} @click=${() => this._submitTask()}>
              ${this._saving ? "保存中…" : "保存"}
            </button>
          </div>
        </div>
      </c-dialog>`;
  }

  private _renderDeleteDialog() {
    const t = this._overview?.tasks.find((x) => x.id === this._deleteId);
    if (!t) return nothing;
    return html`
      <c-dialog ?open=${true} minWidth=${420}
                @cancel=${() => { this._deleteId = null; }}
                @close=${() => { this._deleteId = null; }}>
        <div class="head"><h3>删除「${t.name}」</h3></div>
        <p class="muted">删除后不再触发；已产生的运行记录与会话保留。</p>
        <div class="dlg-actions">
          <button class="btn" type="button" @click=${() => { this._deleteId = null; }}>取消</button>
          <button class="btn primary danger" type="button" @click=${() => this._confirmDelete()}>删除</button>
        </div>
      </c-dialog>`;
  }

  /** 任务 tab 的统一列表：走中的运行（运行中/排队中）+ 已配置的定时任务 + 历史运行，不分区域。 */
  private _renderTaskList() {
    const ov = this._overview;
    if (!ov) return html`<div class="empty">加载中…</div>`;
    const activeRuns = [...ov.running, ...ov.queued];
    // 单次任务已过期就不再显示（记录仍留在库里）
    const tasks = ov.tasks.filter((t) => !t.expired);
    const total = activeRuns.length + tasks.length + ov.recent.length;
    if (total === 0) return html`<div class="empty">还没有编排任务。点「新建任务」创建一条定时任务，或开启邮件轮询。</div>`;
    return html`
      <div class="task-list">
        ${activeRuns.map((r) => this._renderRunRow(r, true))}
        ${tasks.map((t) => this._renderTaskRow(t))}
        ${ov.recent.map((r) => this._renderRunRow(r, false))}
      </div>`;
  }

  private _renderConfigTab() {
    const ov = this._overview;
    return html`
      <section class="card">
        <div class="card-head"><h3>队列</h3></div>
        <div class="form-grid">
          <div class="field">
            <span class="field-label">最多同时运行的任务数</span>
            <input class="input" type="number" min="1" max="50" .value=${String(this._maxConcurrent)}
                   @input=${(e: Event) => { this._maxConcurrent = Number((e.target as HTMLInputElement).value); this._markSettingsDirty(); }}>
            <span class="field-hint">超出上限的触发进入排队，有空槽再执行</span>
          </div>
        </div>
      </section>

      <section class="card">
        <div class="card-head"><h3>邮件轮询</h3></div>
        ${ov && !ov.imap_configured ? html`
          <div class="muted">未配置 IMAP（全局 .env 的 IMAP_HOST / IMAP_USER / IMAP_PASSWORD）——邮件轮询不可启用。</div>` : nothing}
        <label style="display:flex;align-items:center;gap:6px;font-size:var(--cortex-fs-sm)">
          <input type="checkbox" .checked=${this._pollEnabled}
                 ?disabled=${!ov?.imap_configured}
                 @change=${(e: Event) => { this._pollEnabled = (e.target as HTMLInputElement).checked; this._markSettingsDirty(); }}>
          启用邮件轮询
          <span class="muted">（仅处理来自本人、主题含关键词的邮件；邮件正文作为一次性编排任务）</span>
        </label>
        <div class="form-grid">
          <div class="field">
            <span class="field-label">轮询间隔（秒，最小 60）</span>
            <input class="input" type="number" min="60" .value=${String(this._pollInterval)}
                   @input=${(e: Event) => { this._pollInterval = Number((e.target as HTMLInputElement).value); this._markSettingsDirty(); }}>
          </div>
          <div class="field">
            <span class="field-label">关键词（逗号分隔）</span>
            <input class="input" type="text" .value=${this._pollKeywords}
                   @input=${(e: Event) => { this._pollKeywords = (e.target as HTMLInputElement).value; this._markSettingsDirty(); }}>
          </div>
          <div class="field">
            <span class="field-label">拉取最近多少天的邮件</span>
            <input class="input" type="number" min="1" max="365" .value=${String(this._pollDays)}
                   @input=${(e: Event) => { this._pollDays = Number((e.target as HTMLInputElement).value); this._markSettingsDirty(); }}>
          </div>
        </div>
        <div class="row-actions">
          <button class="btn primary" type="button" ?disabled=${!this._settingsDirty} @click=${() => this._saveSettings()}>
            保存设置
          </button>
          ${this._settingsDirty ? html`<span class="muted">有未保存的修改</span>` : nothing}
        </div>
      </section>`;
  }

  render() {
    const ov = this._overview;
    return html`
      <header class="page-head">
        <h2>自动编排</h2>
        ${this._flash ? html`<span class="flash">${this._flash}</span>` : nothing}
        <span class="spacer"></span>
        <button class="btn" type="button" @click=${() => this._refresh()}>
          <doclens-icon name="refresh-cw"></doclens-icon>刷新
        </button>
        <button class="btn" type="button" @click=${() => this._close()}>关闭</button>
      </header>
      <nav class="tabs" role="tablist">
        <button type="button" role="tab" class=${this._tab === "tasks" ? "active" : ""}
                aria-selected=${this._tab === "tasks"} @click=${() => { this._tab = "tasks"; }}>
          已编排任务
        </button>
        <button type="button" role="tab" class=${this._tab === "config" ? "active" : ""}
                aria-selected=${this._tab === "config"} @click=${() => { this._tab = "config"; }}>
          配置
        </button>
      </nav>
      <div class="scroll">
        ${this._loadError ? html`<div class="error-text">${this._loadError}</div>` : nothing}
        ${this._tab === "tasks" ? html`
          <section class="card">
            <div class="card-head">
              <h3>编排任务</h3>
              <span class="muted">
                ${ov ? `运行中 ${ov.running.length} · 排队 ${ov.queued.length} · 定时 ${ov.tasks.filter((t) => !t.expired).length}` : ""}
              </span>
              <span class="spacer"></span>
              <button class="btn primary" type="button" @click=${() => this._openNewTask()}>
                <doclens-icon name="plus"></doclens-icon>新建任务
              </button>
            </div>
            ${this._renderTaskList()}
          </section>` : nothing}
        ${this._tab === "config" ? this._renderConfigTab() : nothing}
      </div>
      ${this._dialogOpen ? this._renderTaskDialog() : nothing}
      ${this._deleteId ? this._renderDeleteDialog() : nothing}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "automation-view": AutomationView;
  }
}
