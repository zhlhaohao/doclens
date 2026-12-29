/** chat-view 对话框适配器：把控制器状态映射到 chat-dialogs 纯模板函数（自 chat-view.ts 外迁）。 */
import { nothing } from "lit";
import type { Session } from "../state/types";
import type { SessionUsageState, SessionCompactionState } from "../utils/chat-stream-reducer";
import type { ChatSessionOpsController } from "../utils/chat-session-ops-controller";
import type { ChatHistoryController } from "../utils/chat-history-controller";
import type { ChatSkillsController } from "../utils/chat-skills-controller";
import type { ChatSendController } from "../utils/chat-send-controller";
import type { SkillInfo } from "../api/skills";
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

export interface ChatDialogsContext {
  ops: ChatSessionOpsController;
  history: ChatHistoryController;
  skills: ChatSkillsController;
  send: ChatSendController;
  session: Session | null;
  usage: SessionUsageState | null;
  compaction: SessionCompactionState | null;
  historySearchOpen: boolean;
  setHistorySearchOpen: (open: boolean) => void;
  infoDialogOpen: boolean;
  setInfoDialogOpen: (open: boolean) => void;
  draft: string;
  modelName: string;
  pushToast: (msg: string, level: "success" | "error" | "info", duration: number) => void;
  gotoModelSettings: () => void;
}

export function buildChatDialogs(ctx: ChatDialogsContext) {
  const { ops, history, skills, send } = ctx;
  return {
    skill: () => renderSkillDialog({
      open: skills.dialogOpen,
      skills: skills.candidates,
      error: skills.error,
      onPick: (e: CustomEvent<{ skill: SkillInfo }>) => skills.pickFromDialog(e.detail.skill, !!ctx.draft.trim()),
      onCancel: () => skills.cancelDialog(),
    }),
    rename: () => renderRenameDialog({
      open: ops.renameDialogOpen,
      session: ctx.session,
      onSubmit: (e) => ops.submitRename(e),
      onCancel: () => ops.cancelRename(),
    }),
    visionGate: () => renderVisionGateDialog({
      open: send.visionGateOpen,
      modelName: ctx.modelName,
      onGotoSettings: ctx.gotoModelSettings,
      onCancel: () => send.setVisionGateOpen(false),
    }),
    fallbackReminder: () => renderFallbackReminderDialog({
      open: send.fallbackReminderOpen,
      baseModel: send.lastSwitch?.base ?? "",
      fallbackModel: send.lastSwitch?.fallback ?? "",
      onProceed: () => send.onReminderProceed(),
      onGotoSettings: () => {
        send.setFallbackReminderOpen(false);
        ctx.gotoModelSettings();
      },
      onCancel: () => send.setFallbackReminderOpen(false),
    }),
    interject: () => renderInterjectDialog({
      open: send.interjectDialogOpen,
      onSubmit: (e) => send.onInterjectSubmit(e),
      onCancel: () => send.onInterjectCancel(),
    }),
    historySearch: () => renderHistorySearchDialog({
      open: ctx.historySearchOpen,
      prefillQ: history.search?.q ?? "",
      prefillScope: history.searchScope,
      onSubmit: (e) => {
        ctx.setHistorySearchOpen(false);
        void history.startSearch(e.detail.q, e.detail.scope);
      },
      onCancel: () => ctx.setHistorySearchOpen(false),
    }),
    info: () => {
      if (!ctx.infoDialogOpen || !ctx.session) return nothing;
      const usage = ctx.usage;
      const compaction = ctx.compaction;
      const useEstimate =
        compaction !== null &&
        compaction.lastPostTokens > 0 &&
        compaction.lastSeq > (usage?.lastSeq ?? -1);
      return renderInfoDialog({
        open: true,
        info: {
          sessionId: ctx.session.id,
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
        onClose: () => ctx.setInfoDialogOpen(false),
        onCopyFailed: () => ctx.pushToast("复制失败，请手动选择文本", "error", 5000),
      });
    },
    rewind: () => renderRewindDialog({
      state: ops.rewindDialog,
      sessionId: ctx.session?.id ?? null,
      onConfirm: (e) => ops.confirmRewind(e),
      onCancel: () => ops.cancelRewind(),
    }),
    deleteTurn: () => renderDeleteTurnDialog({
      state: ops.deleteTurnDialog,
      onConfirm: (e) => ops.confirmDeleteTurn(e),
      onCancel: () => ops.cancelDeleteTurn(),
    }),
    deleteSession: () => renderDeleteSessionDialog({
      state: ops.deleteSessionDialog,
      onConfirm: () => void ops.confirmDeleteSession(),
      onCancel: () => ops.cancelDeleteSession(),
    }),
    compact: () => renderCompactDialog({
      state: ops.compactDialog,
      onConfirm: () => void ops.confirmCompact(),
      onCancel: () => ops.cancelCompact(),
    }),
    fork: () => renderForkDialog({
      session: ops.forkSession as unknown as Session | null,
      onConfirm: () => void ops.confirmFork(),
      onCancel: () => ops.cancelFork(),
    }),
    import: () => renderImportDialog({
      state: ops.importDialog,
      onConfirm: (e) => void ops.confirmImport(e),
      onCancel: () => ops.cancelImport(),
    }),
  };
}
