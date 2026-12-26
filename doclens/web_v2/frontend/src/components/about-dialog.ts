import { LitElement, html, css } from "lit";
import { dialogHeadStyles } from "../styles/dialog-frame";
import { buttonBaseStyles, buttonRowStyles } from "../styles/button-styles";
import { customElement, property, state } from "lit/decorators.js";
import { checkUpdate, applyUpdate, UpdateApiError } from "../api/update";
import type { UpdateCheck } from "../api/update";
import { savePendingUpdate } from "../utils/update-pending";
import { measureNetworkSpeed } from "../api/network";
import type { NetworkSpeedResult, NetworkTestProgress } from "../api/network";
import "./c-dialog";
import "./icon";

/** 运行情况快照（/api/health.runtime，ADR-0037；rss_mb psutil 缺席为 null） */
interface RuntimeVitals {
  uptime_sec: number;
  rss_mb: number | null;
  threads: number;
  objects: number;
  errors: number;
  gc_collections: number;
}

/** 「关于」对话框：显示 doclens / planify / treesearchlib 三个包版本号；
 * 开发模式（后端 /api/health 返回 dev=true，源码树运行）附加调试信息：
 * - doclens 版本：health.version（发行版 = pip 安装的包版本号；
 *   开发版 = 源码树 pyproject）；planify / treesearchlib 版本同理，
 *   取 health.planify_version / health.treesearch_version（各包 __version__）
 * - 前端构建：vite define 注入的 __BUILD_INFO__（git hash · 构建时间）
 * - 当前 bundle：performance 资源里 index.[hash].js 的文件名——与磁盘
 *   static/assets/ 对比即可发现 SW 缓存旧版本（SW 旧缓存多次挡住验证）
 * - 后端代码状态：代码 mtime vs 进程启动时间（改了代码没重启检测）
 * Esc / 点遮罩 / 关闭按钮 → 派发 close。 */
@customElement("about-dialog")
export class AboutDialog extends LitElement {
  static styles = [dialogHeadStyles, buttonBaseStyles, buttonRowStyles, css`
    .body {
      padding: var(--cortex-space-4) var(--cortex-space-6) var(--cortex-space-6);
      font-family: var(--cortex-font-mono);
      font-size: var(--cortex-fs-sm);
      display: flex;
      flex-direction: column;
      gap: var(--cortex-space-3);
    }
    .row {
      display: flex;
      flex-direction: column;
      gap: 2px;
    }
    .row .label {
      font-family: var(--cortex-font);
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-muted);
    }
    .row .value {
      color: var(--cortex-text);
      word-break: break-all;
    }
    .row .value.ok {
      color: var(--cortex-success);
    }
    .row .value.err {
      color: var(--cortex-danger);
    }
    .row .value.sub {
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-muted);
    }
    /* SW 缓存旧 bundle 是高频坑：当前 bundle 行做视觉强调 */
    .row.stale-hint .value {
      font-weight: 600;
    }
    /* 运行情况分区（ADR-0037）：2×3 紧凑网格，等宽数字 */
    .vitals {
      display: flex;
      flex-direction: column;
      gap: var(--cortex-space-2, 6px);
    }
    .vitals-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: var(--cortex-space-2, 6px) var(--cortex-space-4, 12px);
    }
    .vital {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: var(--cortex-space-2, 6px);
      min-width: 0;
    }
    .vital-k {
      font-family: var(--cortex-font);
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-muted);
      white-space: nowrap;
    }
    .vital-v {
      font-family: var(--cortex-font-mono);
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text);
      font-variant-numeric: tabular-nums;
    }
    .vital-v.err {
      color: var(--cortex-danger);
    }
    .err {
      color: var(--cortex-danger);
    }
    /* doclens 版本行：版本号 + 右侧更新状态/按钮 同一行 */
    .version-line {
      display: flex;
      align-items: center;
      gap: var(--cortex-space-3);
      min-width: 0;
      flex-wrap: wrap;
    }
    .version-line .value {
      white-space: nowrap;
    }
    .version-line .msg {
      font-family: var(--cortex-font);
      font-size: var(--cortex-fs-sm);
      word-break: break-all;
    }
    .version-line .msg.ok {
      color: var(--cortex-success);
    }
    .version-line .msg.err {
      color: var(--cortex-danger);
    }
    .version-line .msg.new {
      color: var(--cortex-text);
      font-weight: 600;
    }
    .upd-btn {
      font-size: var(--cortex-fs-xs);
      padding: 2px 10px;
    }
    .network-test {
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: var(--cortex-space-2);
      border-top: 1px solid var(--cortex-border);
      padding-top: var(--cortex-space-3);
      font-family: var(--cortex-font);
    }
    .network-test .controls {
      display: flex;
      align-items: center;
      gap: var(--cortex-space-2);
    }
    .network-test button {
      font-size: var(--cortex-fs-xs);
      padding: 4px 12px;
      white-space: nowrap;
    }
    .network-test .status {
      font-family: var(--cortex-font);
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-muted);
    }
    .network-test .metrics {
      display: flex;
      align-items: center;
      gap: var(--cortex-space-2);
      white-space: nowrap;
      font-family: var(--cortex-font-mono);
      font-size: var(--cortex-fs-xs);
    }
    .network-test .metrics > span {
      display: inline-flex;
      align-items: center;
      gap: 3px;
    }
    .network-test .metrics doclens-icon {
      color: var(--cortex-text-muted);
      font-size: var(--cortex-fs-sm);
    }
    .network-test .error {
      color: var(--cortex-danger);
    }
  `];

  @property({ type: Boolean, reflect: true })
  open = false;

  @state() private _health: {
    version: string;
    planify_version?: string;
    treesearch_version?: string;
    dev: boolean;
    started_at?: string;
    code_mtime?: string;
    runtime?: RuntimeVitals;
  } | null = null;
  @state() private _healthError = false;
  /** 运行情况轮询 timer（弹窗 open 期间 5s 一刷，ADR-0037） */
  private _pollTimer: number | null = null;

  // ---- 检查更新（ADR-0139）：idle → checking → uptodate | available | error → applying
  @state() private _updState:
    | "idle"
    | "checking"
    | "uptodate"
    | "available"
    | "error"
    | "applying"
    | "applyError" = "idle";
  @state() private _updInfo: UpdateCheck | null = null;
  @state() private _updError = "";
  @state() private _confirmOpen = false;

  @state() private _networkStep: NetworkTestProgress | null = null;
  @state() private _networkResult: NetworkSpeedResult | null = null;
  @state() private _networkError = "";

  private _networkHealthGeneration = 0;

  /** 后端 runtime 快照（/api/health.runtime；rss_mb psutil 缺席时为 null） */
  private _runtime(): RuntimeVitals | null {
    return this._health?.runtime ?? null;
  }

  /** 启动晚于代码最后修改 → 已加载最新；反之改了代码没重启（editable
   *  install 改源码立即生效的前提是重启进程）。「?」（扫描失败）视为未知。 */
  private get _codeState(): "fresh" | "stale" | "unknown" {
    const h = this._health;
    if (!h || !h.started_at || !h.code_mtime) return "unknown";
    if (h.started_at === "?" || h.code_mtime === "?") return "unknown";
    return h.code_mtime <= h.started_at ? "fresh" : "stale";
  }

  /** ISO 时间（UTC）→ 北京时区 `YYYY-MM-DD HH:mm:ss`。后端 API 保持
   *  UTC 标准输出，展示层统一转北京时间。 */
  private _fmtBeijing(iso?: string): string {
    if (!iso) return "?";
    const t = new Date(iso);
    if (Number.isNaN(t.getTime())) return iso;
    const p = new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit",
      hour12: false,
    }).formatToParts(t);
    const get = (k: string) => p.find((x) => x.type === k)?.value ?? "";
    return `${get("year")}-${get("month")}-${get("day")} ${get("hour")}:${get("minute")}:${get("second")}`;
  }

  connectedCallback(): void {
    super.connectedCallback();
    document.addEventListener("keydown", this._onKeydown);
  }

  disconnectedCallback(): void {
    this._stopPolling();
    document.removeEventListener("keydown", this._onKeydown);
    super.disconnectedCallback();
  }

  updated(changed: Map<string, unknown>) {
    if (changed.has("open")) {
      if (this.open) {
        this._loadHealth();
        // 运行情况 5s 轮询（ADR-0037）：打开期间持续刷新，关闭即清
        this._pollTimer = window.setInterval(
          () => {
        // 测速时不请求 health：既不干扰带宽测量，也不清空重绘弹窗信息。
        if (this._networkStep === null) void this._loadHealth();
      },
          5000,
        );
      } else {
        this._stopPolling();
        // 关闭即重置更新状态：下次打开回到「检查更新」，否则按钮消失、
        // 只剩上次的「已是最新」（applying 中途关掉除外——更新器已拉起，由遮罩接管）
        if (this._updState !== "applying") {
          this._updState = "idle";
          this._updInfo = null;
          this._updError = "";
        }
        this._confirmOpen = false;
      }
    }
  }

  private _stopPolling(): void {
    if (this._pollTimer !== null) {
      window.clearInterval(this._pollTimer);
      this._pollTimer = null;
    }
  }

  private _onKeydown = (e: KeyboardEvent): void => {
    if (this.open && e.key === "Escape") {
      e.preventDefault();
      this._close();
    }
  };

  private _close(): void {
    this.dispatchEvent(new CustomEvent("close", { bubbles: true, composed: true }));
  }

  /** 当前页面实际加载的入口 bundle 文件名（performance 资源表提取）。 */
  private _currentBundle(): string {
    const entries = performance.getEntriesByType("resource") as PerformanceResourceTiming[];
    const hit = entries
      .map((e) => e.name.split("/").pop() ?? "")
      .filter((n) => /^index\.[A-Za-z0-9_-]+\.js$/.test(n));
    return hit[0] ?? "未知";
  }

  private async _loadHealth(): Promise<void> {
    const generation = this._networkHealthGeneration;
    let data: {
      version?: string;
      planify_version?: string;
      treesearch_version?: string;
      dev?: boolean;
      started_at?: string;
      code_mtime?: string;
      runtime?: RuntimeVitals;
    };
    try {
      const res = await fetch("/api/health", { cache: "no-store" });
      if (!res.ok) throw new Error(String(res.status));
      data = await res.json();
    } catch {
      if (generation === this._networkHealthGeneration && this._networkStep === null) {
        this._healthError = true;
      }
      return;
    }
    // 测速前的在途 health 响应也不得覆盖快照：其结果已过期，且会触发整窗重绘。
    if (generation !== this._networkHealthGeneration || this._networkStep !== null) return;
    this._health = {
      version: data.version ?? "?",
      planify_version: data.planify_version,
      treesearch_version: data.treesearch_version,
      dev: data.dev ?? false,
      started_at: data.started_at,
      code_mtime: data.code_mtime,
      runtime: data.runtime,
    };
    this._healthError = false;
    // WebView 远程调试辅助（仅开发模式）
    if (this._health.dev) {
      console.info(
        `[about] 前端构建 ${__BUILD_INFO__} | bundle ${this._currentBundle()}`,
      );
    }
  }

  /** 秒数 → `X天 HH:MM:SS` / `HH:MM:SS` 运行时长。 */
  private _fmtUptime(sec: number): string {
    const d = Math.floor(sec / 86400);
    const h = Math.floor((sec % 86400) / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    const pad = (n: number) => String(n).padStart(2, "0");
    return d > 0 ? `${d}天 ${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(h)}:${pad(m)}:${pad(s)}`;
  }

  /** 对象/GC 大数千分位（1,234,567）。 */
  private _fmtNum(n: number): string {
    return n.toLocaleString("zh-CN");
  }

  private async _onNetworkTest(): Promise<void> {
    if (this._networkStep !== null) return;
    this._networkResult = null;
    this._networkError = "";
    this._networkStep = "latency";
    this._networkHealthGeneration += 1;
    this._stopPolling();
    try {
      this._networkResult = await measureNetworkSpeed((step) => {
        this._networkStep = step;
      });
    } catch (error) {
      this._networkError = error instanceof Error ? error.message : "测速失败，请重试";
    } finally {
      this._networkStep = null;
      if (this.open) {
        void this._loadHealth();
        this._pollTimer = window.setInterval(() => {
          if (this._networkStep === null) void this._loadHealth();
        }, 5000);
      }
    }
  }

  private _networkBox() {
    const result = this._networkResult;
    return html`
      <section class="network-test" aria-label="网络测速">
        <div class="metrics" aria-live="polite" title="浏览器 ↔ 后端；下载、上传各测试 4 MiB">
          <span aria-label="时延" title="时延：5 次 HTTP 空请求的最小往返时间">
            <doclens-icon name="timer" aria-hidden="true"></doclens-icon>${result ? `${result.latencyMs.toFixed(1)} ms` : "—"}
          </span>
          <span aria-label="下载带宽" title="下载带宽">
            <doclens-icon name="download" aria-hidden="true"></doclens-icon>${result ? `${result.downloadMbps.toFixed(1)} Mbps` : "—"}
          </span>
          <span aria-label="上传带宽" title="上传带宽">
            <doclens-icon name="upload" aria-hidden="true"></doclens-icon>${result ? `${result.uploadMbps.toFixed(1)} Mbps` : "—"}
          </span>
        </div>
        <div class="controls">
          <button class="plain" type="button"
            ?disabled=${this._networkStep !== null}
            @click=${this._onNetworkTest}>
            ${this._networkStep !== null ? "测速中…" : result || this._networkError ? "重新测速" : "开始测速"}
          </button>
          ${this._networkStep !== null
            ? html`<doclens-icon class="status" name="loader" role="status" aria-label="正在测速"></doclens-icon>`
            : this._networkError
              ? html`<span class="status error" role="alert" title=${this._networkError}>测速失败</span>`
              : null}
        </div>
      </section>
    `;
  }

  // ---- 检查更新（ADR-0139）----

  /** 发行版才有入口：dev=true（源码树）整块不渲染。 */
  private get _updateEnabled(): boolean {
    return !!this._health && !this._health.dev;
  }

  private async _onCheckUpdate(): Promise<void> {
    if (this._updState === "checking" || this._updState === "applying") return;
    this._updState = "checking";
    this._updError = "";
    try {
      const info = await checkUpdate();
      this._updInfo = info;
      if (info.error) {
        this._updState = "error";
        this._updError = info.error;
      } else if (info.has_update && info.latest) {
        this._updState = "available";
      } else {
        this._updState = "uptodate";
      }
    } catch (e) {
      this._updState = "error";
      this._updError = e instanceof Error ? e.message : String(e);
    }
  }

  private _openConfirm(): void {
    this._confirmOpen = true;
  }

  private _closeConfirm(): void {
    if (this._updState === "applying") return; // 已拉起更新器，不许关
    this._confirmOpen = false;
  }

  /** 用户确认升级：调 apply → 202 即写 localStorage 标记并广播给 app.ts
   *  切遮罩。**之后本页面随时会被杀**，所以标记必须在广播前落盘。 */
  private async _onApply(): Promise<void> {
    const target = this._updInfo?.latest;
    if (!target) return;
    this._updState = "applying";
    this._updError = "";
    try {
      const res = await applyUpdate(target);
      savePendingUpdate(res.target);
      // 关掉关于弹窗，遮罩由 app.ts 接管（modal 层）
      this._confirmOpen = false;
      this.dispatchEvent(
        new CustomEvent("cortex:update-started", {
          bubbles: true,
          composed: true,
          detail: { target: res.target, logPath: res.log_path },
        }),
      );
      this._close();
    } catch (e) {
      this._updState = "applyError";
      this._updError =
        e instanceof UpdateApiError ? `${e.message}` : e instanceof Error ? e.message : String(e);
    }
  }

  /** doclens 版本号右侧的更新状态/按钮。 */
  private _updateBox() {
    if (!this._updateEnabled) return null;
    const info = this._updInfo;
    let msg: unknown = null;
    switch (this._updState) {
      case "idle":
        return html`<button class="plain upd-btn" type="button" @click=${this._onCheckUpdate}>检查更新</button>`;
      case "checking":
        msg = html`<span class="msg">正在检查…</span>`;
        break;
      case "uptodate":
        msg = html`
          <span class="msg ok">已是最新</span>
          <button class="plain upd-btn" type="button" @click=${this._onCheckUpdate}>重新检查</button>
        `;
        break;
      case "available":
        msg = html`
          <span class="msg new" title=${info ? `当前 ${info.current} · 渠道 ${info.channel}` : ""}>有新版本 ${info?.latest}</span>
          <button class="primary upd-btn" type="button" @click=${this._openConfirm}>升级</button>
        `;
        break;
      case "error":
        msg = html`<span class="msg err" title=${this._updError}>检查失败</span>`;
        break;
      case "applying":
        msg = html`<span class="msg">正在启动更新器…</span>`;
        break;
      case "applyError":
        msg = html`
          <span class="msg err" title=${this._updError}>无法升级</span>
          <button class="plain upd-btn" type="button" @click=${this._onCheckUpdate}>重试</button>
        `;
        break;
    }
    return html`${msg}`;
  }

  /** 升级确认框：不可中断操作，二次确认 + 多实例提醒。 */
  private _confirmDialog() {
    if (!this._confirmOpen) return null;
    const info = this._updInfo;
    return html`
      <c-dialog ?open=${true} @cancel=${this._closeConfirm}>
        <div class="head">
          <h3>升级到 ${info?.latest}</h3>
          <button class="close-btn" aria-label="关闭" @click=${this._closeConfirm}>✕</button>
        </div>
        <div class="body">
          <div class="row">
            <span class="label">当前版本</span>
            <span class="value">${info?.current}</span>
          </div>
          <div class="row">
            <span class="label">更新渠道</span>
            <span class="value">${info?.channel === "dev" ? "dev（预发布）" : "正式"}</span>
          </div>
          <div class="row">
            <span class="label">影响</span>
            <span class="value sub">
              更新期间本机所有 doclens 实例都会重启（进行中的对话 / 派活会被中断），
              通常 1–3 分钟。完成后各实例按原端口与工作目录自动恢复。
            </span>
          </div>
        </div>
        <div class="actions">
          <button class="plain" type="button" @click=${this._closeConfirm}>取消</button>
          <button class="primary" type="button" @click=${this._onApply}>开始升级</button>
        </div>
      </c-dialog>
    `;
  }

  /** 三个包版本行：doclens / planify / treesearchlib。加载失败或进行中
   * 只在首行显示兜底；planify / treesearchlib 字段缺席（旧后端）不渲染。 */
  private _versionRows() {
    if (!this._health) {
      return html`<div class="row">
        <span class="label">doclens 版本</span>
        ${this._healthError
          ? html`<span class="value err">后端不可达</span>`
          : html`<span class="value">获取中…</span>`}
      </div>`;
    }
    const h = this._health;
    return html`
      <div class="row version-row">
        <span class="label">doclens 版本</span>
        <div class="version-line">
          <span class="value">${h.version}</span>
          ${this._updateBox()}
        </div>
      </div>
      ${h.planify_version
        ? html`<div class="row">
            <span class="label">planify 版本</span>
            <span class="value">${h.planify_version}</span>
          </div>`
        : null}
      ${h.treesearch_version
        ? html`<div class="row">
            <span class="label">treesearchlib 版本</span>
            <span class="value">${h.treesearch_version}</span>
          </div>`
        : null}
    `;
  }

  render() {
    if (!this.open) return html``;
    const rt = this._runtime();
    return html`
      <c-dialog ?open=${true} @cancel=${this._close}>
        <div class="head">
          <h3>关于</h3>
          <button class="close-btn" aria-label="关闭" @click=${this._close}>✕</button>
        </div>
        <div class="body">
          ${this._versionRows()}
          <div class="vitals" title="进程运行情况（每 5 秒刷新；错误数 = 本次运行累计）">
            <div class="vitals-grid">
              <div class="vital">
                <span class="vital-k">运行时长</span>
                <span class="vital-v">${rt ? this._fmtUptime(rt.uptime_sec) : "…"}</span>
              </div>
              <div class="vital">
                <span class="vital-k">内存</span>
                <span class="vital-v">${rt ? (rt.rss_mb !== null ? `${rt.rss_mb} MB` : "不可用") : "…"}</span>
              </div>
              <div class="vital">
                <span class="vital-k">线程</span>
                <span class="vital-v">${rt ? this._fmtNum(rt.threads) : "…"}</span>
              </div>
              <div class="vital">
                <span class="vital-k">对象</span>
                <span class="vital-v">${rt ? this._fmtNum(rt.objects) : "…"}</span>
              </div>
              <div class="vital">
                <span class="vital-k">错误</span>
                <span class="vital-v ${rt && rt.errors > 0 ? "err" : ""}">${rt ? this._fmtNum(rt.errors) : "…"}</span>
              </div>
              <div class="vital">
                <span class="vital-k">GC 回收</span>
                <span class="vital-v">${rt ? this._fmtNum(rt.gc_collections) : "…"}</span>
              </div>
            </div>
          </div>
          ${this._networkBox()}
          ${this._health?.dev
            ? html`
          <div class="row" title="git 提交 · 构建时刻（开发调试用）">
            <span class="label">前端构建</span>
            <span class="value">${__BUILD_INFO__}</span>
          </div>
          <div class="row stale-hint" title="与磁盘 static/assets/ 最新文件名对比，判断 SW 是否缓存了旧 bundle">
            <span class="label">当前 bundle</span>
            <span class="value">${this._currentBundle()}</span>
          </div>
          <div class="row" title="代码最后修改 vs 进程启动：改了代码没重启时警告">
            <span class="label">代码状态</span>
            ${this._codeState === "stale"
              ? html`<span class="value err">⚠ 代码修改晚于启动（有改动未重启）</span>`
              : this._codeState === "fresh"
                ? html`<span class="value ok">✓ 已加载最新</span>`
                : html`<span class="value">未知</span>`}
            <span class="value sub">代码 ${this._fmtBeijing(this._health.code_mtime)} · 启动 ${this._fmtBeijing(this._health.started_at)}</span>
          </div>`
            : null}
        </div>
        <div class="actions">
          <button class="primary" type="button" @click=${this._close}>关闭</button>
        </div>
      </c-dialog>
      ${this._confirmDialog()}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "about-dialog": AboutDialog;
  }
}
