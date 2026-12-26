/** 升级中全屏遮罩（ADR-0139）——跨重启对账的唯一前端载体。
 *
 * 为什么是独立组件而不是 app.ts 里的 div：它有自己的生命周期——
 * ① 挂载即开始轮询 /api/health；② 本进程被杀期间请求全部失败，要**静默**
 *    （不能走全局 401/SSE 错误 toast）；③ 新实例起来后比对 version 与
 *    target → 整页 reload 让新 bundle 生效 → 由 app.ts 启动对账弹结果。
 *
 * 阶段文案由探测结果驱动，不靠进度事件（没有进度事件可依赖）：
 *   旧实例还活着 → 「正在停止服务」；请求失败 → 「正在安装」；
 *   新版本应答 → 「重启完成」→ reload。超 15 分钟无终态 → 提示手动处理。 */
import { LitElement, html, css } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import "./spinner";

export type UpdateOverlayPhase = "stopping" | "installing" | "restarted" | "timeout";

const POLL_MS = 3000;
const MAX_WAIT_MS = 15 * 60 * 1000;

@customElement("update-overlay")
export class UpdateOverlay extends LitElement {
  static styles = css`
    :host {
      position: fixed;
      inset: 0;
      z-index: var(--cortex-z-modal);
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: var(--cortex-space-4);
      background: var(--cortex-bg);
      font-family: var(--cortex-font);
      color: var(--cortex-text);
    }
    .msg {
      font-size: var(--cortex-fs-md);
      font-weight: 600;
    }
    .sub {
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text-muted);
      font-family: var(--cortex-font-mono);
      word-break: break-all;
      max-width: 80vw;
      text-align: center;
    }
    .err {
      color: var(--cortex-danger);
    }
  `;

  /** 目标版本（apply 返回的 target） */
  @property() target = "";
  /** 更新器日志路径（失败时展示给用户） */
  @property() logPath = "";

  @state() private _phase: UpdateOverlayPhase = "stopping";
  @state() private _startedAt = Date.now();

  private _timer: number | null = null;
  private _firstFailureAt: number | null = null;

  connectedCallback(): void {
    super.connectedCallback();
    this._startedAt = Date.now();
    this._timer = window.setInterval(() => void this._poll(), POLL_MS);
    void this._poll();
  }

  disconnectedCallback(): void {
    if (this._timer !== null) window.clearInterval(this._timer);
    super.disconnectedCallback();
  }

  private get _elapsed(): number {
    return Date.now() - this._startedAt;
  }

  /** 轮询 health：失败 → 本进程已死（installing）；成功且 version==target →
   *  restarted；成功但 version 仍是旧的 → 旧实例还活着（stopping）。 */
  private async _poll(): Promise<void> {
    if (this._phase === "timeout") return;
    if (this._elapsed > MAX_WAIT_MS) {
      this._phase = "timeout";
      if (this._timer !== null) window.clearInterval(this._timer);
      return;
    }
    let version: string | null = null;
    let res: Response | null = null;
    try {
      res = await fetch("/api/health", { cache: "no-store", signal: AbortSignal.timeout(4000) });
      if (res.ok) {
        version = ((await res.json()) as { version?: string }).version ?? null;
      }
    } catch {
      version = null;
    }
    if (version === null) {
      // 第一波失败先别急着报「安装」：可能是旧实例正在优雅退出
      if (this._firstFailureAt === null) this._firstFailureAt = Date.now();
      const deadFor = Date.now() - this._firstFailureAt;
      if (deadFor > 2500) this._phase = "installing";
      // 旧端口已死且新实例可能跳了端口（发行版端口冲突递增，ADR-0044）：
      // 旧端口持续失败 >10s 后扫邻近端口找新实例（Linux 无窗口场景尤其需要，
      // 2026-12-26 腾讯云：7060 → 7061，前端一直轮询 7060 永远等不到）
      if (deadFor > 10_000) {
        const moved = await this._findMovedInstance();
        if (moved) {
          window.location.href = moved;
          return;
        }
      }
      return;
    }
    this._firstFailureAt = null;
    if (this.target && version === this.target) {
      this._phase = "restarted";
      // 让新 bundle 生效：**先卸 SW 缓存再 reload**。SW 的 HTML 策略是 network-first
      // 失败回退缓存——升级窗口里若新实例短暂不可达，reload 会拿到缓存的旧 index.html
      // 并复活整套旧前端（2026-12-26 真机：升到 dev48 后页面回退到没有「检查更新」
      // 按钮的老版本）。卸载后 reload 直连后端拿新 HTML；新 SW 会在页面加载后重新注册。
      setTimeout(() => void this._hardReload(), 600);
      return;
    }
    this._phase = "stopping";
  }

  /** 卸 Service Worker + 清本应用 caches 后整页 reload：确保拿到新 HTML 而不是缓存旧版。
   *  只清 doclens 自己的缓存，不碰同 origin 其他应用；失败也 reload，不能卡在遮罩。 */
  private async _hardReload(): Promise<void> {
    try {
      const regs = await navigator.serviceWorker?.getRegistrations?.();
      await Promise.all((regs ?? []).map((r) => r.unregister().catch(() => {})));
      const keys = await caches.keys();
      await Promise.all(keys.filter((k) => k.startsWith("doclens-static-")).map((k) => caches.delete(k).catch(() => false)));
    } catch {
      /* 无 SW / 无 caches API：直接 reload */
    }
    window.location.reload();
  }

  /** 旧端口已死，扫邻近端口找跳过去的新实例。找到且 version 匹配 target → 返回新 URL；
   *  找不到返回 null（继续等）。扫描范围：当前端口 +1..+20（发行版递增上限 ADR-0044）。 */
  private async _findMovedInstance(): Promise<string | null> {
    const port = Number(window.location.port) || 8000;
    for (let p = port + 1; p <= port + 20; p++) {
      try {
        const res = await fetch(`http://${window.location.hostname}:${p}/api/health`,
          { cache: "no-store", signal: AbortSignal.timeout(1500) });
        if (!res.ok) continue;
        const d = (await res.json()) as { version?: string; dev?: boolean };
        if (d.version && (!this.target || d.version === this.target)) {
          return `http://${window.location.hostname}:${p}/`;
        }
      } catch {
        /* 该端口没有实例 */
      }
    }
    return null;
  }

  render() {
    const p = this._phase;
    const msg =
      p === "stopping"
        ? "正在停止服务…"
        : p === "installing"
          ? "正在安装新版本…"
          : p === "restarted"
            ? "重启完成，正在刷新…"
            : "未能自动完成升级";
    const sub =
      p === "timeout"
        ? html`<div class="sub err">
            等待超过 15 分钟。请手动重启 doclens；若版本未变，查看日志：
            <br />${this.logPath || "<数据目录>/logs/update.log"}
          </div>`
        : html`<div class="sub">${this.target ? `目标版本 ${this.target} · ` : ""}升级期间所有实例暂停服务</div>`;
    return html`
      ${p !== "restarted" && p !== "timeout"
        ? html`<c-spinner size="32" border="3" duration="0.9"></c-spinner>`
        : null}
      <div class="msg" role="status" aria-live="polite">${msg}</div>
      ${sub}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "update-overlay": UpdateOverlay;
  }
}
