/** 断流恢复与后台生成轮询控制器（AP-1 自 chat-view.ts 外迁）。
 *
 * 负责 ADR-0028 恢复态（generating 占位 + 5s 轮询 detail/trace 快照）与
 * 断网/手机后台冻结后的退避重试（5s→30s），以及会话库备份恢复（ADR-0047）
 * 后的会话存在性校验。视图只保留 _loadSession 与跨控制器状态衔接。
 */
import type { ReactiveController, ReactiveControllerHost } from "lit";

import { store, actions } from "../state/store";
import type { Session, ToolStep } from "../state/types";
import { fetchSessionDetail, fetchChatTrace } from "../api/sessions";

export const TAB_SESSION_KEY = "cortex.chat.tabSession";

export function tabSessionId(): string | null {
  try {
    return sessionStorage.getItem(TAB_SESSION_KEY);
  } catch {
    return null;
  }
}

export function markTabSession(id: string | null): void {
  try {
    if (id) sessionStorage.setItem(TAB_SESSION_KEY, id);
    else sessionStorage.removeItem(TAB_SESSION_KEY);
  } catch {
    /* sessionStorage 不可用时退化为不防多标签劫持 */
  }
}

export interface ChatRecoveryOptions {
  /** 重载会话（视图回调，须走实例 _loadSession 以兼容 spyOn）。 */
  loadSession: (s: Session) => Promise<void>;
  reloadHistory: () => Promise<void> | void;
  setHighlight: (id: string | null) => void;
  markTabSession: (id: string | null) => void;
  /** 返回当前本地 SSE AbortController（恢复判定需区分本地流在场与否）。 */
  hasAbortController: () => boolean;
  /** 会话库恢复后当前会话已消失时复位视图本地状态（预览/ask 等）。 */
  onSessionGone: () => void;
}

export class ChatRecoveryController implements ReactiveController {
  pollTimer?: number;
  private _pollItems = -1;
  private _pollTick = 0;
  retryTimer?: number;
  retryDelayMs = 5000;
  suppressLifecycleRecovery = false;


  private opts: ChatRecoveryOptions;

  constructor(host: ReactiveControllerHost, opts: ChatRecoveryOptions) {

    this.opts = opts;
    host.addController(this);
  }

  hostConnected(): void {
    window.addEventListener("cortex:sessions-restored", this._onSessionsRestored);
    document.addEventListener("visibilitychange", this._onConnectionOpportunity);
    window.addEventListener("pageshow", this._onConnectionOpportunity);
    window.addEventListener("online", this._onConnectionOpportunity);
  }

  hostDisconnected(): void {
    this.stopGeneratingPoll();
    this.stopRecoveryRetry();
    window.removeEventListener("cortex:sessions-restored", this._onSessionsRestored);
    document.removeEventListener("visibilitychange", this._onConnectionOpportunity);
    window.removeEventListener("pageshow", this._onConnectionOpportunity);
    window.removeEventListener("online", this._onConnectionOpportunity);
  }

  /** 本地新回合接管展示：清掉恢复态轮询/退避并复位抑制标记。 */
  beginLocalStream(): void {
    this.suppressLifecycleRecovery = false;
    this.stopRecoveryRetry();
    this.stopGeneratingPoll();
    this.retryDelayMs = 5000;
  }

  /** 本地流结束时标记抑制；返回是否仍应锁输入（恢复态仍在接管）。 */
  endLocalStream(): boolean {
    this.suppressLifecycleRecovery = true;
    return this.retryTimer !== undefined || this.pollTimer !== undefined;
  }

  get isRecovering(): boolean {
    return this.pollTimer !== undefined;
  }

  private _onSessionsRestored = (): void => {
    void this.opts.reloadHistory();
    const cur = store.getState().chat.currentSession;
    if (!cur) return;
    void fetchSessionDetail(cur.id, { metaOnly: true })
      .then(() => {
        void this.opts.loadSession(cur);
      })
      .catch(() => {
        this.opts.markTabSession(null);
        this.opts.onSessionGone();
        actions.setChatState({
          state: "initial", currentSession: null, messages: [],
          streaming: false, pendingAsk: null,
        });
      });
  };

  /** 启动自动恢复：仅当本标签页之前已打开该会话（防多标签页互相劫持）。 */
  async autoResumeIfGenerating(sessionId: string): Promise<void> {
    if (tabSessionId() !== sessionId) return;
    try {
      const body = await fetchSessionDetail(sessionId, { metaOnly: true });
      if (!body.generating) return;
      if (store.getState().chat.state !== "initial") return;
      await this.opts.loadSession({
        id: body.id, type: "chat", title: body.title, preview: body.preview,
        updated_at: body.updated_at, message_count: body.message_count,
      });
    } catch {
      // 网络抖动静默放弃
    }
  }

  private _onConnectionOpportunity = (e: Event): void => {
    if (e.type === "visibilitychange" && document.visibilityState !== "visible") return;
    const chat = store.getState().chat;
    const hasAbort = this.opts.hasAbortController();
    if (
      chat.state !== "focus" || !chat.currentSession
      || (this.suppressLifecycleRecovery && !this.retryTimer)
      || (hasAbort && !this.retryTimer)
    ) return;
    const needsRecovery = !chat.streaming || this.pollTimer !== undefined || this.retryTimer !== undefined;
    if (!needsRecovery) return;
    this.stopRecoveryRetry();
    void this.recoverSession(chat.currentSession, hasAbort);
  };

  stopRecoveryRetry(): void {
    if (this.retryTimer !== undefined) {
      window.clearTimeout(this.retryTimer);
      this.retryTimer = undefined;
    }
  }

  /** 流退场后重拉会话；未证明已结束时按 5s→30s 指数退避重试。 */
  async recoverSession(session: Session, keepGenerating = false): Promise<void> {
    const cur = store.getState().chat.currentSession;
    if (!cur || cur.id !== session.id) return;
    if (keepGenerating && this.pollTimer === undefined) {
      actions.setChatState({ streaming: true });
    }
    await this.opts.loadSession(cur);
    const chat = store.getState().chat;
    const recovered = chat.currentSession?.id === session.id
      && (!chat.streaming || this.pollTimer !== undefined);
    if (recovered) {
      this.stopRecoveryRetry();
      this.retryDelayMs = 5000;
      return;
    }
    if (chat.currentSession?.id !== session.id || chat.state !== "focus") return;
    if (this.retryTimer !== undefined) return;
    this.retryTimer = window.setTimeout(() => {
      this.retryTimer = undefined;
      const latest = store.getState().chat.currentSession;
      if (latest?.id === session.id) void this.recoverSession(latest, true);
    }, this.retryDelayMs);
    this.retryDelayMs = Math.min(this.retryDelayMs * 2, 30_000);
  }

  /** generating 占位轮询：5s 轻量 metaOnly 探测，每 2 周期拉全量检查派活新条目，并补 trace 快照。 */
  startGeneratingPoll(sessionId: string): void {
    this.stopGeneratingPoll();
    this._pollItems = -1;
    this._pollTick = 0;
    this.pollTimer = window.setInterval(async () => {
      const cur = store.getState().chat.currentSession;
      if (!cur || cur.id !== sessionId || store.getState().chat.state !== "focus") {
        this.stopGeneratingPoll();
        return;
      }
      this._pollTick++;
      try {
        if (this._pollTick % 2 === 0) {
          try {
            const full = await fetchSessionDetail(sessionId);
            const n = (full.items ?? []).length;
            if (this._pollItems >= 0 && n > this._pollItems && full.generating) {
              this._pollItems = n;
              await this.opts.loadSession(cur);
              return;
            }
            this._pollItems = n;
          } catch {
            /* 完整拉取失败退化为 metaOnly 路径 */
          }
        }
        try {
          const trace = await fetchChatTrace(sessionId);
          const snapshot = (trace.steps ?? []).map((t) => ({
            tool_use_id: t.tool_use_id,
            name: t.name,
            input: t.input,
            output: t.output ?? "",
            is_error: !!t.is_error,
            duration_ms: t.duration_ms,
            status: t.status === "running" ? "running" : "done",
          })) as ToolStep[];
          const chat = store.getState().chat;
          if (trace.generating && chat.currentSession?.id === sessionId && chat.state === "focus") {
            const msgs = chat.messages;
            const last = msgs[msgs.length - 1];
            if (last?.role === "assistant" && last.content === "") {
              const prev = last.tool_steps ?? [];
              const changed =
                snapshot.length !== prev.length
                || snapshot.some((s, i) =>
                  s.tool_use_id !== prev[i]?.tool_use_id || s.status !== prev[i]?.status);
              const thinking = trace.thinking ?? "";
              const thinkChanged = thinking !== (last.thinking ?? "");
              if (changed || thinkChanged) {
                actions.setChatState({
                  messages: [...msgs.slice(0, -1), { ...last, tool_steps: snapshot, thinking }],
                });
              }
            }
          }
        } catch {
          /* 快照失败不阻断 generating 探测 */
        }
        const body = await fetchSessionDetail(sessionId, { metaOnly: true });
        if (!body.generating) {
          this.stopGeneratingPoll();
          await this.opts.loadSession(cur);
        }
      } catch {
        // 网络抖动继续轮询
      }
    }, 5000);
  }

  stopGeneratingPoll(): void {
    if (this.pollTimer !== undefined) {
      window.clearInterval(this.pollTimer);
      this.pollTimer = undefined;
    }
  }
}
