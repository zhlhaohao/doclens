/** 对话流式发送状态机（AP-1 自 chat-view.ts 外迁）。
 *
 * 负责：提交前校验（视觉门/斜杠技能/兜底切换提醒）→ 建会话 → SSE 流消费
 * （事件经 chat-stream-reducer 纯函数写回 store.chat）→ 停止顺序（先 stopChat
 * 后 abort，ADR-0028）→ 断流/静默超时后的恢复接管 → 插话提交（ADR-0048）。
 * 视图只保留草稿与 DOM 接线，并通过 getter/setter 转发暴露原私有字段供旧测试使用。
 */
import type { ReactiveController, ReactiveControllerHost } from "lit";

import { store, actions } from "../state/store";
import type { ChatMessage, PendingAsk } from "../state/types";
import { chatStream, stopChat, interject } from "../api/chat";
import { createSession } from "../api/sessions";
import { getStatus } from "../api/status";
import { StreamIdleTimeoutError } from "../api/client";
import { validateAskQuestions } from "../api/ask";
import { focusHistory } from "../router/router";
import { sanitizeUpstreamError } from "../utils/upstream-error";
import {
  streamOwnedBy,
  applyStreamEvent,
  finalizeInterruptedMessages,
  applyInterjectEvent,
  applyFallbackEvent,
  applyUserSeqEvent,
  applyCacheMissEvent,
  type SessionUsageState,
} from "./chat-stream-reducer";

export interface ChatSendOptions {
  resetPreview: () => void;
  scrollToBottom: () => void;
  resetTraceExpand: () => void;
  pushToast: (message: string, level: "success" | "error" | "info", duration: number) => void;
  /** 经视图实例回调，保住测试对 el._loadSession 的 spyOn */
  loadSession: (s: NonNullable<ReturnType<typeof store.getState>["chat"]["currentSession"]>) => Promise<void>;
  recoverSession: (s: NonNullable<ReturnType<typeof store.getState>["chat"]["currentSession"]>, keepGenerating: boolean) => Promise<void>;
  beginLocalStream: () => void;
  /** 返回 true 表示恢复态仍在接管（finally 不解锁 streaming） */
  endLocalStream: () => boolean;
  reloadHistory: () => Promise<void> | void;
  refreshCompaction: () => Promise<void> | void;
  autoCompactDialog: (patch: { phase: "running" | "done"; preTokens: number; postTokens: number }) => void;
  shouldSuppressCompact: () => boolean;
  finalizeAutoCompactDialog: () => void;
  onEnsureSessionUi: () => void;
  onDraftChange: (value: string, images: { data: string; media_type: string }[]) => void;
  /** 读当前草稿（回填前判断用户是否已另起新草稿、清空前确认未被改动） */
  getDraft: () => { value: string; images: { data: string; media_type: string }[] };
  onUsageChange: (u: SessionUsageState | null) => void;
  onVisionGateChange: (open: boolean) => void;
  onFallbackReminderChange: (open: boolean) => void;
  onInterjectPendingChange: (pending: boolean) => void;
  onLastSwitchChange: (sw: { base: string; fallback: string } | null) => void;
  onUsageEvent: (ev: { input_tokens: number; cache_read_input_tokens: number; cache_creation_input_tokens: number; context_window: number }) => void;
  gotoModelSettings: () => void;
  loadSkillCandidates: () => Promise<void>;
  checkSlashSubmit: (msg: string) => { type: string; name?: string };
  markTabSession: (id: string | null) => void;
}

export class ChatSendController implements ReactiveController {
  abortController: AbortController | null = null;
  activeAsk: PendingAsk | null = null;
  lastSwitch: { base: string; fallback: string } | null = null;
  fallbackReminderOpen = false;
  visionGateOpen = false;
  interjectPending = false;
  interjectDialogOpen = false;
  private _reminderProceed: { message: string; images?: { data: string; media_type: string }[] } | null = null;

  constructor(
    private host: ReactiveControllerHost,
    private opts: ChatSendOptions,
  ) {
    host.addController(this);
  }

  hostConnected() {}
  hostDisconnected() {}

  private _touch(): void {
    this.host.requestUpdate();
  }

  async sendWithSkill(name: string, draft: string): Promise<void> {
    const question = draft.trim();
    if (!question) return;
    const message = `/${name} ${question}`;
    if (store.getState().chat.state === "initial") {
      try {
        await this.ensureSession(`${name} · ${question.slice(0, 30)}`, message, "skill");
      } catch {
        this.opts.pushToast("会话创建失败，草稿已保留，请重试", "error", 4000);
        return;
      }
      await this.sendMessage(message, true);
      return;
    }
    await this.sendMessage(message);
  }

  /** 提交：视觉门 → 斜杠技能校验 → 兜底切换提醒 → 建会话/发送；失败恢复草稿不丢输入。 */
  async submit(value: string, images?: { data: string; media_type: string }[], skipReminder = false): Promise<void> {
    this.opts.resetPreview();
    this.opts.onVisionGateChange(false);
    this.visionGateOpen = false;
    if (images && images.length > 0 && !store.getState().status?.llm_vision) {
      this.visionGateOpen = true;
      this.opts.onVisionGateChange(true);
      this.opts.onDraftChange(value, images);
      this._touch();
      return;
    }
    if (value.startsWith("/")) await this.opts.loadSkillCandidates();
    const check = this.opts.checkSlashSubmit(value);
    if (check.type === "unknown") {
      this.opts.onDraftChange(value, images ?? []);
      this.opts.pushToast(
        `未知技能「/${check.name}」：删掉开头的 / 可发送普通文本，或从下拉列表选择技能`,
        "error", 4000,
      );
      return;
    }
    if (this.lastSwitch && !skipReminder) {
      if (await this._baseModelUnchanged()) {
        this.opts.onDraftChange(value, images ?? []);
        this._reminderProceed = { message: value, images };
        this.fallbackReminderOpen = true;
        this.opts.onFallbackReminderChange(true);
        this._touch();
        return;
      }
      this.lastSwitch = null;
      this.opts.onLastSwitchChange(null);
    }

    if (store.getState().chat.state === "initial") {
      try {
        await this.ensureSession(value, value, undefined, images);
      } catch {
        this.opts.pushToast("会话创建失败，草稿已保留，请重试", "error", 4000);
        return;
      }
      await this.sendMessage(value, true, images);
      return;
    }
    await this.sendMessage(value, false, images);
  }

  /** 发送链路失败（建会话 / 流异常非超时）时回填草稿：文字与图片都回到输入框。
   *  仅当输入框仍是空的才回填——用户在等待期间已另起新草稿时不覆盖。 */
  private _restoreDraft(value: string, images?: { data: string; media_type: string }[]): void {
    const cur = this.opts.getDraft();
    if (cur.value.trim() || cur.images.length) return;
    this.opts.onDraftChange(value, images ?? []);
  }

  /** 流真正启动（首个事件到达 / 正常收尾）后才清空输入框。 */
  private _clearDraftIfSent(value: string): void {
    if (this.opts.getDraft().value === value) this.opts.onDraftChange("", []);
  }

  async onReminderProceed(): Promise<void> {
    const p = this._reminderProceed;
    this.fallbackReminderOpen = false;
    this.opts.onFallbackReminderChange(false);
    this._reminderProceed = null;
    this.lastSwitch = null;
    this.opts.onLastSwitchChange(null);
    this._touch();
    if (!p) return;
    const images = p.images && p.images.length > 0 ? p.images : undefined;
    await this.submit(p.message, images, true);
  }

  setFallbackReminderOpen(open: boolean): void {
    this.fallbackReminderOpen = open;
    this.opts.onFallbackReminderChange(open);
    this._touch();
  }

  setVisionGateOpen(open: boolean): void {
    this.visionGateOpen = open;
    this.opts.onVisionGateChange(open);
    this._touch();
  }

  private async _baseModelUnchanged(): Promise<boolean> {
    const base = this.lastSwitch?.base ?? "";
    if (!base) return false;
    try {
      const st = await getStatus();
      const cur = (st.model_name ?? "").trim().toLowerCase();
      if (!cur) return false;
      return cur === base.trim().toLowerCase();
    } catch {
      return false;
    }
  }

  async ensureSession(
    title: string, message: string, mode?: "skill",
    images?: { data: string; media_type: string }[],
  ): Promise<void> {
    const created = await createSession({ type: "chat", title: title.slice(0, 1000), preview: message.slice(0, 100), mode });
    this.opts.markTabSession(created.id);
    this.opts.onUsageChange(null);
    this.opts.onEnsureSessionUi();
    actions.setChatState({
      state: "focus",
      currentSession: {
        id: created.id, type: "chat", title: title.slice(0, 1000),
        preview: message.slice(0, 100), mode, updated_at: new Date().toISOString(),
        message_count: 0,
      },
      messages: [{ role: "user", content: message, images, created_at: new Date().toISOString() }],
      streaming: true,
    });
    focusHistory.enter(created.id);
  }

  async sendMessage(
    message: string, firstOfSession = false,
    images?: { data: string; media_type: string }[],
  ): Promise<void> {
    this.opts.scrollToBottom();
    this.opts.resetTraceExpand();
    actions.setChatState({ lastError: null, lastErrorDetail: null });
    if (!firstOfSession) {
      actions.setChatState({
        messages: [...store.getState().chat.messages, { role: "user", content: message, images, created_at: new Date().toISOString() }],
        streaming: true,
      });
    } else {
      actions.setChatState({ streaming: true });
    }

    const sessionId = store.getState().chat.currentSession!.id;
    const placeholder: ChatMessage = { role: "assistant", content: "", created_at: new Date().toISOString() };
    let messages = [...store.getState().chat.messages, placeholder];
    actions.setChatState({ messages });

    this.abortController = new AbortController();
    this.opts.beginLocalStream();

    const stillOwn = (): boolean => streamOwnedBy(store.getState().chat, sessionId);
    const commitMessages = (next: ChatMessage[]) => {
      if (next !== messages) { messages = next; actions.setChatState({ messages }); }
    };
    const setSwitch = (sw: { base: string; fallback: string } | null) => {
      this.lastSwitch = sw;
      this.opts.onLastSwitchChange(sw);
    };

    let draftCleared = false;
    const clearDraft = () => {
      if (!draftCleared) { draftCleared = true; this._clearDraftIfSent(message); }
    };

    try {
      for await (const ev of chatStream(
        { message, session_id: sessionId, images },
        this.abortController.signal,
      )) {
        clearDraft();
        if (!stillOwn()) continue;
        if (ev.type === "error") {
          const sanitized = sanitizeUpstreamError(ev.detail ?? "");
          messages = applyStreamEvent(messages, { type: "token", text: `\n\n⚠️ ${sanitized.message}` });
          actions.setChatState({
            messages, lastError: sanitized.message, lastErrorDetail: sanitized.technicalDetail,
          });
        } else if (ev.type === "ask") {
          const questions = validateAskQuestions(ev.questions);
          if (questions) {
            const pending: PendingAsk = { requestId: ev.request_id, questions };
            this.activeAsk = pending;
            actions.setChatState({ pendingAsk: pending });
            this._touch();
          }
        } else if (ev.type === "toast") {
          this.opts.pushToast(ev.detail, ev.level, 5000);
        } else if (ev.type === "compact") {
          if (this.opts.shouldSuppressCompact()) break;
          this.opts.autoCompactDialog({
            phase: ev.phase === "done" ? "done" : "running",
            preTokens: ev.pre_tokens ?? 0,
            postTokens: ev.post_tokens ?? 0,
          });
          if (ev.phase === "done") void this.opts.refreshCompaction();
        } else if (ev.type === "usage") {
          // 由 view 回调聚合 _sessionUsage
          this.opts.onUsageEvent(ev);
        } else if (ev.type === "done" && ev.reason === "waiting_user") {
          this.opts.pushToast("等待你的回复：直接发送消息回答上面的问题即可", "info", 5000);
          this.opts.finalizeAutoCompactDialog();
        } else if (ev.type === "interject_ack" || ev.type === "interject_report") {
          const r = applyInterjectEvent(messages, ev);
          commitMessages(r.messages);
          if (r.ack) {
            this.interjectPending = false;
            this.opts.onInterjectPendingChange(false);
            this._touch();
          }
        } else if (ev.type === "fallback") {
          const r = applyFallbackEvent(messages, ev);
          commitMessages(r.messages);
          if (r.lastSwitch) {
            setSwitch(r.lastSwitch);
            if (r.switched) this.opts.pushToast(`主模型不可用，已切换到兜底模型：${ev.to_model ?? ""}`, "info", 6000);
            else this.opts.pushToast(ev.detail || "兜底模型全部不可用", "error", 8000);
          }
        } else if (ev.type === "user_seq") {
          commitMessages(applyUserSeqEvent(messages, ev.seq));
        } else if (ev.type === "cache_miss") {
          commitMessages(applyCacheMissEvent(messages, ev));
        } else if (ev.type !== "done") {
          commitMessages(applyStreamEvent(messages, ev));
        }
      }

      if (stillOwn()) {
        commitMessages(finalizeInterruptedMessages(messages));
        this.opts.finalizeAutoCompactDialog();
      }
      clearDraft();
      void this.opts.reloadHistory();
    } catch (err) {
      if (this._isAbortError(err)) {
        if (stillOwn()) {
          commitMessages(finalizeInterruptedMessages(messages));
          void this.opts.reloadHistory();
        }
        clearDraft();
      } else {
        const idleTimeout = err instanceof StreamIdleTimeoutError;
        const cur = store.getState().chat.currentSession;
        if (stillOwn()) commitMessages(finalizeInterruptedMessages(messages));
        if (idleTimeout) {
          actions.setChatState({ lastError: null, lastErrorDetail: null });
          clearDraft();
        } else {
          actions.setError(`对话失败: ${(err as Error).message}`);
          const sanitized = sanitizeUpstreamError((err as Error).message ?? "");
          actions.setChatState({
            lastError: sanitized.message,
            lastErrorDetail: sanitized.technicalDetail,
          });
          // 下面 loadSession 重载会清掉 lastError（chat-stream 的错误条随之消失），
          // 用户得不到任何反馈——必须用 toast 显式提示，时长给足让用户看清
          this.opts.pushToast(`发送失败：${sanitized.message}，草稿已保留`, "error", 8000);
          // 流没起来（连接拒绝 / 立即出错）→ 草稿回填输入框，不丢用户输入
          if (!draftCleared) this._restoreDraft(message, images);
        }
        if (cur && cur.id === sessionId) {
          if (idleTimeout) await this.opts.recoverSession(cur, true);
          else void this.opts.loadSession(cur);
        }
      }
    } finally {
      this.abortController = null;
      this.activeAsk = null;
      this.interjectPending = false;
      this.opts.onInterjectPendingChange(false);
      this._touch();
      if (stillOwn() && !this.opts.endLocalStream()) {
        actions.setChatState({ streaming: false, pendingAsk: null });
      }
    }
  }


  async stop(): Promise<void> {
    const sessionId = store.getState().chat.currentSession?.id;
    const ctrl = this.abortController;
    try {
      if (sessionId) await stopChat(sessionId);
    } finally {
      ctrl?.abort();
      if (sessionId && ctrl === null) {
        const cur = store.getState().chat.currentSession;
        if (cur && cur.id === sessionId) await this.opts.loadSession(cur);
      }
    }
  }

  onAskDone(requestId: string, toast?: string | null): void {
    if (store.getState().chat.pendingAsk?.requestId === requestId) {
      actions.setChatState({ pendingAsk: null });
    }
    if (toast) this.opts.pushToast(toast, "info", 3000);
  }

  onInterjectRequest(): void {
    this.interjectDialogOpen = true;
    this._touch();
  }

  onInterjectCancel(): void {
    this.interjectDialogOpen = false;
    this._touch();
  }

  async onInterjectSubmit(e: CustomEvent<{ text: string }>): Promise<void> {
    const session = store.getState().chat.currentSession;
    const text = e.detail.text;
    if (!session || !text) return;
    this.interjectDialogOpen = false;
    const r = await interject(session.id, text);
    if (r === "ok") {
      this.interjectPending = true;
      this.opts.onInterjectPendingChange(true);
      this.opts.pushToast("已插入，将在当前步骤完成后送达", "info", 3500);
    } else if (r === "pending") {
      this.opts.pushToast("已有插话在等待送达，请稍候", "info", 3500);
    } else if (r === "not_running") {
      this.opts.pushToast("会话已结束生成，直接发送消息提问即可", "info", 3500);
    } else {
      this.opts.pushToast("插话提交失败，请重试", "error", 3500);
    }
    this._touch();
  }

  /** 供 _loadSession 复位的内部标记。 */
  resetForLoadSession(lastSwitch: { base: string; fallback: string } | null): void {
    this.activeAsk = null;
    this.interjectPending = false;
    this.opts.onInterjectPendingChange(false);
    this.lastSwitch = lastSwitch;
    this.opts.onLastSwitchChange(lastSwitch);
  }

  private _isAbortError(err: unknown): boolean {
    return !!err && (err as Error).name === "AbortError";
  }
}
