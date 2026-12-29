/** 预览壳：宽度持久化/分割条拖拽、引用打开与预览事件转发（自 chat-view.ts 外迁）。
 *
 * 预览加载状态机在 PreviewController（this._preview），本类管 chat 视图侧
 * 的「预览栏是否打开、宽度多少、引用/PST 点击如何进入、返回手势如何关」。
 */
import type { ReactiveController, ReactiveControllerHost } from "lit";
import { store } from "../state/store";
import { focusHistory } from "../router/router";
import { isPstEmailPath } from "../api/pst";
import type { PreviewController } from "./preview-controller";

export const PREVIEW_PANE_WIDTH_KEY = "cortex.chatPreviewWidth";
export const PREVIEW_PANE_WIDTH_DEFAULT = 420;
export const PREVIEW_PANE_WIDTH_MIN = 300;
export const PREVIEW_PANE_WIDTH_MAX = 900;

export function normalizeReferencePath(raw: string): string {
  let p = (raw ?? "").trim();
  if (!p) return "";
  const md = p.match(/^\[.*?\]\((.*?)\)$/);
  if (md) p = md[1].trim();
  p = p.replace(/^file:\/\/\/?/i, "");
  try { p = decodeURIComponent(p); } catch { /* leave */ }
  return p;
}

export interface ChatPreviewPaneOptions {
  preview: PreviewController;
  pushToast: (msg: string, level: "success" | "error" | "info", duration: number) => void;
}

export class ChatPreviewPaneController implements ReactiveController {
  paneOpen = false;
  paneWidth = PREVIEW_PANE_WIDTH_DEFAULT;

  constructor(
    private host: ReactiveControllerHost,
    private opts: ChatPreviewPaneOptions,
  ) {
    host.addController(this);
  }

  hostConnected(): void {
    this.loadWidth();
  }
  hostDisconnected() {}

  private get _pv(): PreviewController {
    return this.opts.preview;
  }

  loadWidth(): void {
    const saved = localStorage.getItem(PREVIEW_PANE_WIDTH_KEY);
    if (!saved) return;
    const w = Number(saved);
    if (!Number.isNaN(w)) {
      this.paneWidth = Math.max(PREVIEW_PANE_WIDTH_MIN, Math.min(PREVIEW_PANE_WIDTH_MAX, w));
    }
  }

  onSplitterMouseDown = (e: MouseEvent): void => {
    e.preventDefault();
    const startX = e.clientX;
    const startWidth = this.paneWidth;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";
    const onMove = (ev: MouseEvent) => {
      this.paneWidth = Math.max(
        PREVIEW_PANE_WIDTH_MIN,
        Math.min(PREVIEW_PANE_WIDTH_MAX, startWidth - (ev.clientX - startX)),
      );
      this.host.requestUpdate();
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      localStorage.setItem(PREVIEW_PANE_WIDTH_KEY, String(this.paneWidth));
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  };

  get keyword(): string {
    const msgs = store.getState().chat.messages;
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role === "user") return msgs[i].content;
    }
    return "";
  }

  async openPath(path: string): Promise<void> {
    const state = await this._pv.open(path);
    if (state.status === "ok" || state.status === "not-indexed") {
      this.paneOpen = true;
      focusHistory.enterPreview(store.getState().chat.currentSession?.id ?? null);
    } else if (state.status === "error") {
      this.opts.pushToast(`预览失败：${state.message}`, "error", 5000);
    }
    this.host.requestUpdate();
  }

  onReferenceClick = async (e: CustomEvent<{ path: string }>): Promise<void> => {
    await this._pv.safeAction(async () => {
      const path = normalizeReferencePath(e.detail.path);
      if (!path) {
        this.opts.pushToast("参考路径为空", "error", 5000);
        return;
      }
      await this.openPath(path);
    });
  };

  onOpenPstEmail = async (e: CustomEvent<{ path: string }>): Promise<void> => {
    await this._pv.safeAction(() => this.openPath(e.detail.path));
  };

  onPreviewDirty = (e: CustomEvent<{ dirty: boolean }>): void => {
    this._pv.onDirtyChange(e.detail.dirty);
  };

  closeDirect = async (): Promise<void> => {
    await this._pv.safeAction(() => {
      this.paneOpen = false;
      this._pv.clear();
    });
  };

  close = async (): Promise<void> => {
    focusHistory.leavePreview(() => void this.closeDirect());
  };

  onPreviewBack = async (): Promise<void> => {
    if (isPstEmailPath(this._pv.path)) {
      await this._pv.safeAction(() => this.openPath(this._pv.path.split("#")[0]));
      return;
    }
    await this.close();
  };

  onSaved = (e: CustomEvent<{ content: string }>): void => {
    void this._pv.onSaved(e.detail.content);
    this.opts.pushToast("已保存", "success", 2500);
  };

  onSaveFailed = (e: CustomEvent<{ message: string }>): void => {
    this.opts.pushToast(`保存失败：${e.detail.message}`, "error", 5000);
  };

  onPathCopied = (e: CustomEvent<{ ok: boolean }>): void => {
    if (e.detail.ok) this.opts.pushToast("已复制路径", "success", 2500);
    else this.opts.pushToast("复制失败（剪贴板不可用）", "error", 5000);
  };

  onBookmarkAdded = (): void => this.opts.pushToast("已收藏书签", "success", 2500);
  onBookmarkDuplicate = (): void => this.opts.pushToast("此处已有书签", "info", 2500);
  onBookmarkFull = (): void => this.opts.pushToast("书签已满（200 条），请先清理", "error", 5000);
  onCopyFailed = (): void => this.opts.pushToast("复制失败，请手动选择文本", "error", 5000);
}
