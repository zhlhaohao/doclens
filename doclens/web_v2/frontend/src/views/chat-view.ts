import { LitElement, html } from "lit";
import { chatViewStyles } from "../styles/chat-view-styles";
import { customElement, state } from "lit/decorators.js";

import { store, actions } from "../state/store";
import { loadSessionMemory } from "../utils/session-memory";
import type { Session, SessionFilter, ToolStep, PendingAsk } from "../state/types";
import "../components/ask-card";
import { fetchSessionDetail, fetchChatTrace } from "../api/sessions";
import { router, focusHistory } from "../router/router";
import { PreviewController } from "../utils/preview-controller";
import { ChatRecoveryController, markTabSession } from "../utils/chat-recovery-controller";
import { ChatSendController } from "../utils/chat-send-controller";
import { ChatAssignmentController } from "../utils/chat-assignment-controller";
import { ChatPreviewPaneController, normalizeReferencePath } from "../utils/chat-preview-pane-controller";
import { buildChatHeaderActions, isMobileChatViewport } from "../utils/chat-header-actions";
import { buildChatDialogs } from "./chat-dialog-host";
import { ChatSessionOpsController } from "../utils/chat-session-ops-controller";
import { ChatHistoryController } from "../utils/chat-history-controller";
import { ChatSkillsController } from "../utils/chat-skills-controller";
// 向后兼容再导出：checkSlashSubmit 已迁至 chat-skills-controller（纯函数模块）
export { checkSlashSubmit } from "../utils/chat-skills-controller";
import { isPstFilePath, isPstEmailPath } from "../api/pst";
import { buildChatTimeline, mergeTimeline, type RewindDivider, type ReviewNode, type AssignmentResultNode } from "./chat-timeline";
import type { ChatStream } from "../components/chat-stream";
import { lastModelSwitch } from "../components/chat-tool-trace";
// 向后兼容再导出：mapSessionItemsToMessages 已迁至 chat-timeline（纯函数模块）
export { mapSessionItemsToMessages } from "./chat-timeline";
import "../components/skill-toolbox-dialog";
import "../components/session-rename-dialog";
import "../components/fork-confirm-dialog";
import "../components/session-info-dialog";
import "../components/rewind-dialog";
import "../components/turn-delete-dialog";
import "../components/compact-confirm-dialog";
import "../components/import-confirm-dialog";
import "../components/vision-gate-dialog";
import "../components/fallback-reminder-dialog";
import "../components/interject-dialog";
import "../components/pst-email-list";
import "../components/preview-pane";
import "../components/toast-stack";
import { pushLocalToast } from "../utils/toast";

import { applyUsageEvent, applyLiveWindow, aggregateUsage, aggregateCompaction } from "../utils/chat-stream-reducer";
import type { SessionUsageState, SessionCompactionState } from "../utils/chat-stream-reducer";

export {
  streamOwnedBy,
  applyStreamEvent,
  finalizeInterruptedMessages,
  applyUsageEvent,
  aggregateUsage,
  applyLiveWindow,
  aggregateCompaction,
} from "../utils/chat-stream-reducer";
export type { SessionUsageState, SessionCompactionState } from "../utils/chat-stream-reducer";

@customElement("chat-view")
export class ChatView extends LitElement {
  static readonly PREVIEW_PANE_WIDTH_KEY = "cortex.chatPreviewWidth";
  static readonly PREVIEW_PANE_WIDTH_DEFAULT = 420;
  static readonly PREVIEW_PANE_WIDTH_MIN = 300;
  static readonly PREVIEW_PANE_WIDTH_MAX = 900;

  static styles = chatViewStyles;

  @state() private draft = "";
  /** 待回填输入框的图片附件（ADR-0034）：重问/回退锚点带的图，经绑定
   *  .images 传给 input-box 暂存区；用户手动增删后以组件内状态为准。 */
  @state() private _pendingImages: { data: string; media_type: string }[] = [];
  private get _visionGateOpen(): boolean { return this._send.visionGateOpen; }
  private set _visionGateOpen(v: boolean) { this._send.setVisionGateOpen(v); }
  /** 历史会话搜索对话框（ADR-0070）：搜索图标 → 关键字 + 范围 → 列表进搜索态。 */
  @state() private _historySearchOpen = false;
  /** 上一回合的兜底切换记录（ADR-0061 补充）：{base, fallback} = 被切掉的主模型
   *  与切到的兜底（预设名口径）。非空 = 下一条消息发送前要检查激活预设是否
   *  已变——未变则弹提醒框（继续发送会先再撞一次主模型耗尽）。回合结束/
   *  切换会话时置 null；_loadSession 回看时从末条 assistant 的 model_switch
   *  步骤恢复。 */
  private get _lastSwitch(): { base: string; fallback: string } | null { return this._send.lastSwitch; }
  private set _lastSwitch(v: { base: string; fallback: string } | null) { this._send.lastSwitch = v; this.requestUpdate(); }
  get _fallbackReminderOpen(): boolean { return this._send.fallbackReminderOpen; }
  set _fallbackReminderOpen(v: boolean) { this._send.setFallbackReminderOpen(v); }
  /** 当前渲染的 ask 卡片载荷（交互态→摘要态由卡片内部管理；
   *  与 store.pendingAsk 分离：提交后输入恢复但摘要保留至流结束） */
  private get _activeAsk(): PendingAsk | null { return this._send.activeAsk; }
  private set _activeAsk(v: PendingAsk | null) { this._send.activeAsk = v; if (v === null) this.requestUpdate(); }
  /** 导入确认框状态（2026-10-29：替代 window.confirm——后者被浏览器
   *  「阻止此页面创建更多对话框」静默返回 false 时，导入表现为毫无反应）。
   *  phase=exists 表示后端回报同 id 已存在，等待用户选择「作为副本导入」。 */
  get previewOpen(): boolean { return this._pv.paneOpen; }
  private set previewOpen(v: boolean) { this._pv.paneOpen = v; this.requestUpdate(); }
  /** 预览状态机（P1-2 收敛，同 search 策略：只回填 content+tokens）。 */
  private _preview = new PreviewController(this, {
    getPane: () => this.shadowRoot?.querySelector("preview-pane") ?? null,
  });

  /** 会话操作域（AP-1 外迁）：改名 / 压缩 / 导出 / 导入 / 孪生复制 /
   *  回退 / 删轮的状态与副作用在 controller，视图只留事件接线。 */
  private _ops = new ChatSessionOpsController(this, {
    toast: (message, level, duration) => this._pushToast(message, level, duration),
    reloadHistory: () => this._history.load(),
    reloadSession: () => {
      const cur = this.viewState.currentSession;
      return cur ? this._loadSession(cur) : Promise.resolve();
    },
    restoreDraft: (content, images) => {
      this.draft = content;
      this._pendingImages = images ?? [];
    },
    applyRenamedTitle: (title) => {
      const session = this.viewState.currentSession;
      if (!session) return;
      // 同步当前会话与历史列表（updated_at 不动，历史顺序不变）
      actions.setChatState({ currentSession: { ...session, title } });
      this._history.sessions = this._history.sessions.map((s) =>
        s.id === session.id ? { ...s, title } : s);
    },
    currentSessionId: () => this.viewState.currentSession?.id ?? null,
    currentSessionTitle: () => this.viewState.currentSession?.title ?? "",
    messages: () => this.viewState.messages,
    streaming: () => this.viewState.streaming,
    refreshCompaction: () => this._refreshCompaction(),
    enterSession: (session) => this._loadSession(session as unknown as Session),
  });

  /** 会话历史域（AP-1 外迁）：取数/分页/星标/清空/高亮在 controller。 */
  private _history = new ChatHistoryController(this, {
    toast: (message, level, duration) => this._pushToast(message, level, duration),
    storageKey: ChatView.STAR_PIN_KEY,
    currentSessionId: () => this.viewState.currentSession?.id ?? null,
    syncCurrentSessionStar: (sessionId, starred) => this._history.syncStarToStore(sessionId, starred),
  });

  /** 对话技能域（AP-1 外迁）：候选取数/最近项求交/斜杠校验/技能直发。 */
  private _skills = new ChatSkillsController(this, {
    prefillSkill: (name) => this._prefillSkill(name),
    sendWithSkill: (name) => this._sendWithSkill(name),
  });

  private _recovery = new ChatRecoveryController(this, {
    loadSession: (s) => this._loadSession(s),
    reloadHistory: () => this._history.load(),
    setHighlight: (id) => this._history.setHighlight(id),
    markTabSession: (id) => markTabSession(id),
    hasAbortController: () => this._abortController !== null,
    onSessionGone: () => {
      this._resetPreview();
      this._activeAsk = null;
    },
  });

  private _assign = new ChatAssignmentController(this, {
    loadSession: (s) => this._loadSession(s),
    pushToast: (msg, level, dur) => this._pushToast(msg, level, dur),
  });

  private _pv = new ChatPreviewPaneController(this, {
    preview: this._preview,
    pushToast: (msg, level, dur) => this._pushToast(msg, level, dur),
  });

  private _send = new ChatSendController(this, {
    resetPreview: () => this._resetPreview(),
    scrollToBottom: () => this._streamEl?.scrollToBottom(),
    resetTraceExpand: () => this._streamEl?.resetTraceExpand(),
    pushToast: (msg, level, dur) => this._pushToast(msg, level, dur),
    loadSession: (s) => this._loadSession(s),
    recoverSession: (s, k) => this._recovery.recoverSession(s, k),
    beginLocalStream: () => this._recovery.beginLocalStream(),
    endLocalStream: () => this._recovery.endLocalStream(),
    reloadHistory: () => this._history.load(),
    refreshCompaction: () => this._refreshCompaction(),
    autoCompactDialog: (p) => this._ops.setAutoCompactDialog({
      phase: p.phase, preTokens: p.preTokens, postTokens: p.postTokens,
      errorMessage: "", compactedText: "", auto: true,
    }),
    shouldSuppressCompact: () => !!(this._ops.compactDialog && !this._ops.compactDialog.auto),
    finalizeAutoCompactDialog: () => this._ops.finalizeAutoCompactDialog(),
    onEnsureSessionUi: () => {
      this._rewindDividers = [];
      this._reviews = [];
      this._result = null;
      this._origin = null;
      this._stopAssignmentPoll();
      this._ops.cancelRewind();
      this._ops.cancelDeleteTurn();
    },
    onDraftChange: (value, images) => {
      this.draft = value;
      this._pendingImages = images;
    },
    getDraft: () => ({ value: this.draft, images: this._pendingImages }),
    onUsageChange: (u) => { this._sessionUsage = u; },
    onVisionGateChange: () => this.requestUpdate(),
    onFallbackReminderChange: () => this.requestUpdate(),
    onInterjectPendingChange: () => this.requestUpdate(),
    onLastSwitchChange: () => this.requestUpdate(),
    onUsageEvent: (ev) => {
      this._sessionUsage = applyUsageEvent(this._sessionUsage, {
        input: ev.input_tokens, read: ev.cache_read_input_tokens,
        creation: ev.cache_creation_input_tokens, contextWindow: ev.context_window,
        seq: Number.MAX_SAFE_INTEGER,
      });
    },
    gotoModelSettings: () => this._gotoModelSettings(),
    loadSkillCandidates: async () => {
      if (this._skills.candidates === null) await this._skills.loadCandidates();
    },
    checkSlashSubmit: (msg) => this._skills.checkSubmit(msg),
    markTabSession: (id) => this._markTabSession(id),
  });
  /** 预填技能前缀 `/name `（尾随空格，斜杠下拉不会误弹），聚焦输入框续写问题。 */
  private _prefillSkill(name: string) {
    this.draft = `/${name} `;
    this.renderRoot.querySelector<HTMLInputElement>("input-box.text-input")?.focus();
  }

  /** 对话框模板适配器（AP-1 模板域外迁）：把视图状态与回调接到
   *  views/chat-dialogs.ts 的纯模板函数——视图不再持有模板细节。 */
  private get _dialogs() {
    return buildChatDialogs({
      ops: this._ops,
      history: this._history,
      skills: this._skills,
      send: this._send,
      session: this.viewState.currentSession,
      usage: this._sessionUsage,
      compaction: this._sessionCompaction,
      historySearchOpen: this._historySearchOpen,
      setHistorySearchOpen: (open) => { this._historySearchOpen = open; },
      infoDialogOpen: this._infoDialogOpen,
      setInfoDialogOpen: (open) => { this._infoDialogOpen = open; },
      draft: this.draft,
      modelName: store.getState().status?.model_name ?? "",
      pushToast: (msg, level, dur) => this._pushToast(msg, level, dur),
      gotoModelSettings: () => this._gotoModelSettings(),
    });
  }
  get previewPath() { return this._preview.path; }
  get previewContent() { return this._preview.content; }
  private get previewError() { return this._preview.notIndexed ? "NOT_INDEXED" as const : null; }
  get _interjectDialogOpen(): boolean { return this._send.interjectDialogOpen; }
  set _interjectDialogOpen(v: boolean) { this._send.interjectDialogOpen = v; this.requestUpdate(); }
  /** 文件字节数（ADR-0046 编辑阈值判定用）。 */
  private get _previewPaneWidth(): number { return this._pv.paneWidth; }
  private set _previewPaneWidth(v: number) { this._pv.paneWidth = v; this.requestUpdate(); }
  @state() private _infoDialogOpen = false;   // 会话信息对话框（more 菜单，2026-09-17）
  /** 压缩上下文模态框（more 菜单「压缩上下文」）：单框三态——确认 →
   *  压缩中（模态 spinner，禁止操作页面）→ 完成/失败（框内展示效果）。
   *  null = 关闭。 */
  /** 当前会话 usage（占用口径 = 最近一次调用总输入；命中率口径 = 全会话累计）；
   *  SSE usage 事件逐条累加，恢复会话时从 items 的 kind="usage" 条目聚合。 */
  @state() private _sessionUsage: SessionUsageState | null = null;
  /** 当前会话压缩信息（ADR-0026）：无 SSE，恢复会话 / 打开弹窗时从
   *  items 的 kind="compacted" 条目聚合刷新。 */
  @state() private _sessionCompaction: SessionCompactionState | null = null;
  /** 回退折叠条（ADR-0027）：_loadSession 时从 rewound 边界构建；
   *  新会话 / 返回 initial 清空。 */
  @state() private _rewindDividers: RewindDivider[] = [];
  /** 评审卡（数字员工）：review 条目，按 seq 插入时间线 */
  @state() private _reviews: ReviewNode[] = [];
  /** 派活结局卡（数字员工）：assignment_end 合成节点，插在时间线末尾；null = 进行中 / 非派活 */
  @state() private _result: AssignmentResultNode | null = null;
  /** 派活卡进行中轮询（ADR-0068）：主会话存在未结束的派活时 5s 一查，
   *  把最新状态写回对应消息的 tool_steps（派活卡随 store 重渲染）。
   *  会话切换 / 组件卸载 / 无进行中派活时停止。 */
  private get _assignmentStopping(): ReadonlySet<string> { return this._assign.stopping; }
  /** 当前派活会话的归属（_loadSession 从 detail 取；员工条面包屑用）。 */
  private get _origin(): { sessionId: string; title: string | null; requestId: string } | null { return this._assign.origin; }
  private set _origin(v: { sessionId: string; title: string | null; requestId: string } | null) { this._assign.origin = v; this.requestUpdate(); }
  /** 回退确认框载荷（null = 关闭）：seq 锚点 / content 回填内容 / deadCount 折叠数。 */
  private _unsubscribe?: () => void;
  /** 上次 store 通知时看到的 view（检测「切回 chat」那一刻，见 _onStoreChange） */
  private _lastViewSeen: import("../state/types").ViewId | undefined;
  /** 当前流式请求的中断控制器；_stop() 会 abort 它并通知后端停。 */
  private get _abortController(): AbortController | null { return this._send.abortController; }
  private get _genPollTimer(): number | undefined { return this._recovery.pollTimer; }
  /** 插话在途（ADR-0048）：true = 已提交待送达（按钮「已插入」禁点），
   *  interject_ack 送达后回落；回合结束由丢弃 toast 兜底复位。 */
  private get _interjectPending(): boolean { return this._send.interjectPending; }
  private set _interjectPending(v: boolean) { this._send.interjectPending = v; this.requestUpdate(); }
  /** 插话输入框（ADR-0048）：true = 打开原生 dialog。 */
  /** 移动视口（≤1023px，与 chat-stream 悬浮三钮组的隐藏断点同口径）：
   *  移动端空间有限，会话导航（回顶 / 展开思考 / 回底）收进顶栏「更多」
   *  菜单（2026-11-06）；桌面端仍用悬浮三钮组，菜单项不重复。 */
  @state() private _isMobileViewport = isMobileChatViewport();
  private _mqMobileViewport?: MediaQueryList;
  private _onMobileViewportChange = (): void => {
    this._isMobileViewport = isMobileChatViewport();
  };

  connectedCallback() {
    super.connectedCallback();
    void this._history.load();
    // 会话库恢复完成（ADR-0047 SSE sessions_restored）：重拉历史列表；
    // 当前打开的会话若已不存在（比备份旧），清空消息流回到欢迎页。
    this._unsubscribe = store.subscribe(() => this._onStoreChange());
    // 消费跨视图会话加载请求（来自 history-view）
    const pending = store.getState().pendingSession;
    if (pending && pending.type === "chat") {
      actions.setPendingSession(null);
      this._loadSession(pending);
    }
    // 启动恢复：上次会话在列表中高亮（幂等纯读；消息流不自动拉）。
    // 例外（ADR-0028）：上次会话仍在后台生成 → 自动进入恢复态（占位 +
    // 轮询），用户不用手点也能看到续跑结果。
    this._history.setHighlight(loadSessionMemory().chat?.sessionId ?? null);
    if (this._history.highlightSessionId) {
      void this._autoResumeIfGenerating(this._history.highlightSessionId);
    }
    this._consumePendingSkillChat();
    // 预拉技能候选（caret 菜单要展示最近技能，与候选求交）
    void this._skills.loadCandidates();
    // 视口跨断点切换（桌面 ↔ 移动）：决定会话导航动作放悬浮三钮组还是菜单
    this._mqMobileViewport = typeof window.matchMedia === "function"
      ? window.matchMedia("(max-width: 1023px)")
      : undefined;
    this._mqMobileViewport?.addEventListener("change", this._onMobileViewportChange);
    // 系统返回手势 / 浏览器后退（focus 历史栈，见 router.focusHistory）：
    // 会话内按返回 → 回欢迎页，而不是切 Tab / 退出 App
    window.addEventListener("popstate", this._onPopState);
    this._lastViewSeen = store.getState().view;
  }

  /** 切回 chat 视图且会话仍处 focus 态：把 Tab 项就地标记为 focus 项，
   *  保证返回手势先关会话（否则会先退到上一个 Tab）。见 focusHistory.reenterIfFocus。
   *  只在 view 从别的 Tab 变为 chat 的那一刻做——进入 focus 本身由
   *  _loadSession/_ensureSession 调 enter() 压栈，这里不越位。 */
  private _onStoreChange(): void {
    this.requestUpdate();
    this._consumePendingSkillChat();
    this._syncAssignmentPoll();
    const s = store.getState();
    const wasChat = this._lastViewSeen === "chat";
    if (!wasChat && s.view === "chat" && s.chat.state === "focus") {
      // 切回 chat 且会话仍处 focus 态：切走时 pop-before-navigate 已把 focus 项
      // 弹掉，就地重新标记当前 Tab 项，保证返回手势先关会话
      focusHistory.reenterIfFocus(s.chat.currentSession?.id ?? null, this.previewOpen);
    }
    this._lastViewSeen = s.view;
  }

  /** popstate：栈顶不再是 focus 项 = 用户按了返回 → 退回欢迎页。
   *  只在当前确为 focus 态且仍在 chat 视图时处理：切 Tab 等别处触发的
   *  pop（如 #/files → #/chat 之间往返）不干预，避免误关会话。
   *  注意 popstate 先于 hashchange：此刻 location.hash 已是目标 URL
   *  （router.current() 会返回 files），而 store.view 仍是出发时的 chat——
   *  按 store.view 判「用户是从哪个视图按的返回」。 */
  private _onPopState = (e: PopStateEvent): void => {
    focusHistory.onPop(
      e,
      () => {
        if (store.getState().view !== "chat") return;
        if (store.getState().chat.state !== "focus") return;
        this._backToInitial();
        // 从 chat 按返回关会话：意图是「回欢迎页」而非「切走」。栈上一项若是
        // 别的 Tab（切走再切回的路径），就地 replace 回 #/chat，hashchange 不会再
        // 把用户带走；上一项本就是 #/chat 时无需处理。
        if (router.current() !== "chat") focusHistory.replaceUrlToChat();
      },
      // 从预览层弹回会话层：只关预览，会话保持
      () => {
        if (this.previewOpen) void this._closePreviewDirect();
      },
    );
  };

  private _onChatNavState = (): void => { this.requestUpdate(); };

  private get _headerActions() {
    return buildChatHeaderActions({
      isMobile: this._isMobileViewport,
      hasSession: !!this.viewState.currentSession,
      stream: this._streamEl,
      onRefresh: () => { void this.refresh(); },
      onOpenRename: () => this._ops.openRename(),
      onOpenCompact: () => this._ops.openCompactConfirm(),
      onExport: () => { void this._ops.exportSession(); },
      onOpenInfo: () => { void this._refreshCompaction(); this._infoDialogOpen = true; },
    });
  }

  private async _refreshCompaction() {
    const session = this.viewState.currentSession;
    if (!session) return;
    try {
      const body = await fetchSessionDetail(session.id);
      this._sessionCompaction = aggregateCompaction(body.items || []);
    } catch {
      // 拉取失败保留上次聚合结果
    }
  }

  /** 视觉能力拦截对话框（ADR-0034 L3）：当前模型不支持视觉时弹出，引导
   *  跳设置页切换；拦截的消息/图保留在草稿与暂存区。 */

  /** 跳设置页模型 tab（ADR-0034）：写 pendingSettingsTab 再导航，keep-alive
   *  下由 store 订阅消费。 */
  private _gotoModelSettings() {
    this._visionGateOpen = false;
    actions.setPendingSettingsTab("ai");
    router.navigate("settings");
  }

  // ---- 插话（ADR-0048）----

  private _onInterjectRequest = (): void => { this._send.onInterjectRequest(); };

  /** 技能直发（ADR-0016 §3/§4）：斜杠形态消息（/技能名 问题）立即发往当前
   *  会话；initial 态新建会话（mode="skill"）。load_skill 提示由后端 chat.py
   *  检测斜杠前缀注入 hint（与手敲 /技能名 完全同一条链路）。 */
  private async _sendWithSkill(name: string) {
    await this._send.sendWithSkill(name, this.draft);
  }

  async refresh(): Promise<void> {
    const s = this.viewState;
    if (s.state === "focus" && s.currentSession) {
      await this._loadSession(s.currentSession);
    } else if (s.state === "initial") {
      await void this._history.load();
    }
  }

  /** 下拉刷新手势闸门（pull-to-refresh 协议）：仅 initial 态开放（欢迎页刷
   *  历史会话）；focus 态返回 false 拦截手势——对话页滚动最频繁，下拉与
   *  顶部滚屏/惯性操作矛盾易误触（2026-09-19 撤下决策维持不变）。 */
  canRefresh(): boolean {
    return this.viewState.state === "initial";
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._unsubscribe?.();
    this._stopAssignmentPoll();
    this._mqMobileViewport?.removeEventListener("change", this._onMobileViewportChange);
    this._mqMobileViewport = undefined;
    window.removeEventListener("popstate", this._onPopState);
  }

  private async _autoResumeIfGenerating(sessionId: string): Promise<void> {
    await this._recovery.autoResumeIfGenerating(sessionId);
  }

  private _startGeneratingPoll(sessionId: string): void {
    this._recovery.startGeneratingPoll(sessionId);
  }

  private _stopGeneratingPoll(): void {
    this._recovery.stopGeneratingPoll();
  }

  private _stopAssignmentPoll(): void { this._assign.stopPoll(); }
  private _syncAssignmentPoll(): void { this._assign.syncPoll(); }
  private _onAssignmentOpen = (e: CustomEvent<{ assignmentId: string }>): Promise<void> => this._assign.onOpen(e);
  private _onAssignmentStop = (e: CustomEvent<{ assignmentId: string }>): Promise<void> => this._assign.onStop(e);

  private static readonly STAR_PIN_KEY = "cortex.history.starPin";

  private _markTabSession(id: string | null): void {
    markTabSession(id);
  }

    private get viewState() {
    return store.getState().chat;
  }

  /** 消息流元素（发送消息时强制回底——新内容在底部，用户意图明确）。 */
  private get _streamEl(): ChatStream | null {
    return this.renderRoot.querySelector("chat-stream");
  }

  /** 输入历史（↑/↓ 回溯）的候选：当前会话里的用户问题，按时间序。
   *  数据源是 store 的 messages——打开任意历史会话时由 _loadSession 从
   *  后端灌入，故历史会话同样可回溯；本会话新发的问题也即时进入列表。
   *  按 messages 引用缓存：每次渲染派生新数组会让 Lit 的属性绑定拿到
   *  恒变引用 → 无限更新循环。 */
  private _historyItemsCache: { src: unknown; items: string[] } | null = null;
  private get _historyItems(): string[] {
    const msgs = this.viewState.messages;
    const cached = this._historyItemsCache;
    if (cached && cached.src === msgs) return cached.items;
    const items = msgs
      .filter((m) => m.role === "user" && m.content.trim().length > 0)
      .map((m) => m.content);
    this._historyItemsCache = { src: msgs, items };
    return items;
  }

  private async _submit(
    e: CustomEvent<{ value: string; images?: { data: string; media_type: string }[] }>,
    skipReminder = false,
  ): Promise<void> {
    await this._send.submit(e.detail.value, e.detail.images, skipReminder);
  }

  async _onReminderProceed(): Promise<void> {
    await this._send.onReminderProceed();
  }

  private async _consumePendingSkillChat(): Promise<void> {
    const pending = store.getState().pendingSkillChat;
    if (!pending) return;
    actions.setPendingSkillChat(null);
    if (this.viewState.state !== "initial") return;
    await this._send.ensureSession(pending.title, pending.message, pending.isSkill ? "skill" : undefined);
    await this._send.sendMessage(pending.message, true);
  }

  private async _stop(): Promise<void> {
    await this._send.stop();
  }

  private _onAskDone(e: CustomEvent<{ requestId: string; toast?: string | null }>) {
    this._send.onAskDone(e.detail.requestId, e.detail.toast);
  }

  /** 「新会话」返回按钮：优先走 history.back()（弹掉 focus 项，由 popstate
   *  统一调 _backToInitial 收尾，保证历史栈与 store 一致）；栈顶不是 focus
   *  项时（异常路径）直接收尾。 */
  private _requestBackToInitial() {
    focusHistory.leave(() => this._backToInitial());
  }

  private _backToInitial() {
    this._recovery.stopRecoveryRetry();
    this._resetPreview();
    this._activeAsk = null;
    this._history.setHighlight(null); // 「新会话」返回后不残留旧高亮
    this._markTabSession(null); // 回到欢迎页：本页不再挂着任何会话
    this._rewindDividers = [];
    this._lastSwitch = null; // 新会话不继承旧会话的切换记录
    this._origin = null;
    this._stopAssignmentPoll();
    this._ops.cancelRewind();
    this._ops.cancelDeleteTurn();
    this._stopGeneratingPoll();
    actions.setChatState({ state: "initial", currentSession: null, messages: [], pendingAsk: null, lastError: null, lastErrorDetail: null });
    void this._history.load();
  }

  /** 清空预览 pane 的全部状态（导航离开当前对话时调用，避免残留旧文档）。
   *  不重置 _previewPaneWidth（用户偏好，持久）。 */
  private _resetPreview(): void {
    this.previewOpen = false;
    this._preview.clear();
  }

  private async _loadSession(s: Session) {
    this._resetPreview();
    this._activeAsk = null;
    this._interjectPending = false;
    this._history.setHighlight(s.id);
    this._markTabSession(s.id); // 本页当前会话（自动恢复只看本页，见 _autoResumeIfGenerating）
    actions.setChatState({
      state: "focus",
      currentSession: s,
      messages: [],
      streaming: true, // 恢复请求恰逢断网也保留占位，直到 detail 明确证明已结束
      pendingAsk: null,
    });
    focusHistory.enter(s.id);
    try {
      const body = await fetchSessionDetail(s.id);
      // 详情权威回填标题/元数据（子行/派活卡跳转只带 id 的最小对象）
      const cur = store.getState().chat.currentSession;
      if (cur?.id === s.id) {
        actions.setChatState({
          currentSession: {
            ...cur, title: body.title, preview: body.preview,
            updated_at: body.updated_at, message_count: body.message_count,
            starred: body.starred ?? cur.starred,
            origin_session_id: body.origin_session_id ?? null,
            origin_request_id: body.origin_request_id ?? null,
            origin_title: body.origin_title ?? null,
          },
        });
      }
      const { messages, dividers, reviews, result } = buildChatTimeline(body.items ?? []);
      // 断开续跑恢复态（ADR-0028）：会话仍在后台生成 → 末尾占位「思考中」
      // + streaming 态（禁输入，停止钮可用）+ 轮询（跑完自动刷新展示）
      const generating = !!body.generating;
      if (generating) {
        // 断开续跑事件真空补齐（2026-10-27）：拉实时 trace 快照，把断开
        // 期间已发生的工具步骤重建到占位 assistant 消息的 tool_steps——
        // 否则思考 pane 停在断开前的最后一步，后台明明在跑前台静止。
        let steps: ToolStep[] = [];
        let thinking = "";
        try {
          const trace = await fetchChatTrace(s.id);
          // 思考流尾部（2026-12-04）：派活/断开续跑的 emitter 无 SSE 消费端，
          // 占位期间靠 trace 快照带出模型正在想什么（SSE 在场时不经此处）
          thinking = trace.thinking ?? "";
          steps = (trace.steps ?? []).map((t) => ({
            tool_use_id: t.tool_use_id,
            name: t.name,
            input: t.input,
            output: t.output ?? "",
            is_error: !!t.is_error,
            duration_ms: t.duration_ms,
            status: t.status === "running" ? "running" : "done",
          }));
        } catch {
          /* 快照失败退化为纯占位（原行为） */
        }
        actions.setChatState({
          messages: [
            ...messages,
            { role: "assistant", content: "", tool_steps: steps, thinking },
          ],
          streaming: true,
        });
      } else {
        actions.setChatState({ messages, streaming: false });
      }
      if (generating) this._startGeneratingPoll(s.id);
      else this._stopGeneratingPoll();
      // 兜底切换记录恢复（ADR-0061 补充）：末条 assistant 带切换卡 → 上一
      // 回合切过，下一条消息发送前要检查激活预设是否已变
      this._send.lastSwitch = lastModelSwitch(
        [...messages].reverse().find((m) => m.role === "assistant")?.tool_steps,
      );
      // 重载成功（恢复态接管 / 后端事实回填）：撤下上一轮的转录内错误卡
      if (store.getState().chat.lastError) {
        actions.setChatState({ lastError: null, lastErrorDetail: null });
      }
      this._rewindDividers = dividers;
      this._reviews = reviews;
      this._result = result;
      this._origin = body.origin_session_id
        ? {
            sessionId: body.origin_session_id,
            title: body.origin_title ?? null,
            requestId: body.origin_request_id ?? "",
          }
        : null;
      this._syncAssignmentPoll();
      // 切换会话/刷新：视口强制回底（贴底粘滞的强制出口）——不同会话间
      // 保留的 _pinned 状态无意义，新时间线以底部为默认视位；
      // 展开指令同律清空（旧会话的「收起全部」不得带进新会话）
      this._streamEl?.scrollToBottom();
      this._streamEl?.resetTraceExpand();
      this._sessionUsage = applyLiveWindow(
        aggregateUsage(body.items ?? []),
        Number(body.context_window ?? 0),
      );
      this._sessionCompaction = aggregateCompaction(body.items ?? []);
    } catch (e) {
      console.warn("load session failed", e);
    }
  }

  /** 历史条目「复制会话」（2026-10-10）：先弹确认框说明复制语义，确认后
   *  调孪生复制 API → 刷新历史 → 直接进入孪生会话（复制即为了继续干活，
   *  避免再点一次）。失败 toast。 */

  private _onSplitterMouseDown = (e: MouseEvent): void => this._pv.onSplitterMouseDown(e);

  private get _previewKeyword(): string { return this._pv.keyword; }

  _normalizeReferencePath(raw: string): string { return normalizeReferencePath(raw); }

  private _onReferenceClick = (e: CustomEvent<{ path: string }>): Promise<void> => this._pv.onReferenceClick(e);

  /** 点击 user 气泡的「重问」：把问题内容拷回输入框（不自动发送，留给用户编辑/发送）。
   *  若该 user 消息是末条（其后没有 AI 回复：失败 / 中断 / 待发送），先删掉这一轮
   *  再回填——删除与回填在 _ops.reaskLastTurn。错误卡「重试」也走本通道，但带
   *  的 seq 同样参与末条判定。 */
  private async _onReask(e: CustomEvent<{ content: string; images?: { data: string; media_type: string }[]; seq?: number }>): Promise<void> {
    const content = e.detail?.content ?? "";
    if (!content) return;
    // 先同步回填（问题立刻出现在输入框），删轮是异步的、不影响编辑
    this.draft = content;
    this._pendingImages = e.detail?.images ?? [];
    this.requestUpdate();
    // 流式期间输入框禁用，不抢焦点；停止后再点重问可聚焦编辑
    if (!this.viewState.streaming) {
      const ib = this.renderRoot.querySelector("input-box") as { focus?: () => void } | null;
      ib?.focus?.();
    }
    await this._ops.reaskLastTurn(e.detail?.seq);
  }

  private _onOpenPstEmail = (e: CustomEvent<{ path: string }>): Promise<void> => this._pv.onOpenPstEmail(e);
  private _onPreviewDirty = (e: CustomEvent<{ dirty: boolean }>): void => this._pv.onPreviewDirty(e);
  private _closePreviewDirect = (): Promise<void> => this._pv.closeDirect();
  private _closePreview = (): Promise<void> => this._pv.close();
  private _onPreviewBack = (): Promise<void> => this._pv.onPreviewBack();
  private _onPreviewSaved = (e: CustomEvent<{ content: string }>): void => this._pv.onSaved(e);
  private _onPreviewSaveFailed = (e: CustomEvent<{ message: string }>): void => this._pv.onSaveFailed(e);
  private _onPathCopied = (e: CustomEvent<{ ok: boolean }>): void => this._pv.onPathCopied(e);
  private _onBookmarkAdded = (): void => this._pv.onBookmarkAdded();
  private _onBookmarkDuplicate = (): void => this._pv.onBookmarkDuplicate();
  private _onBookmarkFull = (): void => this._pv.onBookmarkFull();
  private _onPreviewCopyFailed = (): void => this._pv.onCopyFailed();

  private _pushToast(message: string, level: "success" | "error" | "info", duration: number): void {
    pushLocalToast(this, message, level, duration);
  }

  private _renderEmployeeBar(session: Session): unknown { return this._assign.renderEmployeeBar(session); }

  private _renderNotIndexedHint(): unknown {
    return html`<div class="not-indexed-hint">
      该文件未索引，无法预览。<br>请先执行 doclens index 后重试。
    </div>`;
  }

  render() {
    const s = this.viewState;
    if (s.state === "initial") {
      return html`
        <div class="initial-stack">
          <welcome-pane
            variant="onboarding"
            heroicon="bot"
            heading="你的个人 AI 助手"
            subheading="检索 {workdir} 知识库引用原文作答，也能读写代码、执行命令帮你开发"
            .modes=${[
              { label: "知识库问答", icon: "search" },
              { label: "AI Coding", icon: "code" },
            ]}
            .examples=${[
              "总结《2025网络安全趋势报告》的核心趋势",
              "5G 与 6G 的关键技术差异是什么？",
              "对比两篇量子计算报告的观点异同",
              "把这段 Python 脚本改成异步并发并解释改动",
            ]}
            ?hideWorkdirOnMobile=${true}
            .workdir=${store.getState().status?.workdir ?? ""}
          ></welcome-pane>
          <history-list
            title="历史会话"
            type="chat"
            ?clearing=${this._history.clearing}
            .sessions=${this._history.sessions}
            .activeId=${this._history.highlightSessionId}
            .page=${this._history.page}
            ?hasMore=${this._history.hasMore}
            .starPin=${this._history.starPin}
            .searchQ=${this._history.search?.q ?? null}
            .searchMatched=${this._history.matched ?? 0}
            ?filterable=${true}
            .sessionFilter=${this._history.sessionFilter}
            @session-filter-change=${(e: CustomEvent<{ filter: SessionFilter }>) => void this._history.setSessionFilter(e.detail.filter)}
            ?importable=${true}
            @select=${(e: CustomEvent<{ session: Session }>) => this._loadSession(e.detail.session)}
            @toggle-star=${(e: CustomEvent<{ session: Session; starred: boolean }>) => void this._history.toggleStar(e.detail.session.id, e.detail.starred)}
            @fork=${(e: CustomEvent<{ session: Session }>) => this._ops.openFork(e.detail.session)}
            @delete=${(e: CustomEvent<{ session: Session }>) => this._ops.openDeleteSession(e.detail.session)}
            @page-change=${(e: CustomEvent<{ page: number }>) => void this._history.goToPage(e.detail.page)}
            @star-pin-change=${(e: CustomEvent<{ value: boolean }>) => void this._history.setStarPin(e.detail.value)}
            @search=${() => { this._historySearchOpen = true; }}
            @exit-search=${() => void this._history.exitSearch()}
            @clear=${() => void this._history.clear()}
            @import=${() => this._ops.importHistory()}>
          </history-list>
          <div class="input-row">
            <input-box
              class="text-input"
              placeholder="问助手任何问题..."
              .buttonLabel=${"发送"}
              multiline
              attachments
              .historyItems=${this._historyItems}
              .value=${this.draft}
              .images=${this._pendingImages}
              .skillItems=${this._skills.recentItems}
              .slashItems=${this._skills.candidates}
              @input-change=${(e: any) => (this.draft = e.detail.value)}
              @images-change=${(e: any) => (this._pendingImages = e.detail.images)}
              @image-reject=${(e: any) => this._pushToast(e.detail.reason, "error", 4000)}
              @skill-menu-open=${() => this._skills.onMenuOpen()}
              @skill-pick=${(e: CustomEvent<{ name: string }>) => this._skills.pickFromMenu(e.detail.name)}
              @skill-pick-empty=${(e: CustomEvent<{ name: string }>) => this._skills.prefillOnly(e.detail.name)}
              @skill-browse=${() => this._skills.openDialog()}
              @submit=${this._submit}>
            </input-box>
          </div>
        </div>
        <toast-stack></toast-stack>
        ${this._dialogs.skill()}
        ${this._dialogs.visionGate()}
        ${this._dialogs.fallbackReminder()}
        ${this._dialogs.fork()}
        ${this._dialogs.deleteSession()}
        ${this._dialogs.import()}
        ${this._dialogs.historySearch()}
      `;
    }
    const hasPreview = this.previewOpen;
    // 输入框状态播报（aria-live）：给屏幕阅读器说明禁用原因
    const composerStatus = s.pendingAsk
      ? "输入框已锁定：请先在上方卡片中选择答案"
      : s.streaming
        ? "正在生成回复，可点击停止按钮中断"
        : "";
    // mobile=true 时 preview-pane 渲染自带 mobile-header（返回/目录/高亮/
    // more=字号·编辑·下载·上传），与文件/搜索 tab 移动端对齐；桌面端传
    // false 保留常规 header。mobile 模式下 noHeader 属性被忽略，无需传。
    const previewPane = (mobile: boolean) => isPstFilePath(this._preview.path)
      ? html`<pst-email-list
          .pstPath=${this._preview.path}
          @open-email=${this._onOpenPstEmail}>
        </pst-email-list>`
      : html`<preview-pane
      ?mobile=${mobile}
      path=${this._preview.path}
      language=${this._preview.language}
      content=${this._preview.content}
      .keyword=${this._previewKeyword}
      ?writable=${this._preview.writable}
      .sizeBytes=${this._preview.sizeBytes}
      .pages=${this._preview.pages}
      .pageStarts=${this._preview.pageStarts}
      .attachments=${this._preview.attachments}
      .tokens=${this._preview.tokens}
      ?showBack=${isPstEmailPath(this._preview.path)}
      backLabel="邮件列表"
      @back=${this._onPreviewBack}
      @dirty-change=${this._onPreviewDirty}
      @saved=${this._onPreviewSaved}
      @save-failed=${this._onPreviewSaveFailed}
      @path-copied=${this._onPathCopied}
      @copy-failed=${this._onPreviewCopyFailed}
      @bookmark-added=${this._onBookmarkAdded}
      @bookmark-duplicate=${this._onBookmarkDuplicate}
      @bookmark-full=${this._onBookmarkFull}
    </preview-pane>`;
    return html`
      <toast-stack></toast-stack>
      <div class="focus-body ${hasPreview ? "has-preview" : ""}">
        <focus-header
          back-label="新会话"
          title=${s.currentSession?.title ?? ""}
          meta=${`${s.messages.length} 条消息`}
          .actions=${this._headerActions}
          @back=${this._requestBackToInitial}>
        </focus-header>
        <div class="focus-main ${hasPreview ? "has-preview" : ""}"
             style="--preview-pane-width: ${this._previewPaneWidth}px">
          ${s.currentSession?.mode === "employee" ? this._renderEmployeeBar(s.currentSession) : null}
          <div class="split-row">
          <chat-stream
            .nodes=${mergeTimeline(this._rewindDividers, s.messages, this._reviews, this._result)}
            .modelName=${store.getState().status?.model_name ?? null}
            .thinkingDepth=${store.getState().status?.thinking_depth ?? null}
            ?rewindDisabled=${s.streaming}
            ?generating=${s.streaming}
            ?recovering=${this._genPollTimer !== undefined}
            .lastError=${s.lastError}
            .lastErrorDetail=${s.lastErrorDetail}
            ?interjectPending=${this._interjectPending}
            .assignmentStopping=${this._assignmentStopping}
            @reference-click=${this._onReferenceClick}
            @reask=${this._onReask}
            @rewind=${(e: CustomEvent<{ seq: number; content: string; images?: { data: string; media_type: string }[] }>) => this._ops.openRewind(e)}
            @export-upto=${(e: CustomEvent<{ seq: number }>) => void this._ops.exportSession(e.detail.seq)}
            @delete-turn=${(e: CustomEvent<{ seq: number }>) => this._ops.openDeleteTurn(e)}
            @interject-request=${this._onInterjectRequest}
            @chat-nav-state=${this._onChatNavState}
            @assignment-open=${this._onAssignmentOpen}
            @assignment-stop=${this._onAssignmentStop}
            @copy-failed=${() => this._pushToast("复制失败，请手动选择文本", "error", 5000)}>
          </chat-stream>
          ${this._activeAsk
            ? html`<ask-card
                .ask=${this._activeAsk}
                @ask-done=${this._onAskDone}>
              </ask-card>`
            : null}
          ${hasPreview ? html`
            <div class="splitter desktop-only"
                 role="separator"
                 aria-orientation="vertical"
                 aria-label="调整预览栏宽度"
                 @mousedown=${this._onSplitterMouseDown}></div>
            <div class="preview-pane-wrap desktop-only">
              <button class="preview-close" type="button" aria-label="关闭预览"
                      @click=${this._closePreview}><doclens-icon name="x"></doclens-icon></button>
              ${this.previewError === "NOT_INDEXED"
                ? this._renderNotIndexedHint()
                : previewPane(false)}
            </div>` : null}
          </div>
        </div>
        <div class="input-bar">
          <span class="sr-only" role="status" aria-live="polite">${composerStatus}</span>
          <input-box
            class="text-input"
            placeholder=${s.pendingAsk ? "请在上方卡片中选择答案…" : s.streaming ? "正在生成，可点击停止…" : "继续提问..."}
            .buttonLabel=${"发送"}
            multiline
            attachments
            .historyItems=${this._historyItems}
            ?streaming=${s.streaming || !!s.pendingAsk}
            .value=${this.draft}
            .images=${this._pendingImages}
            .skillItems=${this._skills.recentItems}
            .slashItems=${this._skills.candidates}
            @input-change=${(e: any) => (this.draft = e.detail.value)}
            @images-change=${(e: any) => (this._pendingImages = e.detail.images)}
            @image-reject=${(e: any) => this._pushToast(e.detail.reason, "error", 4000)}
            @skill-menu-open=${() => this._skills.onMenuOpen()}
            @skill-pick=${(e: CustomEvent<{ name: string }>) => this._skills.pickFromMenu(e.detail.name)}
            @skill-pick-empty=${(e: CustomEvent<{ name: string }>) => this._skills.prefillOnly(e.detail.name)}
            @skill-browse=${() => this._skills.openDialog()}
            @submit=${this._submit}
            @stop=${this._stop}>
          </input-box>
        </div>
      </div>
      ${hasPreview ? html`
        <div class="preview-overlay" data-ptr-off>
          ${this.previewError === "NOT_INDEXED" || isPstFilePath(this._preview.path)
            /* 未索引 / PST 邮件列表没有 preview-pane 托管头部，
               保留 focus-header 提供返回导航 */
            ? html`
                <focus-header
                  back-label="返回"
                  title=${this._preview.path}
                  @back=${this._onPreviewBack}>
                </focus-header>
                ${this.previewError === "NOT_INDEXED"
                  ? this._renderNotIndexedHint()
                  : previewPane(false)}`
            : previewPane(true)}
        </div>` : null}
      ${this._dialogs.skill()}
      ${this._dialogs.rename()}
      ${this._dialogs.visionGate()}
      ${this._dialogs.fallbackReminder()}
      ${this._dialogs.interject()}
      ${this._dialogs.info()}
      ${this._dialogs.rewind()}
      ${this._dialogs.deleteTurn()}
      ${this._dialogs.compact()}
    `;
  }

}

declare global {
  interface HTMLElementTagNameMap {
    "chat-view": ChatView;
  }
}
