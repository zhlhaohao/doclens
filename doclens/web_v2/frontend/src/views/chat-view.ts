import { LitElement, html, nothing } from "lit";
import { chatViewStyles } from "../styles/chat-view-styles";
import {
  renderCompactDialog,
  renderDeleteSessionDialog,
  renderDeleteTurnDialog,
  renderFallbackReminderDialog,
  renderForkDialog,
  renderHistorySearchDialog,
  renderImportDialog,
  renderInfoDialog,
  renderInterjectDialog,
  renderRenameDialog,
  renderRewindDialog,
  renderSkillDialog,
  renderVisionGateDialog,
} from "./chat-dialogs";
import { customElement, state } from "lit/decorators.js";

import { store, actions } from "../state/store";
import { StreamIdleTimeoutError } from "../api/client";
import { loadSessionMemory } from "../utils/session-memory";
import type { Session, SessionFilter, ChatMessage, ToolStep, PendingAsk } from "../state/types";
import { chatStream, stopChat, interject } from "../api/chat";
import type { ChatStreamEvent } from "../api/chat";
import { validateAskQuestions } from "../api/ask";
import "../components/ask-card";
import { createSession, fetchSessionDetail, fetchChatTrace } from "../api/sessions";
import { getAssignment, stopAssignment } from "../api/employees";
import { assignmentCardsOf } from "../utils/assignment-cards";
import { getStatus } from "../api/status";
import { router, focusHistory } from "../router/router";
import { PreviewController } from "../utils/preview-controller";
import { ChatSessionOpsController } from "../utils/chat-session-ops-controller";
import { ChatHistoryController } from "../utils/chat-history-controller";
import { ChatSkillsController } from "../utils/chat-skills-controller";
import { sanitizeUpstreamError } from "../utils/upstream-error";
// 向后兼容再导出：checkSlashSubmit 已迁至 chat-skills-controller（纯函数模块）
export { checkSlashSubmit } from "../utils/chat-skills-controller";
import { isPstFilePath, isPstEmailPath } from "../api/pst";
import type { SkillInfo } from "../api/skills";
import { buildChatTimeline, mergeTimeline, type RewindDivider, type ReviewNode, type AssignmentResultNode } from "./chat-timeline";
import type { ChatStream } from "../components/chat-stream";
import { lastModelSwitch, presetNameOf } from "../components/chat-tool-trace";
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
import type { FocusHeaderAction } from "../components/focus-header";

/** 流事件归属判定（导出供单测）：本次流只许写回发起它的会话。
 *  用户中途切到别的对话/回欢迎页后，事件静默丢弃——否则别的对话会实时
 *  冒出本轮的思考步骤与工具卡片（「另一个页面同步收到实时消息」）。 */
export function streamOwnedBy(
  chat: { state: string; currentSession: { id: string } | null },
  sessionId: string,
): boolean {
  return chat.state === "focus" && chat.currentSession?.id === sessionId;
}

/** 将一个流式事件不可变地应用到 messages，返回新数组；非 assistant 末条则原样返回。 */
export function applyStreamEvent(messages: ChatMessage[], ev: ChatStreamEvent): ChatMessage[] {
  if (messages.length === 0) return messages;
  const last = messages[messages.length - 1];
  if (last.role !== "assistant") return messages;
  const head = messages.slice(0, -1);

  if (ev.type === "token") {
    return [...head, { ...last, content: last.content + ev.text }];
  }
  if (ev.type === "thinking") {
    // 全程累积供「思考内容」弹窗查看（2026-12-29 起取消正文开始后丢弃的
    // 截断，与后端 _thinking_full 口径一致）；双行滑窗仅在 content==="" 时渲染
    return [...head, { ...last, thinking: (last.thinking ?? "") + ev.delta }];
  }
  if (ev.type === "progress") {
    // 生成进度心跳（2026-12-07）：长生成期间给占位气泡存活信号。
    // 正文已开始即不再更新（同 thinking 的撤下语义）。
    if (last.content !== "") return messages;
    return [...head, { ...last, progress: {
      tokens: ev.tokens, elapsed_sec: ev.elapsed_sec, phase: ev.phase,
      round_tokens: ev.round_tokens, round_elapsed_sec: ev.round_elapsed_sec,
      model: ev.model, model_label: ev.model_label, thinking_depth: ev.thinking_depth,
    } }];
  }
  if (ev.type === "tool_call") {
    const step: ToolStep = { tool_use_id: ev.tool_use_id, name: ev.name, input: ev.input, status: "running" };
    return [...head, { ...last, tool_steps: [...(last.tool_steps ?? []), step] }];
  }
  if (ev.type === "tool_result") {
    const tool_steps = (last.tool_steps ?? []).map((s) =>
      s.tool_use_id === ev.tool_use_id
        ? { ...s, output: ev.output, is_error: ev.is_error, duration_ms: ev.duration_ms,
            status: (ev.is_error ? "error" : "done") as ToolStep["status"] }
        : s
    );
    return [...head, { ...last, tool_steps }];
  }
  if (ev.type === "references") {
    return [...head, { ...last, references: ev.items }];
  }
  return messages;
}

/** 流式中断（连接断开 / 异常）时调用：把残留 running 步骤标记为 error（output「（已中断）」）。
 *  无 running 步骤则原样返回同一引用。 */
export function finalizeInterruptedMessages(messages: ChatMessage[]): ChatMessage[] {
  const hasRunning = messages.some(
    (m) => m.role === "assistant" && (m.tool_steps ?? []).some((s) => s.status === "running"),
  );
  if (!hasRunning) return messages;
  return messages.map((m) => {
    if (m.role !== "assistant" || !m.tool_steps) return m;
    return {
      ...m,
      tool_steps: m.tool_steps.map((s) =>
        s.status === "running"
          ? { ...s, status: "error" as const, is_error: true, output: s.output ?? "（已中断）" }
          : s,
      ),
    };
  });
}

/** 会话 usage 状态：占用口径（最近一次调用）+ 命中率口径（全会话累计）。 */
export interface SessionUsageState {
  /** 最近一次调用的总输入 = input + cache_read + cache_creation（上下文峰值占用） */
  used: number;
  contextWindow: number;
  /** 全会话累计 cache_read tokens（命中率分子） */
  cacheReadTotal: number;
  /** 全会话累计总输入 tokens（命中率分母） */
  inputTotal: number;
  /** 最近一次调用的总输入（input + cache_read + cache_creation） */
  lastUsed: number;
  /** 最近一次调用的 cache_read tokens（单次命中率分子） */
  lastRead: number;
  /** 全会话 LLM 调用次数 */
  calls: number;
  /** 最后一条 usage 条目的 seq（压缩晚于此值 → 占用显示压缩后估算） */
  lastSeq: number;
}

/** 单条 usage 样本（SSE 事件或落库条目解析后的四字段）。 */
interface UsageSample {
  input: number;
  read: number;
  creation: number;
  contextWindow: number;
  /** 条目 seq（SSE 实时事件无 seq，用 MAX_SAFE_INTEGER 表「晚于一切落库条目」） */
  seq: number;
}

/** 把一条 usage 样本不可变地并入聚合状态——SSE 实时事件与恢复态
 *  items 聚合共用同一口径（used 取末条 / cache_read·总输入·次数累计），
 *  漏改一处则「流式期间」与「刷新后」显示分叉。 */
export function applyUsageEvent(
  prev: SessionUsageState | null,
  sample: UsageSample,
): SessionUsageState {
  const used = sample.input + sample.read + sample.creation;
  return prev === null
    ? {
        used,
        contextWindow: sample.contextWindow,
        cacheReadTotal: sample.read,
        inputTotal: used,
        lastUsed: used,
        lastRead: sample.read,
        calls: 1,
        lastSeq: sample.seq,
      }
    : {
        ...prev,
        used,
        cacheReadTotal: prev.cacheReadTotal + sample.read,
        inputTotal: prev.inputTotal + used,
        lastUsed: used,
        lastRead: sample.read,
        calls: prev.calls + 1,
        lastSeq: Math.max(prev.lastSeq, sample.seq),
      };
}

/** 从 session_items 聚合全部 kind="usage" 条目（会话信息弹窗）：
 *  used 取最后一条（上下文占用），cache_read/总输入/调用次数全程累加
 *  （累计缓存命中率，2026-09-17 与 LLM trace 落盘同期加）；
 *  单条坏 JSON 跳过，不影响其余聚合。 */
export function aggregateUsage(
  items: Array<{ kind: string; payload: string; seq?: number }>,
): SessionUsageState | null {
  let state: SessionUsageState | null = null;
  for (const item of items) {
    if (item.kind !== "usage") continue;
    let p: Record<string, unknown>;
    try {
      p = JSON.parse(item.payload) as Record<string, unknown>;
    } catch {
      continue;
    }
    state = applyUsageEvent(state, {
      input: Number(p.input_tokens ?? 0),
      read: Number(p.cache_read_input_tokens ?? 0),
      creation: Number(p.cache_creation_input_tokens ?? 0),
      contextWindow: Number(p.context_window ?? 0),
      seq: Number(item.seq ?? -1),
    });
  }
  return state;
}

/** 会话信息弹窗分母优先实时窗口：detail 携带当前 runtime 配置值（与压缩
 *  决策同源）时覆盖 usage 历史快照——配置热更后旧会话显示不再停滞旧窗口；
 *  live ≤ 0（agent 未装配）或无 usage 数据时保持原值。 */
export function applyLiveWindow(
  usage: SessionUsageState | null,
  liveWindow: number,
): SessionUsageState | null {
  if (usage === null || !(liveWindow > 0)) return usage;
  return { ...usage, contextWindow: liveWindow };
}

/** 会话压缩信息（会话信息弹窗，ADR-0026）： */
export interface SessionCompactionState {
  /** 全会话压缩次数（kind="compacted" 条目数） */
  count: number;
  /** 最近一次压缩时间（条目 created_at，ISO 字符串；旧后端无此字段为 null） */
  lastAt: string | null;
  /** 最近一次压缩前的估算 tokens */
  lastPreTokens: number;
  /** 最近一次压缩后的消息负载估算 tokens（不含 system prompt/工具表） */
  lastPostTokens: number;
  /** 最后一条 compacted 条目的 seq（晚于 usage.lastSeq → 占用显示估算） */
  lastSeq: number;
}

/** 从 session_items 聚合全部 kind="compacted" 条目（会话信息弹窗）：
 *  计数 + 最后一条（按 seq 序遍历取最后，含 created_at / pre_tokens /
 *  post_tokens / seq）；单条坏 JSON 计数但跳过元数据读取；无条目返回 null。 */
export function aggregateCompaction(
  items: Array<{ kind: string; payload: string; created_at?: string | null; seq?: number }>,
): SessionCompactionState | null {
  let count = 0;
  let lastAt: string | null = null;
  let lastPreTokens = 0;
  let lastPostTokens = 0;
  let lastSeq = -1;
  for (const item of items) {
    if (item.kind !== "compacted") continue;
    count += 1;
    try {
      const p = JSON.parse(item.payload) as Record<string, unknown>;
      lastPreTokens = Number(p.pre_tokens ?? 0);
      lastPostTokens = Number(p.post_tokens ?? 0);
    } catch {
      // 坏 JSON 仍计数，元数据沿用上一条
    }
    lastAt = item.created_at ?? lastAt;
    lastSeq = Math.max(lastSeq, Number(item.seq ?? -1));
  }
  if (count === 0) return null;
  return { count, lastAt, lastPreTokens, lastPostTokens, lastSeq };
}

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
  /** 视觉能力拦截对话框（ADR-0034 L3）：当前模型不支持视觉时弹出，引导
   *  跳设置页切换；拦截的消息/图保留在草稿与暂存区。 */
  @state() private _visionGateOpen = false;
  /** 历史会话搜索对话框（ADR-0070）：搜索图标 → 关键字 + 范围 → 列表进搜索态。 */
  @state() private _historySearchOpen = false;
  /** 上一回合的兜底切换记录（ADR-0061 补充）：{base, fallback} = 被切掉的主模型
   *  与切到的兜底（预设名口径）。非空 = 下一条消息发送前要检查激活预设是否
   *  已变——未变则弹提醒框（继续发送会先再撞一次主模型耗尽）。回合结束/
   *  切换会话时置 null；_loadSession 回看时从末条 assistant 的 model_switch
   *  步骤恢复。 */
  private _lastSwitch: { base: string; fallback: string } | null = null;
  @state() private _fallbackReminderOpen = false;
  /** 提醒框放行后待重发的消息（与图片）——「继续发送」据此重入 _submit。 */
  private _reminderProceed: { message: string; images?: { data: string; media_type: string }[] } | null = null;
  /** 当前渲染的 ask 卡片载荷（交互态→摘要态由卡片内部管理；
   *  与 store.pendingAsk 分离：提交后输入恢复但摘要保留至流结束） */
  @state() private _activeAsk: PendingAsk | null = null;
  /** 导入确认框状态（2026-10-29：替代 window.confirm——后者被浏览器
   *  「阻止此页面创建更多对话框」静默返回 false 时，导入表现为毫无反应）。
   *  phase=exists 表示后端回报同 id 已存在，等待用户选择「作为副本导入」。 */
  @state() private previewOpen = false;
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

  /** 预填技能前缀 `/name `（尾随空格，斜杠下拉不会误弹），聚焦输入框续写问题。 */
  private _prefillSkill(name: string) {
    this.draft = `/${name} `;
    this.renderRoot.querySelector<HTMLInputElement>("input-box.text-input")?.focus();
  }

  /** 对话框模板适配器（AP-1 模板域外迁）：把视图状态与回调接到
   *  views/chat-dialogs.ts 的纯模板函数——视图不再持有模板细节。 */
  private _dialogs = {
    skill: () => renderSkillDialog({
      open: this._skills.dialogOpen,
      skills: this._skills.candidates,
      error: this._skills.error,
      onPick: (e: CustomEvent<{ skill: SkillInfo }>) => this._skills.pickFromDialog(e.detail.skill, !!this.draft.trim()),
      onCancel: () => this._skills.cancelDialog(),
    }),
    rename: () => renderRenameDialog({
      open: this._ops.renameDialogOpen,
      session: this.viewState.currentSession,
      onSubmit: (e) => this._ops.submitRename(e),
      onCancel: () => this._ops.cancelRename(),
    }),
    visionGate: () => renderVisionGateDialog({
      open: this._visionGateOpen,
      modelName: store.getState().status?.model_name ?? "",
      onGotoSettings: this._gotoModelSettings,
      onCancel: () => { this._visionGateOpen = false; },
    }),
    fallbackReminder: () => renderFallbackReminderDialog({
      open: this._fallbackReminderOpen,
      baseModel: this._lastSwitch?.base ?? "",
      fallbackModel: this._lastSwitch?.fallback ?? "",
      onProceed: () => this._onReminderProceed(),
      onGotoSettings: () => {
        this._fallbackReminderOpen = false;
        // 草稿已留在输入框（_submit 拦截时回填），切完模型回来重发即可
        this._gotoModelSettings();
      },
      onCancel: () => { this._fallbackReminderOpen = false; },
    }),
    interject: () => renderInterjectDialog({
      open: this._interjectDialogOpen,
      onSubmit: this._onInterjectSubmit,
      onCancel: this._onInterjectCancel,
    }),
    historySearch: () => renderHistorySearchDialog({
      open: this._historySearchOpen,
      prefillQ: this._history.search?.q ?? "",
      prefillScope: this._history.searchScope,
      onSubmit: (e) => {
        this._historySearchOpen = false;
        void this._history.startSearch(e.detail.q, e.detail.scope);
      },
      onCancel: () => { this._historySearchOpen = false; },
    }),
    info: () => {
      if (!this._infoDialogOpen || !this.viewState.currentSession) return nothing;
      // 占用口径：压缩晚于最近一次 LLM 调用时，最近实测已不代表当前上下文
      // （历史已被摘要替换）——显示压缩后估算并标注；下轮对话实测覆盖
      const usage = this._sessionUsage;
      const compaction = this._sessionCompaction;
      const useEstimate =
        compaction !== null &&
        compaction.lastPostTokens > 0 &&
        compaction.lastSeq > (usage?.lastSeq ?? -1);
      return renderInfoDialog({
        open: true,
        info: {
          sessionId: this.viewState.currentSession.id,
          used: useEstimate ? compaction!.lastPostTokens : usage?.used ?? null,
          usedIsEstimate: useEstimate,
          contextWindow: usage?.contextWindow ?? 0,
          cacheReadTotal: usage?.cacheReadTotal ?? null,
          inputTotal: usage?.inputTotal ?? null,
          calls: usage?.calls ?? 0,
          lastCallRead: usage ? usage.lastRead : null,
          lastCallUsed: usage?.lastUsed ?? 0,
          compactionCount: compaction?.count ?? 0,
          lastCompactedAt: compaction?.lastAt ?? null,
          lastPreTokens: compaction?.lastPreTokens ?? null,
        },
        onClose: this._onInfoClose,
        onCopyFailed: () => this._pushToast("复制失败，请手动选择文本", "error", 5000),
      });
    },
    rewind: () => renderRewindDialog({
      state: this._ops.rewindDialog,
      sessionId: this.viewState.currentSession?.id ?? null,
      onConfirm: (e) => this._ops.confirmRewind(e),
      onCancel: () => this._ops.cancelRewind(),
    }),
    deleteTurn: () => renderDeleteTurnDialog({
      state: this._ops.deleteTurnDialog,
      onConfirm: (e) => this._ops.confirmDeleteTurn(e),
      onCancel: () => this._ops.cancelDeleteTurn(),
    }),
    deleteSession: () => renderDeleteSessionDialog({
      state: this._ops.deleteSessionDialog,
      onConfirm: () => void this._ops.confirmDeleteSession(),
      onCancel: () => this._ops.cancelDeleteSession(),
    }),
    compact: () => renderCompactDialog({
      state: this._ops.compactDialog,
      onConfirm: () => void this._ops.confirmCompact(),
      onCancel: () => this._ops.cancelCompact(),
    }),
    fork: () => renderForkDialog({
      session: this._ops.forkSession as unknown as Session | null,
      onConfirm: () => void this._ops.confirmFork(),
      onCancel: () => this._ops.cancelFork(),
    }),
    import: () => renderImportDialog({
      state: this._ops.importDialog,
      onConfirm: (e) => void this._ops.confirmImport(e),
      onCancel: () => this._ops.cancelImport(),
    }),
  };
  private get previewContent() { return this._preview.content; }
  private get previewPath() { return this._preview.path; }
  private get previewLanguage() { return this._preview.language; }
  private get previewWritable() { return this._preview.writable; }
  private get previewError() { return this._preview.notIndexed ? "NOT_INDEXED" as const : null; }
  private get previewPages() { return this._preview.pages; }
  private get previewPageStarts() { return this._preview.pageStarts; }
  private get previewTokens() { return this._preview.tokens; }
  private get previewAttachments() { return this._preview.attachments; }
  /** 文件字节数（ADR-0046 编辑阈值判定用）。 */
  private get previewSizeBytes() { return this._preview.sizeBytes; }
  @state() private _previewPaneWidth = ChatView.PREVIEW_PANE_WIDTH_DEFAULT;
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
  private _assignmentPollTimer: number | undefined;
  @state() private _assignmentStopping: ReadonlySet<string> = new Set();
  /** 当前派活会话的归属（_loadSession 从 detail 取；员工条面包屑用）。 */
  @state() private _origin: { sessionId: string; title: string | null; requestId: string } | null = null;
  /** 回退确认框载荷（null = 关闭）：seq 锚点 / content 回填内容 / deadCount 折叠数。 */
  private _unsubscribe?: () => void;
  /** 上次 store 通知时看到的 view（检测「切回 chat」那一刻，见 _onStoreChange） */
  private _lastViewSeen: import("../state/types").ViewId | undefined;
  /** 当前流式请求的中断控制器；_stop() 会 abort 它并通知后端停。 */
  private _abortController: AbortController | null = null;
  /** 断开续跑轮询定时器（ADR-0028）：恢复态 generating 占位期间 5s 轮询
   *  detail，跑完自动刷新展示；离开会话/停止后清除。 */
  private _genPollTimer?: number;
  /** 轮询期上次完整 detail 的 items 数 / 周期计数（多回合后台流程刷新用） */
  private _genPollItems = -1;
  private _genPollTick = 0;
  /** 断流恢复重试（首次失败/断网时 setTimeout，成功/有流后清零）。 */
  private _recoveryRetryTimer?: number;
  private _recoveryRetryDelayMs = 5000;
  /** 本地流读取结束时忽略 once 级在线/回前台恢复，防正常收尾竞态。 */
  private _suppressLifecycleRecovery = false;
  /** 插话在途（ADR-0048）：true = 已提交待送达（按钮「已插入」禁点），
   *  interject_ack 送达后回落；回合结束由丢弃 toast 兜底复位。 */
  @state() private _interjectPending = false;
  /** 插话输入框（ADR-0048）：true = 打开原生 dialog。 */
  @state() private _interjectDialogOpen = false;
  /** 移动视口（≤1023px，与 chat-stream 悬浮三钮组的隐藏断点同口径）：
   *  移动端空间有限，会话导航（回顶 / 展开思考 / 回底）收进顶栏「更多」
   *  菜单（2026-11-06）；桌面端仍用悬浮三钮组，菜单项不重复。 */
  @state() private _isMobileViewport = ChatView._probeMobileViewport();
  private _mqMobileViewport?: MediaQueryList;
  private _onMobileViewportChange = (): void => {
    this._isMobileViewport = ChatView._probeMobileViewport();
  };

  private static _probeMobileViewport(): boolean {
    return typeof window.matchMedia === "function"
      && window.matchMedia("(max-width: 1023px)").matches;
  }

  connectedCallback() {
    super.connectedCallback();
    void this._history.load();
    // 会话库恢复完成（ADR-0047 SSE sessions_restored）：重拉历史列表；
    // 当前打开的会话若已不存在（比备份旧），清空消息流回到欢迎页。
    window.addEventListener("cortex:sessions-restored", this._onSessionsRestored);
    document.addEventListener("visibilitychange", this._onConnectionOpportunity);
    window.addEventListener("pageshow", this._onConnectionOpportunity);
    window.addEventListener("online", this._onConnectionOpportunity);
    this._unsubscribe = store.subscribe(() => this._onStoreChange());
    this._loadPreviewPaneWidth();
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


  /** 移动端会话导航动作（顶栏「更多」菜单）：桌面由 chat-stream 悬浮
   *  三钮组承担，移动端空间不足收进菜单（2026-11-06）。
   *  可用性/文案取自 chat-stream 实时状态（trace 条数 / 是否全部展开），
   *  状态变化经 chat-nav-state 事件回灌重渲染。 */
  private get _mobileNavActions(): FocusHeaderAction[] {
    if (!this._isMobileViewport) return [];
    const stream = this._streamEl;
    const hasTrace = (stream?.traceCount ?? 0) > 0;
    const allExpanded = stream?.allTracesExpanded ?? false;
    return [
      {
        label: "回到顶部",
        icon: "arrow-up-to-line",
        row: true,
        onClick: () => this._streamEl?.jumpToTop(),
      },
      {
        label: !hasTrace
          ? "本会话没有思考过程"
          : allExpanded
            ? "收起全部思考过程"
            : "展开全部思考过程",
        icon: "chevrons-down-up",
        row: true,
        disabled: !hasTrace,
        onClick: () => this._streamEl?.toggleAllTraces(),
      },
      {
        label: "回到底部",
        icon: "arrow-down-to-line",
        row: true,
        onClick: () => this._streamEl?.jumpToBottom(),
      },
    ];
  }

  /** chat-stream 导航态变化（trace 增减 / 展开态翻转）：刷新菜单文案与可用性。 */
  private _onChatNavState = (): void => {
    this.requestUpdate();
  };

  /** focus-header more 菜单动作：刷新/会话改名/会话信息（仅当前会话存在时出现）。 */
  private get _headerActions() {
    if (!this.viewState.currentSession) return [];
    return [
      ...this._mobileNavActions,
      {
        label: "刷新会话",
        icon: "refresh-cw",
        onClick: () => { void this.refresh(); },
      },
      {
        label: "重命名",
        icon: "pencil",
        onClick: () => { this._ops.openRename(); },
      },
      {
        label: "压缩上下文",
        icon: "archive",
        // 先弹确认框（压缩不可逆替换上下文 + 摘要调用耗时数十秒）
        onClick: () => { this._ops.openCompactConfirm(); },
      },
      {
        label: "导出会话",
        icon: "download",
        // ADR-0038：全保真 JSON 浏览器下载（跨实例记忆转移）；纯读不互斥流式
        onClick: () => { void this._ops.exportSession(); },
      },
      {
        label: "会话信息",
        icon: "info",
        // 打开时顺带刷新压缩信息（无 SSE 通道，打开时 re-fetch 聚合补偿实时性）
        onClick: () => {
          this._refreshCompaction();
          this._infoDialogOpen = true;
        },
      },
    ];
  }

  /** 手动压缩当前会话历史（ADR-0026 手动入口）：LLM 摘要落库 compacted
   *  条目，下轮起上下文从摘要开始；对话流展示不受影响。压缩期间模态框

  /** auto 压缩模态兜底收尾（ADR-0056）：SSE done 已到而压缩 done 事件
   *  丢失/未发（未触发压缩、网络丢包）时撤下 running 模态，防止卡死

  /** 重新拉取 detail 并聚合压缩信息（会话信息弹窗打开时刷新）。 */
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


  /** 历史列表星标切换：乐观翻转 starred，但保持列表顺序不变（重排在下次
   *  加载历史时自然发生），失败回滚。 */

  /** 会话改名对话框宿主（<c-dialog> 公共件外壳，AP-3）。 */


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

  /** trace 标题栏「插话」按钮 → 打开原生 dialog（ADR-0048 决策 7）。
   *  入口在生成中才渲染（组件侧控制）；恢复态（无本地流但 generating）
   *  同样可达——按钮显隐由 chat-tool-trace 按 running 步骤判定。 */
  private _onInterjectRequest = (): void => {
    this._interjectDialogOpen = true;
  };

  private _onInterjectCancel = (): void => {
    this._interjectDialogOpen = false;
  };

  /** 提交插话：写会话单槽位，按钮转「已插入」等检查点送达（ack 回落）。
   *  拒绝路径（占用/不在生成）toast 提示，dialog 关闭。 */
  private _onInterjectSubmit = async (
    e: CustomEvent<{ text: string }>,
  ): Promise<void> => {
    const session = store.getState().chat.currentSession;
    const text = e.detail.text;
    if (!session || !text) return;
    this._interjectDialogOpen = false;
    const r = await interject(session.id, text);
    if (r === "ok") {
      this._interjectPending = true;
      this._pushToast("已插入，将在当前步骤完成后送达", "info", 3500);
    } else if (r === "pending") {
      this._pushToast("已有插话在等待送达，请稍候", "info", 3500);
    } else if (r === "not_running") {
      this._pushToast("会话已结束生成，直接发送消息提问即可", "info", 3500);
    } else {
      this._pushToast("插话提交失败，请重试", "error", 3500);
    }
  };

  /** 插话输入 dialog 宿主（<c-dialog> 公共件外壳，AP-3）。 */


  /** 会话信息对话框宿主（2026-09-17；<dialog> 由 updated() showModal）。 */


  private _onInfoClose = () => {
    this._infoDialogOpen = false;
  };

  /** 技能直发（ADR-0016 §3/§4）：斜杠形态消息（/技能名 问题）立即发往当前
   *  会话；initial 态新建会话（mode="skill"）。load_skill 提示由后端 chat.py
   *  检测斜杠前缀注入 hint（与手敲 /技能名 完全同一条链路）。 */
  private async _sendWithSkill(name: string) {
    const question = this.draft.trim();
    if (!question) return;
    this._skills.recordUse(name);
    const message = `/${name} ${question}`;
    this.draft = "";
    if (this.viewState.state === "initial") {
      await this._ensureSession(`${name} · ${question.slice(0, 30)}`, message, "skill");
      await this._sendMessage(message, true);
      return;
    }
    await this._sendMessage(message);
  }

  /** 刷新当前会话（initial 态下拉刷新 / focus 态 more 菜单「刷新会话」入口）：
   *  initial 态重拉历史会话列表，focus 态重拉 detail（断开续跑的手动收口）。 */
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
    this._stopGeneratingPoll();
    this._stopRecoveryRetry();
    this._stopAssignmentPoll();
    this._mqMobileViewport?.removeEventListener("change", this._onMobileViewportChange);
    this._mqMobileViewport = undefined;
    window.removeEventListener("cortex:sessions-restored", this._onSessionsRestored);
    document.removeEventListener("visibilitychange", this._onConnectionOpportunity);
    window.removeEventListener("pageshow", this._onConnectionOpportunity);
    window.removeEventListener("online", this._onConnectionOpportunity);
    window.removeEventListener("popstate", this._onPopState);
  }

  /** 会话库恢复完成（ADR-0047）：重拉历史；当前会话不复存在时回欢迎页。 */
  private _onSessionsRestored = (): void => {
    void void this._history.load();
    const cur = store.getState().chat.currentSession;
    if (cur) {
      void fetchSessionDetail(cur.id, { metaOnly: true })
        .then(() => {
          // 仍存在：消息流可能是恢复前旧态，重拉
          this._loadSession(cur);
        })
        .catch(() => {
          // 会话已随恢复消失（创建晚于备份）：回欢迎页
          this._markTabSession(null);
          actions.setChatState({
            state: "initial",
            currentSession: null,
            messages: [],
            streaming: false,
            pendingAsk: null,
          });
        });
    }
  };

  /** 启动自动恢复（ADR-0028）：上次会话仍在后台生成 → 直接进入该会话
   *  恢复态（generating 占位 + 轮询），否则保持 initial 只高亮。
   *
   *  多标签页防劫持（2026-10-22）：session 记忆存 localStorage，是**全标签页
   *  共享**的——A 页正在生成时新开一页，新页会把 A 的会话自动接管过来，
   *  看起来像「另一个页面也在同步收到实时消息」。自动恢复只对本标签页
   *  生效：sessionStorage 里没有该会话（= 新开的标签页，不是刷新）就放弃。 */
  private async _autoResumeIfGenerating(sessionId: string): Promise<void> {
    if (this._tabSessionId() !== sessionId) return; // 新标签页不继承别的页的在途生成
    try {
      const body = await fetchSessionDetail(sessionId, { metaOnly: true });
      if (!body.generating) return;
      if (store.getState().chat.state !== "initial") return; // 已被用户操作抢占
      this._loadSession({
        id: body.id, type: "chat", title: body.title, preview: body.preview,
        updated_at: body.updated_at, message_count: body.message_count,
      });
    } catch {
      // 网络抖动静默放弃（保持高亮-only 的默认恢复行为）
    }
  }

  /** 手机回前台/联网恢复：重试断流恢复；正常在途流不抢占，正常完成不回访。 */
  private _onConnectionOpportunity = (e: Event): void => {
    if (e.type === "visibilitychange" && document.visibilityState !== "visible") return;
    const chat = store.getState().chat;
    if (
      chat.state !== "focus" || !chat.currentSession
      || (this._suppressLifecycleRecovery && !this._recoveryRetryTimer)
      || (this._abortController && !this._recoveryRetryTimer)
    ) return;
    const needsRecovery = !chat.streaming || this._genPollTimer !== undefined
      || this._recoveryRetryTimer !== undefined;
    if (!needsRecovery) return;
    if (this._recoveryRetryTimer !== undefined) {
      window.clearTimeout(this._recoveryRetryTimer);
      this._recoveryRetryTimer = undefined;
    }
    void this._recoverSession(chat.currentSession, this._abortController !== null);
  };

  private _stopRecoveryRetry(): void {
    if (this._recoveryRetryTimer !== undefined) {
      window.clearTimeout(this._recoveryRetryTimer);
      this._recoveryRetryTimer = undefined;
    }
  }

  /** 流已退场后重拉会话；失败保留 generating 并退避重试，不重复 POST /chat。 */
  private async _recoverSession(session: Session, keepGenerating = false): Promise<void> {
    const cur = store.getState().chat.currentSession;
    if (!cur || cur.id !== session.id) return;
    if (keepGenerating && this._genPollTimer === undefined) {
      // 恢复请求本身也在断网期：先展示后台续跑占位，等联网/回前台/重试。
      actions.setChatState({ streaming: true });
    }
    await this._loadSession(cur);
    const chat = store.getState().chat;
    const recovered = chat.currentSession?.id === session.id
      && (!chat.streaming || this._genPollTimer !== undefined);
    if (recovered) {
      this._stopRecoveryRetry();
      this._recoveryRetryDelayMs = 5000;
      return;
    }
    if (chat.currentSession?.id !== session.id || chat.state !== "focus") return;
    if (this._recoveryRetryTimer !== undefined) return;
    this._recoveryRetryTimer = window.setTimeout(() => {
      this._recoveryRetryTimer = undefined;
      const latest = store.getState().chat.currentSession;
      if (latest?.id === session.id) void this._recoverSession(latest, true);
    }, this._recoveryRetryDelayMs);
    this._recoveryRetryDelayMs = Math.min(this._recoveryRetryDelayMs * 2, 30_000);
  }

  /** generating 轮询（ADR-0028）：占位期间 5s 拉 detail（metaOnly 轻量
   *  端点——只需 generating 标志，不搬全量条目），跑完自动刷新收尾展示；
   *  离开会话 / 停止后自清。 */
  private _startGeneratingPoll(sessionId: string): void {
    this._stopGeneratingPoll();
    this._genPollItems = -1;
    this._genPollTick = 0;
    this._genPollTimer = window.setInterval(async () => {
      const cur = store.getState().chat.currentSession;
      if (!cur || cur.id !== sessionId || store.getState().chat.state !== "focus") {
        this._stopGeneratingPoll();
        return;
      }
      this._genPollTick++;
      try {
        // 后台多回合流程（数字员工派活，ADR-0070）：整个派活是一个后台 task，
        // 中间的评审卡 / 返工轮次在 generating=true 期间就已落库——每 2 个
        // 周期（10s）拉一次完整 detail，items 数增长即刷新时间线，让评审卡
        // 不必等到派活结束才出现。普通对话单回合内 items 不变，无额外刷新。
        if (this._genPollTick % 2 === 0) {
          try {
            const full = await fetchSessionDetail(sessionId);
            const n = (full.items ?? []).length;
            if (this._genPollItems >= 0 && n > this._genPollItems && full.generating) {
              this._genPollItems = n;
              await this._loadSession(cur);
              return;
            }
            this._genPollItems = n;
          } catch {
            /* 完整拉取失败退化为 metaOnly 路径 */
          }
        }
        // 续跑期增量补齐（2026-10-27）：每周期拉 trace 快照，新步骤
        // append 到占位消息——重连后后台继续跑的步骤实时可见（5s 粒度，
        // 工具调用本身 3-30s 一个，够用）。与 SSE 流互斥：占位消息只在
        // 恢复态存在，本地流式轮次的 messages 由事件驱动，不经此处。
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
          if (
            trace.generating
            && chat.currentSession?.id === sessionId
            && chat.state === "focus"
          ) {
            const msgs = chat.messages;
            const last = msgs[msgs.length - 1];
            // 占位消息判定：末条 assistant 且无本地 SSE 流写它（恢复态
            // content 为空）。有新步骤 / 思考流变化才更新，避免无谓渲染。
            if (last?.role === "assistant" && last.content === "") {
              const prev = last.tool_steps ?? [];
              const changed =
                snapshot.length !== prev.length
                || snapshot.some((s, i) =>
                  s.tool_use_id !== prev[i]?.tool_use_id
                  || s.status !== prev[i]?.status);
              const thinking = trace.thinking ?? "";
              const thinkChanged = thinking !== (last.thinking ?? "");
              if (changed || thinkChanged) {
                actions.setChatState({
                  messages: [
                    ...msgs.slice(0, -1),
                    { ...last, tool_steps: snapshot, thinking },
                  ],
                });
              }
            }
          }
        } catch {
          /* 快照失败不阻断 generating 探测（下周期重试） */
        }
        const body = await fetchSessionDetail(sessionId, { metaOnly: true });
        if (!body.generating) {
          this._stopGeneratingPoll();
          await this._loadSession(cur); // 续跑完成：刷新收尾展示
        }
      } catch {
        // 网络抖动继续轮询（下个周期重试）
      }
    }, 5000);
  }

  private _stopGeneratingPoll(): void {
    if (this._genPollTimer !== undefined) {
      window.clearInterval(this._genPollTimer);
      this._genPollTimer = undefined;
    }
  }

  // ---- 派活卡（ADR-0068）：主会话 ↔ 派活会话双向锚点 ----

  /** 当前消息流里全部派活卡（聚合自各 AI 消息的编排工具步骤）。 */
  private _assignmentInfos() {
    return store.getState().chat.messages.flatMap((m) => assignmentCardsOf(m.tool_steps));
  }

  /** 该步骤属于哪个派活（编排工具的 output 里解析 assignment_id）。 */
  private static _stepAssignmentId(s: ToolStep): string | null {
    const info = assignmentCardsOf([s])[0];
    return info ? info.assignment_id : null;
  }

  /** 消息变化后调用：进行中派活的 id 集合变化才启停轮询（store 订阅里
   *  每次 setState 都会走到这里，签名比对避免每 token 重复启停/计算）。 */
  private _assignmentRunningSig = "";
  private _syncAssignmentPoll(): void {
    const ids = this._assignmentInfos().filter((i) => !i.outcome).map((i) => i.assignment_id);
    const sig = ids.join(",");
    if (sig === this._assignmentRunningSig) return;
    this._assignmentRunningSig = sig;
    if (ids.length) this._startAssignmentPoll();
    else this._stopAssignmentPoll();
  }

  private _startAssignmentPoll(): void {
    if (this._assignmentPollTimer !== undefined) return;
    this._assignmentPollTimer = window.setInterval(() => {
      void this._pollAssignments();
    }, 5000);
  }

  private _stopAssignmentPoll(): void {
    if (this._assignmentPollTimer !== undefined) {
      window.clearInterval(this._assignmentPollTimer);
      this._assignmentPollTimer = undefined;
    }
  }

  /** 拉取进行中派活的最新状态，写回持有该派活工具步骤的消息。 */
  private async _pollAssignments(): Promise<void> {
    const running = this._assignmentInfos().filter((i) => !i.outcome);
    if (!running.length) {
      this._stopAssignmentPoll();
      return;
    }
    for (const info of running) {
      try {
        const latest = await getAssignment(info.assignment_id);
        this._patchAssignmentStep(info.assignment_id, latest as unknown as Record<string, unknown>);
      } catch {
        // 404（派活会话被删）或网络抖动：保持现状，下周期重试；
        // 主会话仍能看原始 tool_result 的最后已知状态
      }
    }
  }

  /** 把最新派活状态合并进对应编排步骤的 output（保留原字段）。 */
  private _patchAssignmentStep(assignmentId: string, latest: Record<string, unknown>): void {
    let touched = false;
    const messages = store.getState().chat.messages.map((m) => {
      if (!m.tool_steps) return m;
      let changed = false;
      const steps = m.tool_steps.map((s) => {
        if (s.name !== "dispatch_employee") return s;
        if (ChatView._stepAssignmentId(s) !== assignmentId) return s;
        let prev: Record<string, unknown> = {};
        try {
          prev = JSON.parse(s.output ?? "{}") as Record<string, unknown>;
        } catch { /* 保留空对象 */ }
        changed = true;
        return { ...s, output: JSON.stringify({ ...prev, ...latest }) };
      });
      if (!changed) return m;
      touched = true;
      return { ...m, tool_steps: steps };
    });
    if (touched) actions.setChatState({ messages });
  }

  /** 派活卡点击：跳转派活会话。 */
  private _onAssignmentOpen = async (e: CustomEvent<{ assignmentId: string }>): Promise<void> => {
    const id = e.detail.assignmentId;
    try {
      const body = await fetchSessionDetail(id, { metaOnly: true });
      await this._loadSession({
        id: body.id, type: "chat", title: body.title, preview: body.preview,
        updated_at: body.updated_at, message_count: body.message_count,
        mode: body.mode as Session["mode"], starred: body.starred,
      });
    } catch {
      this._pushToast("派活会话不存在或已删除", "error", 4000);
    }
  };

  /** 派活卡「停止」：走后端 stop_assignment（与主会话级联停止同一入口）。 */
  private _onAssignmentStop = async (e: CustomEvent<{ assignmentId: string }>): Promise<void> => {
    const id = e.detail.assignmentId;
    if (this._assignmentStopping.has(id)) return;
    this._assignmentStopping = new Set(this._assignmentStopping).add(id);
    try {
      await stopAssignment(id);
      this._pushToast("已请求停止派活", "info", 2500);
      const latest = await getAssignment(id).catch(() => null);
      if (latest) this._patchAssignmentStep(id, latest as unknown as Record<string, unknown>);
    } catch (err) {
      this._pushToast(`停止失败：${(err as Error)?.message || err}`, "error", 4000);
    } finally {
      const next = new Set(this._assignmentStopping);
      next.delete(id);
      this._assignmentStopping = next;
    }
  };

  /** 本标签页当前挂着的会话 id（sessionStorage：按标签页隔离，刷新保留、
   *  新标签页为空）——自动恢复据此判断「是不是本页刷新」，防新开页被
   *  别的标签页的在途生成劫持（localStorage 的 session 记忆是全页共享的）。 */
  private static readonly TAB_SESSION_KEY = "cortex.chat.tabSession";
  private static readonly STAR_PIN_KEY = "cortex.history.starPin";

  private _tabSessionId(): string | null {
    try {
      return sessionStorage.getItem(ChatView.TAB_SESSION_KEY);
    } catch {
      return null; // 隐私模式等禁用 storage：退化为不自动恢复
    }
  }

  private _markTabSession(id: string | null): void {
    try {
      if (id) sessionStorage.setItem(ChatView.TAB_SESSION_KEY, id);
      else sessionStorage.removeItem(ChatView.TAB_SESSION_KEY);
    } catch {
      /* storage 不可用：忽略 */
    }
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
  ) {
    this._resetPreview();
    const message = e.detail.value;
    const images = e.detail.images;

    // 对话图片视觉路由（ADR-0034）：当前 LLM 预设不支持视觉时拦截发送，
    // 消息/草稿/附件全保留（切完模型回来重发）；能力位来自 /api/status。
    if (images && images.length > 0 && !store.getState().status?.llm_vision) {
      this.draft = message;
      this._pendingImages = images;
      this._visionGateOpen = true;
      return;
    }

    // 斜杠技能调用（首字符 /）：合法性硬校验（存在 ∧ 启用 ∧ 未删除 ∧ 用户可
    // 调用）。非法阻断发送并保留草稿（后端对漏网的非法斜杠按普通文本处理，
    // 不注入 hint）；合法则记录最近技能后按普通消息原样发送——hint 由后端
    // 在发送给 LLM 时注入（展示保真/落库原文）。
    if (message.startsWith("/") && this._skills.candidates === null) {
      await this._skills.loadCandidates();
    }
    const check = this._skills.checkSubmit(message);
    if (check.type === "unknown") {
      this.draft = message; // 恢复草稿便于修正
      this._pushToast(
        `未知技能「/${check.name}」：删掉开头的 / 可发送普通文本，或从下拉列表选择技能`,
        "error",
        4000,
      );
      return;
    }
    this.draft = "";

    // 兜底切换后的下一回合提醒（ADR-0061 补充）：上一回合主模型额度耗尽
    // 自动切到了兜底，而激活预设至今未变 → 弹提醒框。用户可「继续发送」
    // （会先再撞一次主模型耗尽再切换）/「前往设置」换模型 / 取消。
    if (this._lastSwitch && !skipReminder) {
      const unchanged = await this._baseModelUnchanged();
      if (unchanged) {
        // 草稿与附件回填（与视觉拦截同律：消息绝不丢）
        this.draft = message;
        this._pendingImages = images ?? [];
        this._reminderProceed = { message, images };
        this._fallbackReminderOpen = true;
        return;
      }
      // 主模型已换：提醒作废，记录清除
      this._lastSwitch = null;
    }

    // initial 态时消息发送前先建会话（与技能对话共用路径）。
    // createSession 失败（网络抖动等）时恢复草稿与附件——绝不丢用户输入。
    if (this.viewState.state === "initial") {
      try {
        await this._ensureSession(message, message, undefined, images);
      } catch {
        this.draft = message;
        this._pendingImages = images ?? [];
        this._pushToast("会话创建失败，草稿已保留，请重试", "error", 4000);
        return;
      }
      await this._sendMessage(message, true, images);
      return;
    }
    await this._sendMessage(message, false, images);
  }

  /** 兜底提醒放行：关框、按原消息重入 _submit（跳过提醒），记录清空。 */
  private async _onReminderProceed(): Promise<void> {
    const p = this._reminderProceed;
    this._fallbackReminderOpen = false;
    this._reminderProceed = null;
    this._lastSwitch = null;
    if (!p) return;
    const images = p.images && p.images.length > 0 ? p.images : undefined;
    await this._submit({ detail: { value: p.message, images } } as CustomEvent<{ value: string; images?: { data: string; media_type: string }[] }>, true);
  }

  /** 激活预设是否仍等于上一回合被切掉的主模型（预设名口径）。
   *  现拉 /api/status（不用缓存——用户可能刚在另一 tab 切了预设）。
   *  任一环节拿不到数据 → 视为「已变」不提醒（宁可少弹，不可误拦）。 */
  private async _baseModelUnchanged(): Promise<boolean> {
    const base = this._lastSwitch?.base ?? "";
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

  /** 消费跨视图技能对话请求（files 工具箱）：initial 态新建技能会话后自动发送。
   *  keep-alive 下 store 订阅持续触发；非 initial 态（已有对话）时忽略——
   *  技能对话总是新建会话，由写入方保证切视图前重置。 */
  private async _consumePendingSkillChat(): Promise<void> {
    const pending = store.getState().pendingSkillChat;
    if (!pending) return;
    actions.setPendingSkillChat(null); // 先消费，防重入
    if (this.viewState.state !== "initial") return;
    await this._ensureSession(pending.title, pending.message, pending.isSkill ? "skill" : undefined);
    await this._sendMessage(pending.message, true);
  }

  /** initial 态下创建新会话并转入 focus 态（用户气泡先行）。
   *  mode="skill" 声明技能会话（后端据此切换提取式引文策展）。 */
  private async _ensureSession(
    title: string, message: string, mode?: "skill",
    images?: { data: string; media_type: string }[],
  ): Promise<void> {
    const created = await createSession({ type: "chat", title: title.slice(0, 1000), preview: message.slice(0, 100), mode });
    this._markTabSession(created.id); // 新会话也算本页当前会话
    this._sessionUsage = null; // 新会话：清空上一会话的上下文占用
    this._rewindDividers = []; // 新会话：无回退边界
    this._reviews = [];
    this._result = null;
    this._origin = null;
    this._stopAssignmentPoll();
    this._ops.cancelRewind();
    this._ops.cancelDeleteTurn();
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

  /** 追加用户消息并发起流式请求（会话已就位）。
   *  firstOfSession=true 时用户气泡已由 _ensureSession 加入，不重复追加。 */
  private async _sendMessage(
    message: string, firstOfSession = false,
    images?: { data: string; media_type: string }[],
  ): Promise<void> {
    // 发送即回底（贴底粘滞的强制出口）：用户主动发消息 = 意图明确指向
    // 底部的新内容，即使此前上滚回看冻结了视口也立即恢复跟随。
    // 同时清空「展开/收起全部思考过程」指令：新回合回到自动展开/收起，
    // 不因上次选了「收起全部」而看不到本轮执行进度（2026-10-21 决议）。
    this._streamEl?.scrollToBottom();
    this._streamEl?.resetTraceExpand();
    actions.setChatState({ lastError: null, lastErrorDetail: null }); // 新回合开始：撤下上一轮错误卡
    if (!firstOfSession) {
      actions.setChatState({
        messages: [...this.viewState.messages, { role: "user", content: message, images, created_at: new Date().toISOString() }],
        streaming: true,
      });
    } else {
      actions.setChatState({ streaming: true });
    }

    const sessionId = store.getState().chat.currentSession!.id;

    // message_user / message_ai 均由后端统一落库（ADR-0028）——前端不再
    // 写 DB（收尾展示条目 message_ai 与本轮 message_user 都在 chat.py），
    // 断开续跑/正常完成/停止丢弃的落库口径由后端单一掌控。

    // assistant 占位 + 起始 messages（不可变）；created_at 本地打戳：
    // done 落库后重进会话即为后端权威时刻（与 user 消息同律，刷新归正）
    const placeholder: ChatMessage = { role: "assistant", content: "", created_at: new Date().toISOString() };
    let messages = [...store.getState().chat.messages, placeholder];
    actions.setChatState({ messages });

    // 建立中断控制器：_stop() 会 abort 它 + 通知后端停（abort 抛 AbortError 走静默路径）
    this._abortController = new AbortController();
    this._suppressLifecycleRecovery = false;
    this._stopRecoveryRetry();
    // 新回合由本地流接管展示：残留的恢复轮询一并退场（不变量：轮询在场
    // ⇒ 恢复态 ⇒ 输入锁定；否则本轮 finally 会因轮询在场而不解锁）。
    this._stopGeneratingPoll();
    this._recoveryRetryDelayMs = 5000;

    // 会话归属守卫（2026-10-22 串台修复）：本流的增量只允许写回发起它的
    // 会话。用户中途切到别的对话（「返回」/历史列表/新会话）后，若继续把
    // 事件灌进 store.chat.messages，别的对话就会实时冒出本轮思考步骤与
    // 工具卡片（现象即「另一个页面同步收到实时消息」）。切换期间事件静默
    // 丢弃（连接不断，后端照常生成）；切回本会话后自动恢复实时展示。
    const stillOwn = (): boolean => streamOwnedBy(store.getState().chat, sessionId);

    try {
      for await (const ev of chatStream(
        { message, session_id: sessionId, images },
        this._abortController.signal,
      )) {
        if (!stillOwn()) continue;
        if (ev.type === "error") {
          // 后端 error 事件（agent 异常收场）：同样脱敏——旧会话里落库的
          // 原文、以及任何绕过 emit_error 脱敏的路径都在这里兜住。
          const sanitized = sanitizeUpstreamError(ev.detail ?? "");
          messages = applyStreamEvent(messages, {
            type: "token",
            text: `\n\n⚠️ ${sanitized.message}`,
          });
          actions.setChatState({
            messages,
            lastError: sanitized.message,
            lastErrorDetail: sanitized.technicalDetail,
          });
        } else if (ev.type === "ask") {
          const questions = validateAskQuestions(ev.questions);
          if (questions) {
            const pending: PendingAsk = { requestId: ev.request_id, questions };
            this._activeAsk = pending;
            actions.setChatState({ pendingAsk: pending });
          }
        } else if (ev.type === "toast") {
          this._pushToast(ev.detail, ev.level, 5000);
        } else if (ev.type === "compact") {
          // 回合末自动压缩（ADR-0056）：start → 不可关闭模态 running 态；
          // done → 框内展示 pre→post 结果（「完成」按钮才可关）。
          // 手动压缩弹窗在场时让位（同一次压缩不叠两个模态）。
          if (this._ops.compactDialog && !this._ops.compactDialog.auto) break;
          this._ops.setAutoCompactDialog({
            phase: ev.phase === "done" ? "done" : "running",
            preTokens: ev.pre_tokens ?? 0,
            postTokens: ev.post_tokens ?? 0,
            errorMessage: "",
            compactedText: "",
            auto: true,
          });
          if (ev.phase === "done") void this._refreshCompaction();
        } else if (ev.type === "usage") {
          // 与恢复态聚合共用 applyUsageEvent（口径单一真相源）；
          // seq = MAX_SAFE_INTEGER 表「新实测必然晚于已知 compacted 条目
          // ——占用切回实测口径」
          this._sessionUsage = applyUsageEvent(this._sessionUsage, {
            input: ev.input_tokens,
            read: ev.cache_read_input_tokens,
            creation: ev.cache_creation_input_tokens,
            contextWindow: ev.context_window,
            seq: Number.MAX_SAFE_INTEGER,
          });
        } else if (ev.type === "done" && ev.reason === "waiting_user") {
          // 对话式提问（ADR-0033）：回合因提问而终止，输入框已解锁——
          // 提示用户直接发消息作答（答案即下一条用户消息）
          this._pushToast("等待你的回复：直接发送消息回答上面的问题即可", "info", 5000);
          this._ops.finalizeAutoCompactDialog();
        } else if (ev.type === "interject_ack") {
          // 插话送达（ADR-0048）：占位 trace 末追加 running 插话卡
          // （interject_report 到达回填 output；回合落库条目随 raw 回放一致）
          const last = messages[messages.length - 1];
          if (last?.role === "assistant") {
            const step: ToolStep = {
              tool_use_id: ev.tool_use_id, name: "user_interject",
              input: { question: ev.question }, status: "running",
            };
            messages = [...messages.slice(0, -1),
              { ...last, tool_steps: [...(last.tool_steps ?? []), step] }];
            actions.setChatState({ messages });
          }
          this._interjectPending = false;
        } else if (ev.type === "interject_report") {
          // 插话汇报全文（ADR-0048）：一次性回填插话卡 output
          const last = messages[messages.length - 1];
          if (last?.role === "assistant") {
            const tool_steps = (last.tool_steps ?? []).map((s) =>
              s.tool_use_id === ev.tool_use_id
                ? { ...s, output: ev.text, status: "done" as const }
                : s
            );
            messages = [...messages.slice(0, -1), { ...last, tool_steps }];
            actions.setChatState({ messages });
          }
        } else if (ev.type === "fallback") {
          // 兜底模型切换（ADR-0061）：searching 建切换卡（running）→
          // switched/failed 回填；switched 另 toast 一次（会消失，时间线留痕）。
          const last = messages[messages.length - 1];
          const SW = "model_switch";
          if (ev.phase === "searching") {
            if (last?.role === "assistant") {
              const step: ToolStep = {
                tool_use_id: `model_switch_live_${Date.now()}`, name: SW,
                input: { from: ev.from_model, to: null, reason: ev.reason },
                status: "running",
              };
              messages = [...messages.slice(0, -1),
                { ...last, tool_steps: [...(last.tool_steps ?? []), step] }];
              actions.setChatState({ messages });
            }
          } else if (last?.role === "assistant") {
            const steps = last.tool_steps ?? [];
            // 回填最后一张 running 的切换卡（没有则新建——回放/竞态兜底）
            let idx = -1;
            for (let i = steps.length - 1; i >= 0; i--) {
              if (steps[i].name === SW && steps[i].status === "running") { idx = i; break; }
            }
            const filled: ToolStep = {
              tool_use_id: idx >= 0 ? steps[idx].tool_use_id : `model_switch_${Date.now()}`,
              name: SW,
              input: {
                from: ev.from_model, to: ev.to_model, reason: ev.reason,
                report: ev.report,
              },
              output: ev.detail,
              status: ev.phase === "failed" ? "error" : "done",
            };
            const tool_steps = idx >= 0
              ? steps.map((s, i) => (i === idx ? filled : s))
              : [...steps, filled];
            messages = [...messages.slice(0, -1), { ...last, tool_steps }];
            actions.setChatState({ messages });
            if (ev.phase === "switched") {
              this._pushToast(`主模型不可用，已切换到兜底模型：${ev.to_model ?? ""}`, "info", 6000);
              // 记下被切掉的主模型与兜底（预设名口径），供下一条消息发送前
              // 检查激活预设是否已变（ADR-0061 补充）
              this._lastSwitch = {
                base: presetNameOf(ev.from_model), fallback: presetNameOf(ev.to_model),
              };
            } else {
              this._pushToast(ev.detail || "兜底模型全部不可用", "error", 8000);
              // 全部失败：下一条消息前也提醒（主模型仍是被切掉那个）
              this._lastSwitch = { base: presetNameOf(ev.from_model), fallback: "" };
            }
          }
        } else if (ev.type === "user_seq") {
          // 回退锚点即时绑定（ADR-0027 补口）：seq 绑到本地流式 user
          // 消息——回合完成即出「回退到这里」等锚点按钮，不等刷新。
          // 锚点是本轮 user 消息：从末尾找最后一条无 seq 的 user 气泡。
          for (let i = messages.length - 1; i >= 0; i--) {
            const m = messages[i];
            if (m.role === "user" && m.seq === undefined) {
              messages = [...messages.slice(0, i), { ...m, seq: ev.seq }, ...messages.slice(i + 1)];
              actions.setChatState({ messages });
              break;
            }
          }
        } else if (ev.type === "cache_miss") {
          // 前缀缓存失效标记（仅当轮 SSE，不落库）：挂到本轮 AI 气泡上，
          // 刷新/切会话后消失——判定只对当轮首次调用有意义。
          const last = messages[messages.length - 1];
          if (last?.role === "assistant") {
            messages = [...messages.slice(0, -1), { ...last, cacheMiss: {
              hit_ratio: ev.hit_ratio,
              cache_read: ev.cache_read,
              total_input: ev.total_input,
              baseline_input: ev.baseline_input,
              reason: ev.reason,
            } }];
            actions.setChatState({ messages });
          }
        } else if (ev.type !== "done") {
          messages = applyStreamEvent(messages, ev);
          actions.setChatState({ messages });
        }
      }

      // 正常完成路径同样收尾 running 步骤（2026-11-18 停止竞态修复）：
      // _stop() 先 await stopChat（后端 cancel+收尾后 SSE 正常闭合），前端
      // for-await 在 abort 之前就走本路径退出——若不在此收尾，停止时仍在
      // 执行的工具步（如 MCP 搜索）永远停留 running，spinner 不灭。
      // 流已结束，running 步骤不可能再收到结果，一律标记中断。
      if (stillOwn()) {
        const finalized = finalizeInterruptedMessages(messages);
        if (finalized !== messages) {
          messages = finalized;
          actions.setChatState({ messages });
        }
        this._ops.finalizeAutoCompactDialog();
      }
      // 展示层 message_ai 已由后端统一落库（ADR-0028）；前端只在本地
      // 维持流式视图（重进会话时经 detail 重建）。切走了就别动当前会话的
      // 收尾状态（弹窗/输入锁属于正在展示的那个会话）；历史列表是全局的，
      // 照常刷新（标题/条数随本轮落库更新）。
      void this._history.load();
    } catch (err) {
      if (this._isAbortError(err)) {
        // 用户主动停止：保留已生成的半截回答（2026-09-22 语义变更：后端
        // 同步落库 message_ai，重进会话可见；原「UI==DB 都丢弃」废弃）。
        // 残留 running 步骤标记为中断，不弹错误 toast
        if (stillOwn()) {
          messages = finalizeInterruptedMessages(messages);
          actions.setChatState({ messages });
          void this._history.load();
        }
      } else {
        const idleTimeout = err instanceof StreamIdleTimeoutError;
        // 静默超时 / 连接中断：保留已收到内容，把残留 running 步骤标记为中断。
        // 断开续跑自愈（ADR-0028）：后端可能仍在生成——重拉 detail 接管：
        // generating → 恢复态占位 + 轮询；已完成 → 直接展示补写结果。
        const cur = store.getState().chat.currentSession;
        const own = stillOwn();
        if (own) {
          messages = finalizeInterruptedMessages(messages);
          actions.setChatState({ messages });
        }
        if (idleTimeout) {
          // 半开连接不是回答失败：恢复态取代错误卡；联网失败由恢复重试接管。
          actions.setChatState({ lastError: null, lastErrorDetail: null });
        } else {
          actions.setError(`对话失败: ${(err as Error).message}`);
          // 失败成为转录的一部分（P1 修复）：末尾错误卡 + 重试入口；
          // 重载 detail 成功（恢复态接管）或新回合开始时清除。
          // 上游原始报文脱敏（2026-11-18）：主文案换友好句，原始码进
          // 「技术详情」——用户看不懂 unknown error, 715 (1000)。
          // 文案不带「对话失败：」前缀——错误卡已有标题，不重复。
          const sanitized = sanitizeUpstreamError((err as Error).message ?? "");
          actions.setChatState({
            lastError: sanitized.message,
            lastErrorDetail: sanitized.technicalDetail,
          });
        }
        if (cur && cur.id === sessionId) {
          if (idleTimeout) await this._recoverSession(cur, true);
          else void this._loadSession(cur);
        }
      }
    } finally {
      this._suppressLifecycleRecovery = true;
      this._abortController = null;
      // 流结束即撤下交互卡片：问答已由消息内 tool trace 持久化展示，
      // 外挂卡片（_activeAsk）只服务悬置期交互，留着会重复/残留
      this._activeAsk = null;
      this._interjectPending = false; // 插话态复位（ADR-0048；丢弃 toast 已另行送达）
      // streaming 是当前展示会话的状态：切走了就不要解锁别人的输入框
      // （另开一轮的输入锁归它自己的流管）。
      // 恢复态在场（5s 轮询已接管 / 恢复重试在退避）时不得解锁：后端仍在
      // 生成，停止钮必须留着。静默超时路径 await 了 _recoverSession，本段
      // 晚于它执行——无条件解锁会把恢复态刚置起的 streaming 压回 false
      // （真机现象：占位写着「后台继续生成」，按钮却是绿色「发送」）。
      // 解锁只由轮询判定「已结束」、恢复失败收场或 _stop() 负责。
      if (stillOwn() && this._recoveryRetryTimer === undefined && this._genPollTimer === undefined) {
        actions.setChatState({ streaming: false, pendingAsk: null });
      }
    }
  }

  /** 用户点击停止：先落停止信号（await），再 abort 前端读取（ADR-0028）。
   *  顺序是断开续跑下的正确性关键——abort 触发的连接断开在后端被判断为
   *  「主动停止已请求」（interrupt 已 set）才会立刻停；颠倒顺序会让停止
   *  信号晚到/丢失，本轮被当作断开放生继续烧 token。
   *  恢复态（无本地 SSE 流，断开续跑的占位态）停止后重拉 detail 收尾展示。 */
  private async _stop(): Promise<void> {
    const sessionId = store.getState().chat.currentSession?.id;
    const ctrl = this._abortController;
    try {
      if (sessionId) await stopChat(sessionId);
    } finally {
      ctrl?.abort();
      // 恢复态：没有本地流（abort 不会触发重拉），手动刷新收尾
      if (sessionId && ctrl === null) {
        const cur = store.getState().chat.currentSession;
        if (cur && cur.id === sessionId) await this._loadSession(cur);
      }
    }
  }

  /** ask 卡片完成（已答/失效/超时）：解除输入禁用；摘要卡片保留至流结束
   *  （门禁超时摘要明确交代「已按拒绝处理」）。
   *  注意 pendingAsk 清空而 streaming 仍为 true——流在等待答案唤醒后继续。 */
  private _onAskDone(e: CustomEvent<{ requestId: string; toast?: string | null }>) {
    if (store.getState().chat.pendingAsk?.requestId === e.detail.requestId) {
      actions.setChatState({ pendingAsk: null });
    }
    // 已答结果 toast 轻提示（3s 自动消失）——超时/失效路径 toast 为空（摘要卡保留）
    if (e.detail.toast) this._pushToast(e.detail.toast, "info", 3000);
  }

  /** 判定是否为用户主动 abort（AbortController.abort 抛 AbortError）。 */
  private _isAbortError(err: unknown): boolean {
    return !!err && (err as Error).name === "AbortError";
  }

  /** 「新会话」返回按钮：优先走 history.back()（弹掉 focus 项，由 popstate
   *  统一调 _backToInitial 收尾，保证历史栈与 store 一致）；栈顶不是 focus
   *  项时（异常路径）直接收尾。 */
  private _requestBackToInitial() {
    focusHistory.leave(() => this._backToInitial());
  }

  private _backToInitial() {
    this._stopRecoveryRetry();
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
      this._lastSwitch = lastModelSwitch(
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

  private _loadPreviewPaneWidth(): void {
    const saved = localStorage.getItem(ChatView.PREVIEW_PANE_WIDTH_KEY);
    if (!saved) return;
    const w = Number(saved);
    if (!Number.isNaN(w)) {
      this._previewPaneWidth = Math.max(
        ChatView.PREVIEW_PANE_WIDTH_MIN,
        Math.min(ChatView.PREVIEW_PANE_WIDTH_MAX, w),
      );
    }
  }

  private _onSplitterMouseDown = (e: MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const startWidth = this._previewPaneWidth;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    const onMove = (ev: MouseEvent) => {
      const w = Math.max(
        ChatView.PREVIEW_PANE_WIDTH_MIN,
        Math.min(ChatView.PREVIEW_PANE_WIDTH_MAX, startWidth - (ev.clientX - startX)),
      );
      if (w !== this._previewPaneWidth) this._previewPaneWidth = w;
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      localStorage.setItem(ChatView.PREVIEW_PANE_WIDTH_KEY, String(this._previewPaneWidth));
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  };

  private get _previewKeyword(): string {
    const msgs = store.getState().chat.messages;
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role === "user") return msgs[i].content;
    }
    return "";
  }

  /** 把 AI 给的参考资料格式规范化为 fetchPreview 可解析的 path。
   *  处理：markdown 链接 [text](url) → url；剥 file:// 前缀；URL decode。
   *  兼容 AI 偶发用 markdown 链接或 file URL 的情况（治本，让 click 永远能打开）。 */
  private _normalizeReferencePath(raw: string): string {
    let p = (raw ?? "").trim();
    if (!p) return "";
    // 1) 剥 markdown 链接 [text](url) → url
    const md = p.match(/^\[.*?\]\((.*?)\)$/);
    if (md) p = md[1].trim();
    // 2) 剥 file:// 前缀（file:// 或 file:/// 都处理）
    p = p.replace(/^file:\/\/\/?/i, "");
    // 3) URL decode（处理 %20 等）
    try { p = decodeURIComponent(p); } catch { /* leave as-is */ }
    return p;
  }

  private async _onReferenceClick(e: CustomEvent<{ path: string }>): Promise<void> {
    await this._safeAction(async () => {
      const path = this._normalizeReferencePath(e.detail.path);
      if (!path) {
        this._pushToast("参考路径为空", "error", 5000);
        return;
      }
      await this._openPreviewPath(path);
    });
  }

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


  /** user 气泡「删除这一轮」：弹确认框（删除不可撤销，不直接执行）。

  /** 删轮确认框宿主（<c-dialog> 公共件外壳，AP-3）。 */


  /** 回退确认框宿主（<c-dialog> 公共件外壳，AP-3）。 */


  /** 压缩上下文模态框宿主（<c-dialog> 公共件外壳，AP-3）。running 态
   *  拦截 cancel（ESC/无法点 backdrop——dialog 默认无 backdrop 点击关闭），
   *  保证压缩期间模态锁定页面。 */


  /** 孪生复制确认框宿主（2026-10-10；<dialog> 由 updated() showModal）——
   *  历史列表在 initial 分支，但渲染挂 focus 分支末尾同理可行；这里挂在
   *  initial 分支（fork 按钮只出现在历史列表）。 */


  /** 导入确认框宿主（<c-dialog> 公共件外壳，AP-3）——2026-10-29 取代
   *  window.confirm（可被浏览器静默抑制），并承载「同 id 已存在 → 作为
   *  副本导入」分支。 */


  /** PST 邮件列表行点击 → 打开派生邮件预览（与点击引用同路径）。 */
  private _onOpenPstEmail = async (e: CustomEvent<{ path: string }>): Promise<void> => {
    await this._safeAction(async () => {
      await this._openPreviewPath(e.detail.path);
    });
  };

  /** 按路径加载预览并打开预览栏（引用点击与 PST 邮件行点击共用）。 */
  /** 打开引用预览：状态机在 controller；chat 差异 = 成功/未索引才开栏
   *  （其他失败仅 toast，previewOpen 保持 false——精简宿主策略）。 */
  private async _openPreviewPath(path: string): Promise<void> {
    const state = await this._preview.open(path);
    if (state.status === "ok" || state.status === "not-indexed") {
      this.previewOpen = true;
      // 预览是 focus 之上的第二层历史项：返回手势先关预览再退会话
      focusHistory.enterPreview(store.getState().chat.currentSession?.id ?? null);
    } else if (state.status === "error") {
      this._pushToast(`预览失败：${state.message}`, "error", 5000);
    }
  }

  private _onPreviewDirty = (e: CustomEvent<{ dirty: boolean }>): void => {
    this._preview.onDirtyChange(e.detail.dirty);
  };

  /** 关预览的收尾（不动 history）：栈顶预览项被 popstate 弹掉时直接调这里。 */
  private _closePreviewDirect = async (): Promise<void> => {
    await this._safeAction(() => {
      this.previewOpen = false;
      this._preview.clear();
    });
  };

  /** 用户主动关预览（X / 预览区返回）：栈顶是预览层则 history.back() 交给
   *  popstate 统一收尾（保证历史栈与 UI 一致）；否则直接收尾。 */
  private _closePreview = async (): Promise<void> => {
    focusHistory.leavePreview(() => void this._closePreviewDirect());
  };

  /** 预览区返回：PST 派生邮件 → 回到该 PST 的邮件列表；其余关闭预览。 */
  private _onPreviewBack = async (): Promise<void> => {
    if (isPstEmailPath(this.previewPath)) {
      await this._safeAction(async () => {
        await this._openPreviewPath(this.previewPath.split("#")[0]);
      });
      return;
    }
    await this._closePreview();
  };

/** dirty 门与保存回填已收敛 preview-controller（P1-2）。 */
  private async _safeAction(action: () => void | Promise<void>): Promise<void> {
    await this._preview.safeAction(action);
  }

  private _onPreviewSaved = (e: CustomEvent<{ content: string }>): void => {
    void this._preview.onSaved(e.detail.content);
    this._pushToast("已保存", "success", 2500);
  }

  private _onPreviewSaveFailed = (e: CustomEvent<{ message: string }>): void => {
    this._pushToast(`保存失败：${e.detail.message}`, "error", 5000);
  };

  /** 预览 pane 拷贝路径结果（clipboard 不可用时可见失败）。 */
  private _onPathCopied = (e: CustomEvent<{ ok: boolean }>): void => {
    if (e.detail.ok) this._pushToast("已复制路径", "success", 2500);
    else this._pushToast("复制失败（剪贴板不可用）", "error", 5000);
  };

  /** 预览 pane 阅读书签收藏反馈（added / duplicate / full）。 */
  private _onBookmarkAdded = (): void => this._pushToast("已收藏书签", "success", 2500);

  /** 预览 md 复制失败（AP-5 遗留接线：md-viewer 的 copy-failed 冒泡穿
   *  shadow 到宿主，此前预览页无监听——失败无反馈）。 */
  private _onPreviewCopyFailed = (): void =>
    this._pushToast("复制失败，请手动选择文本", "error", 5000);
  private _onBookmarkDuplicate = (): void => this._pushToast("此处已有书签", "info", 2500);
  private _onBookmarkFull = (): void => this._pushToast("书签已满（200 条），请先清理", "error", 5000);

  private _pushToast(message: string, level: "success" | "error" | "info", duration: number): void {
    pushLocalToast(this, message, level, duration);
  }

  /** 派活会话顶部员工条（数字员工，ADR-0070）：员工图标 + 结局状态；进行中提示禁发。
   *  左侧来源面包屑（ADR-0068）：「来自：主会话标题 › request_id」，点击跳回主会话；
   *  来源已删除 → 灰字不可点。非主会话来源（HTTP/MCP 直派）不显示面包屑。 */
  private _renderEmployeeBar(session: Session): unknown {
    const a = session.assignment;
    const outcome = a?.outcome ?? null;
    const label =
      !outcome ? "派活进行中 · 完成前不能发消息，可点停止"
        : outcome === "passed" && a?.unconditional ? `免检通过 · 评审 ${a?.score ?? "—"} 分（未设门槛，请自行判断是否接收）`
          : outcome === "passed" ? `已达标 · ${a?.score ?? ""} 分`
          : outcome === "exhausted" ? `轮数耗尽 · 最终 ${a?.score ?? "—"} 分，未达标`
            : outcome === "review_failed" ? "评审失败，已终止"
              : outcome === "stopped" ? "已停止"
                : "已中断（进程重启时仍在进行）";
    const origin = this._origin;
    return html`<div class="employee-bar" role="status">
      ${origin
        ? html`<button class="origin-link" type="button"
                ?disabled=${origin.title === null}
                title=${origin.title === null ? "来源主会话已删除" : `返回主会话：${origin.title}`}
                @click=${() => void this._openOriginSession()}>
            <doclens-icon name="corner-up-left"></doclens-icon>
            <span class="origin-title">${origin.title ?? "来源已删除"}</span>
            ${origin.requestId ? html`<span class="origin-rid">› ${origin.requestId}</span>` : null}
          </button><span class="origin-sep">·</span>`
        : null}
      <doclens-icon name="user-round"></doclens-icon>
      <span>${label}</span>
    </div>`;
  }

  /** 面包屑跳回主会话（来源已删除时按钮禁用，不会走到这里）。 */
  private async _openOriginSession(): Promise<void> {
    const origin = this._origin;
    if (!origin || origin.title === null) return;
    try {
      const body = await fetchSessionDetail(origin.sessionId, { metaOnly: true });
      await this._loadSession({
        id: body.id, type: "chat", title: body.title, preview: body.preview,
        updated_at: body.updated_at, message_count: body.message_count,
        mode: body.mode as Session["mode"], starred: body.starred,
      });
    } catch {
      this._pushToast("来源主会话不存在或已删除", "error", 4000);
    }
  }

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
    const previewPane = (mobile: boolean) => isPstFilePath(this.previewPath)
      ? html`<pst-email-list
          .pstPath=${this.previewPath}
          @open-email=${this._onOpenPstEmail}>
        </pst-email-list>`
      : html`<preview-pane
      ?mobile=${mobile}
      path=${this.previewPath}
      language=${this.previewLanguage}
      content=${this.previewContent}
      .keyword=${this._previewKeyword}
      ?writable=${this.previewWritable}
      .sizeBytes=${this.previewSizeBytes}
      .pages=${this.previewPages}
      .pageStarts=${this.previewPageStarts}
      .attachments=${this.previewAttachments}
      .tokens=${this.previewTokens}
      ?showBack=${isPstEmailPath(this.previewPath)}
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
          ${this.previewError === "NOT_INDEXED" || isPstFilePath(this.previewPath)
            /* 未索引 / PST 邮件列表没有 preview-pane 托管头部，
               保留 focus-header 提供返回导航 */
            ? html`
                <focus-header
                  back-label="返回"
                  title=${this.previewPath}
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

  /** 技能选择对话框宿主（两分支共用；<dialog> 由 updated() showModal）。 */

}

declare global {
  interface HTMLElementTagNameMap {
    "chat-view": ChatView;
  }
}
