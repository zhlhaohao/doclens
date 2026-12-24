import { LitElement, html, css } from "lit";
import { customElement, state } from "lit/decorators.js";

import { store, actions } from "./state/store";
import {
  applySessionRestore,
  installSessionMemoryWriter,
} from "./state/session-persistence";
import type { ViewId } from "./state/types";
import { router } from "./router/router";
import { getStatus } from "./api/status";
import { setUnauthorizedHandler } from "./api/client";
import { getAuthStatus } from "./api/auth";
import { WORKDIR_SWAP_FAILED_EVENT } from "./utils/events";

import "./components/activity-bar";
import "./components/tab-bar";
import "./components/welcome-pane";
import "./components/focus-header";
import "./components/history-list";
import "./components/history-item";
import "./components/input-box";
import "./components/file-card";
import "./components/search-results";
import "./components/preview-pane";
import "./components/chat-message";
import "./components/chat-tool-trace";
import "./components/chat-stream";
import "./views/search-view";
import "./views/chat-view";
import "./views/settings-view";
import "./views/files-view";
import "./views/diary-view";
import "./views/automation-view";
import "./views/login-view";
import "./components/app-bar";
import "./components/reindex-dialog";
import "./components/pull-refresh-indicator";
import "./components/spinner";
import "./components/update-overlay";
import { PullToRefreshController } from "./utils/pull-to-refresh";
import { startWatchStream, stopWatchStream } from "./watch-stream";
import {
  loadPendingUpdate,
  clearPendingUpdate,
  PENDING_UPDATE_MAX_AGE_MS,
} from "./utils/update-pending";
import { getUpdateResult } from "./api/update";

@customElement("cortex-app")
export class CortexApp extends LitElement {
  static styles = css`
    :host {
      display: flex;
      flex-direction: column;
      height: 100dvh;
      overflow: hidden;
      background: var(--cortex-bg);
    }
    .app-body {
      flex: 1;
      display: flex;
      flex-direction: row;
      min-height: 0;
    }
    .main {
      flex: 1;
      display: flex;
      flex-direction: column;
      min-width: 0;
      min-height: 0;
      position: relative;
    }
    /* keep-alive：各 view 常驻 DOM，用 [hidden] 切换显隐。
       各 view 自身 :host { display:flex } 与 UA [hidden]{display:none}
       特异度相同会覆盖掉 hidden，这里用 !important 压住，确保隐藏生效。 */
    .main > [hidden] { display: none !important; }
    /* 设置页覆盖 app-bar 以下全屏（移动端隐藏底部 tab-bar） */
    .app-body > [hidden] { display: none !important; }
    /* 移动端：纵向布局（activity-bar 隐藏，tab-bar 在底部） */
    @media (max-width: 1023px) {
      .app-body { flex-direction: column; }
    }
    /* ADR-0043 切换窗口遮罩：工作目录热切换进行中全屏阻塞，
       等 SSE workdir_swapped / workdir_swap_failed 终态。 */
    .swap-overlay {
      position: fixed;
      inset: 0;
      z-index: var(--cortex-z-modal);
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: var(--cortex-space-4);
      background: rgba(255, 255, 255, 0.85);
      backdrop-filter: blur(2px);
      font-family: var(--cortex-font);
      color: var(--cortex-text);
    }
    .swap-overlay .msg { font-size: var(--cortex-fs-md); font-weight: 600; }
    .swap-overlay .sub {
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text-muted);
      font-family: var(--cortex-font-mono);
      word-break: break-all;
      max-width: 80vw;
    }
  `;

  private _unsubscribe?: () => void;
  private _unsubAuth?: () => void;
  private _unsubMemory?: () => void;
  /** 主界面轮询/状态是否已启动（登录前不启动，登录成功后由订阅触发一次） */
  private _mainStarted = false;
  /** keep-alive：已挂载过的 view 集合。首次访问某 view 才挂载，之后常驻 DOM
   *  用 [hidden] 切换，view 实例不销毁 → 本地状态（预览内容/滚动位置/草稿等）保留。 */
  @state() private _mountedViews = new Set<ViewId>();
  /** ADR-0043 切换窗口遮罩：null = 未在切换；否则显示目标目录。 */
  @state() private _swapTarget: string | null = null;
  /** ADR-0139 升级中遮罩：null = 未在升级；否则 {target, logPath}。
   *  与 _swapTarget 并列而非复用：两者互斥（升级期间无切换），但语义不同。 */
  @state() private _updateOv: { target: string; logPath: string } | null = null;
  /** 移动端下拉刷新：全局手势管理（指示器渲染在 .main 内）。
   *  构造时 addController 自注册；指示器 getter 惰性查询 renderRoot。 */
  private _ptr: PullToRefreshController = new PullToRefreshController(
    this,
    () => this.renderRoot.querySelector("ptr-indicator"),
  );

  protected willUpdate() {
    // 首次访问某 view 时才加入挂载集合（惰性：未访问的 view 不触发其 connectedCallback 副作用）
    const view = store.getState().view;
    if (view !== "login" && !this._mountedViews.has(view)) {
      this._mountedViews = new Set(this._mountedViews).add(view);
    }
  }

  connectedCallback() {
    super.connectedCallback();
    // 预览页技能工具箱（preview-pane 发起）：统一建技能会话并切 chat——
    // composed 事件从任意视图的 preview-pane 冒泡直达，宿主视图零改动
    this.addEventListener("skill-chat", this._onSkillChat as EventListener);
    // 会话恢复先于路由/写入器：恢复值落 store 后各 view 挂载时可见；
    // 上次主视图作为 hash 为空时的路由 fallback（URL 显式 hash 优先）
    const restored = applySessionRestore();
    // 启动 URL ↔ store 双向同步：初始 hash 规范化 + 订阅 hashchange
    router.init(restored?.view);
    // 集中持久化四 tab 的最后选择（目录/选中/关键词/会话/子tab/日期/view）
    this._unsubMemory = installSessionMemoryWriter();
    // 订阅 store —— view 切换时触发重新渲染
    this._unsubscribe = store.subscribe(() => this.requestUpdate());
    // 401 统一处理：除登录页外，任何请求 401 → 跳登录页
    setUnauthorizedHandler(() => {
      if (store.getState().view !== "login") {
        actions.setAuthState({ authenticated: false });
        router.navigate("login");
      }
    });
    // 登录成功（authenticated false→true）后启动主界面轮询（幂等）
    this._unsubAuth = store.subscribeSelector(
      (s) => s.auth.authenticated,
      (authed) => { if (authed) this._startMain(); },
    );
    // ADR-0043：工作目录热切换 SSE 终态——成功即整页 reload（切换即重载，
    // 一切状态天然重置）；失败已回滚则解锁遮罩 + 提示。
    window.addEventListener("cortex:workdir-swapped", this._onWorkdirSwapped as EventListener);
    window.addEventListener(WORKDIR_SWAP_FAILED_EVENT, this._onWorkdirSwapFailed as EventListener);
    window.addEventListener("cortex:workdir-swap-start", this._onWorkdirSwapStart as EventListener);
    // ADR-0139：关于弹窗 apply 成功 → 挂升级遮罩（本页随后会被更新器杀掉）
    window.addEventListener("cortex:update-started", this._onUpdateStarted as EventListener);
    // 启动时探测登录闸门：需要登录且未认证 → 只渲染登录页，不启动轮询
    void this._probeAuth();
    // ADR-0139 跨重启对账：上一轮页面在升级中被杀，localStorage 留有标记 →
    // 新实例起来后对账状态文件 → 弹结果 → 清标记。不依赖登录态（结果与本机相关）。
    void this._reconcileUpdate();
  }

  private _onUpdateStarted = (e: Event) => {
    const d = (e as CustomEvent).detail as { target: string; logPath: string };
    this._updateOv = { target: d.target, logPath: d.logPath };
  };

  /** 升级后对账（启动一次）：标记存在且未过期 → 查 /api/update/result。
   *  - ok：toast「已更新到 X」；failed/stale：toast 错误 + 日志路径；
   *  - pending：更新器还在跑（极少：页面比 agent 先回来）→ 重挂遮罩继续等。
   *  任何终态都清标记；请求失败（开发态 404 / 老后端）也清标记防死循环。 */
  private async _reconcileUpdate(): Promise<void> {
    const pending = loadPendingUpdate();
    if (!pending) return;
    if (Date.now() - pending.startedAt > PENDING_UPDATE_MAX_AGE_MS) {
      clearPendingUpdate();
      return;
    }
    try {
      const r = await getUpdateResult();
      if (r.status === "pending") {
        this._updateOv = { target: pending.target, logPath: r.log_path ?? "" };
        return;
      }
      if (r.status === "ok") {
        this._toast(`已更新到 ${r.message || pending.target}`, "success", 8000);
      } else if (r.status === "failed" || r.status === "stale") {
        const why = r.status === "stale" ? "更新器未完成（可能被中断）" : (r.message ?? "").slice(0, 160);
        this._toast(`更新失败（仍为旧版本）：${why}`, "error", 12000);
      }
    } catch {
      /* 后端无此端点（老版本/开发态）：清标记即可 */
    }
    clearPendingUpdate();
  }

  private _toast(msg: string, level: "success" | "error", ms: number): void {
    const stack = document.querySelector("app-bar")?.shadowRoot?.querySelector("toast-stack") as
      (HTMLElement & { pushToast?: (m: string, l?: string, d?: number) => void }) | null | undefined;
    stack?.pushToast?.(msg, level, ms);
  }

  private _onWorkdirSwapped = () => {
    window.location.reload();
  };

  private _onWorkdirSwapStart = (e: Event) => {
    const detail = (e as CustomEvent).detail as { target?: string };
    this._swapTarget = detail?.target ?? "";
  };

  private _onWorkdirSwapFailed = (e: Event) => {
    this._swapTarget = null;
    const detail = (e as CustomEvent).detail as { error?: string };
    // toast 走 app-bar 内的 toast-stack（全局唯一实例）
    const stack = document.querySelector("app-bar")?.shadowRoot?.querySelector("toast-stack") as
      (HTMLElement & { pushToast?: (m: string, l?: string, d?: number) => void }) | null | undefined;
    stack?.pushToast?.(`切换工作目录失败（已回到原目录）：${detail?.error ?? "未知错误"}`, "error", 6000);
  };

  /** ADR-0043 遮罩显隐：本页发起的切换走 swap-start 事件；其他标签页/设备的
   *  并发切换经 /api/status 的 swap.swapping 补偿（_loadStatus 每次拉取时同步）。 */

  private async _probeAuth() {
    try {
      const s = await getAuthStatus();
      actions.setAuthState({
        required: s.required,
        authenticated: s.authenticated,
        hasPassword: s.has_password,
      });
      if (s.required && !s.authenticated) {
        router.navigate("login");
        return;
      }
    } catch {
      // 探测失败按免登录处理（后端异常时不把用户锁在门外）
      actions.setAuthState({ required: false, authenticated: true });
    }
    this._startMain();
  }

  private _startMain() {
    if (this._mainStarted) return;
    this._mainStarted = true;
    // 启动 watcher 状态 SSE 订阅（/api/watch/events，状态变化实时下发）
    startWatchStream();
    // 拉取一次 /api/status：
    //  - 模型名给 chat-view 渲染「思考中」用；
    //  - workdir / indexed_docs / file_types 给 welcome-pane（onboarding）渲染底部胶囊。
    // 失败静默：这些字段非关键，不阻塞 UI。
    void this._loadStatus();
  }

  private async _loadStatus() {
    try {
      const s = await getStatus();
      actions.setStatus(s);
      // ADR-0043：他端发起切换的补偿——status.swap.swapping 同步遮罩
      // （本页发起的切换由 swap-start 事件先行置位，此处同值覆盖无害）
      if (s.swap?.swapping) {
        this._swapTarget = s.swap.target ?? "";
      }
      // 同步状态在 SSE 首推到达前先填一次初值（SSE status 快照会持续覆盖）
      if (s.sync !== undefined) actions.setSyncStatus(s.sync ?? null);
      // 日记守卫补偿（ADR-0030 D3）：status 迟到窗口内可能已落在 diary 视图
      // （URL 直达且 enabled 未知时放行）——enabled 明确为 false 时纠正到 files
      if (s.diary_enabled === false && store.getState().view === "diary") {
        router.navigate("files");
      }
    } catch {
      /* 静默失败：模型名 / workdir 非关键 */
    }
  }

  disconnectedCallback() {
    this.removeEventListener("skill-chat", this._onSkillChat as EventListener);
    window.removeEventListener("cortex:workdir-swapped", this._onWorkdirSwapped as EventListener);
    window.removeEventListener(WORKDIR_SWAP_FAILED_EVENT, this._onWorkdirSwapFailed as EventListener);
    window.removeEventListener("cortex:workdir-swap-start", this._onWorkdirSwapStart as EventListener);
    window.removeEventListener("cortex:update-started", this._onUpdateStarted as EventListener);
    this._unsubscribe?.();
    this._unsubAuth?.();
    this._unsubMemory?.();
    setUnauthorizedHandler(null);
    // 停止 watcher 状态 SSE 订阅
    stopWatchStream();
    super.disconnectedCallback();
  }

  /** 预览页技能工具箱确认（skill-chat 事件）：重置 chat 态 → pending
   *  技能消息 → 走 router 切 chat（与 files 页工具箱同一条收尾链路）。 */
  private _onSkillChat = (e: CustomEvent<{ message: string; title: string }>) => {
    actions.setChatState({ state: "initial", currentSession: null, messages: [], streaming: false, lastError: null });
    actions.setPendingSkillChat({
      message: e.detail.message,
      title: e.detail.title,
      isSkill: true,
    });
    router.navigate("chat");
  };

  private _navigate(e: CustomEvent<{ view: ViewId; scope?: "local" | "global" }>) {
    // URL 是 view 的唯一真相源：通过 router 写 hash，hashchange 监听器再同步 store
    router.navigate(e.detail.view);
    if (e.detail.view === "settings" && e.detail.scope) {
      // scope 不进 URL（用户已确认"仅 tab 子路径"），仍走 store
      actions.setSettingsScope(e.detail.scope);
    }
    // 下拉刷新手势按当前激活 view 路由，切换时丢弃进行中的候选手势
    this._ptr.hostRequestUpdate();
  }

  private _renderView() {
    const view = store.getState().view;
    // keep-alive：已挂载的 view 全部常驻 DOM，用 [hidden] 切换；
    // 未挂载的（首次未访问）不输出，保持惰性。
    return html`
      ${this._mountedViews.has("search") ? html`<search-view ?hidden=${view !== "search"}></search-view>` : null}
      ${this._mountedViews.has("chat") ? html`<chat-view ?hidden=${view !== "chat"}></chat-view>` : null}
      ${this._mountedViews.has("files") ? html`<files-view ?hidden=${view !== "files"}></files-view>` : null}
      ${this._mountedViews.has("diary") ? html`<diary-view ?hidden=${view !== "diary"}></diary-view>` : null}
      ${this._mountedViews.has("settings") ? html`<settings-view ?hidden=${view !== "settings"}></settings-view>` : null}
      ${this._mountedViews.has("automation") ? html`<automation-view ?hidden=${view !== "automation"}></automation-view>` : null}
    `;
  }

  render() {
    const view = store.getState().view;
    // 日记 tab 显隐事实源（ADR-0030 D1/D2）：status.diary_enabled，未知（status
    // 未返回）按启用渲染——迟到窗口由 _loadStatus 补偿纠正
    const diaryEnabled = store.getState().status?.diary_enabled ?? true;
    // 登录页全屏独占：不渲染 app-bar / activity-bar / tab-bar / reindex-dialog
    if (view === "login") {
      return html`<login-view></login-view>`;
    }
    return html`
      <app-bar
        @navigate=${this._navigate}
      ></app-bar>
      <div class="app-body">
        <activity-bar .active=${view} .diaryEnabled=${diaryEnabled} @navigate=${this._navigate}></activity-bar>
        <div class="main">
          ${this._renderView()}
          <ptr-indicator role="status" aria-live="polite"></ptr-indicator>
        </div>
        <tab-bar .active=${view} .diaryEnabled=${diaryEnabled} @navigate=${this._navigate} ?hidden=${view === "settings" || view === "automation"}></tab-bar>
      </div>
      <reindex-dialog></reindex-dialog>
      ${this._updateOv !== null
        ? html`<update-overlay .target=${this._updateOv.target} .logPath=${this._updateOv.logPath}></update-overlay>`
        : null}
      ${this._swapTarget !== null ? html`
        <div class="swap-overlay" role="alert" aria-live="assertive">
          <c-spinner size="32" border="3" duration="0.9"></c-spinner>
          <div class="msg">正在切换工作目录…</div>
          ${this._swapTarget ? html`<div class="sub">${this._swapTarget}</div>` : null}
        </div>
      ` : null}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "cortex-app": CortexApp;
  }
}
