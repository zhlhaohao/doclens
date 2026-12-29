/** focus-header 顶栏动作装配（移动端导航菜单 + 会话操作菜单，自 chat-view.ts 外迁）。 */
import type { FocusHeaderAction } from "../components/focus-header";
import type { ChatStream } from "../components/chat-stream";

export function isMobileChatViewport(): boolean {
  return typeof window.matchMedia === "function"
    && window.matchMedia("(max-width: 1023px)").matches;
}

export interface ChatHeaderActionsInput {
  isMobile: boolean;
  hasSession: boolean;
  stream: ChatStream | null;
  onRefresh: () => void;
  onOpenRename: () => void;
  onOpenCompact: () => void;
  onExport: () => void;
  onOpenInfo: () => void;
}

export function buildChatHeaderActions(input: ChatHeaderActionsInput): FocusHeaderAction[] {
  const { stream } = input;
  const mobileItems: FocusHeaderAction[] = !input.isMobile ? [] : [
    {
      label: "回到顶部",
      icon: "arrow-up-to-line",
      row: true,
      onClick: () => stream?.jumpToTop(),
    },
    {
      label: !(stream && stream.traceCount > 0)
        ? "本会话没有思考过程"
        : stream.allTracesExpanded
          ? "收起全部思考过程"
          : "展开全部思考过程",
      icon: "chevrons-down-up",
      row: true,
      disabled: !stream || stream.traceCount === 0,
      onClick: () => stream?.toggleAllTraces(),
    },
    {
      label: "回到底部",
      icon: "arrow-down-to-line",
      row: true,
      onClick: () => stream?.jumpToBottom(),
    },
  ];
  if (!input.hasSession) return [];
  return [
    ...mobileItems,
    { label: "刷新会话", icon: "refresh-cw", onClick: () => input.onRefresh() },
    { label: "重命名", icon: "pencil", onClick: () => input.onOpenRename() },
    { label: "压缩上下文", icon: "archive", onClick: () => input.onOpenCompact() },
    { label: "导出会话", icon: "download", onClick: () => input.onExport() },
    { label: "会话信息", icon: "info", onClick: () => input.onOpenInfo() },
  ];
}
