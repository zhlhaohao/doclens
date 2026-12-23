import { LitElement, html, css } from "lit";
import "../components/c-dialog";
import { customElement, state } from "lit/decorators.js";
import { store, actions } from "../state/store";
import { filesApi, isArchiveName } from "../api/files";
import type { FileEntry as FileEntryLike } from "../api/files";
import { gitApi } from "../api/git";
import { probeUploadTarget, uploadPreview } from "../api/preview";
import { PreviewController } from "../utils/preview-controller";
import { FilesModesController } from "../utils/files-modes-controller";
import { isPstFilePath, isPstEmailPath } from "../api/pst";
import "../components/pst-email-list";
import "../components/file-tree";
import "../components/file-list";
import "../components/git-changes-list";
import "../components/diff-viewer";
import "../components/preview-pane";
import "../components/mkdir-dialog";
import "../components/new-file-dialog";
import "../components/rename-dialog";
import "../components/reparse-dialog";
import "../components/move-dialog";
import "../components/delete-dialog";
import "../components/archive-extract-dialog";
import "../components/skill-toolbox-dialog";
import "../components/skill-run-dialog";
import "../components/deep-read-list";
import type { GitChangesList } from "../components/git-changes-list";
import type { DeepReadList } from "../components/deep-read-list";
import type { SkillInfo, BookSkillItem } from "../api/skills";
import { fetchSkills, fetchBookSkills } from "../api/skills";
import { recordSkillUse } from "../state/recent-skills";
import "../components/drop-zone";
import "../components/icon";
import "../components/file-search-box";
import "../components/file-search-results";
import { searchFilenames } from "../api/documents";
import { jsbridgeUploadAvailable, pickAndUploadFiles } from "../utils/jsbridge";
import { router, focusHistory, registerLayerExit } from "../router/router";
import {
  isDrivesLayer,
  isOutsideWorkdir,
  parentBrowsePath,
  parentOfBrowseRoot,
} from "../utils/browse-path";
import "../components/download-overlay";
import "../components/spinner";
import "../components/workdir-switch-dialog";
import { downloadServerFile } from "../utils/download";
import { copyText, quotePaths } from "../utils/clipboard";
import { dialogCardStyles } from "../styles/dialog-frame";
import { buttonBaseStyles } from "../styles/button-styles";

type DialogKind = "mkdir" | "new-file" | "rename" | "move" | "delete" | "reparse" | "skill-toolbox" | "skill-run" | "extract" | null;

/** files 视图移动端「预览子页」的历史层名（router.focusHistory.enterLayer）。 */
const FILES_PREVIEW_LAYER = "files-preview";

@customElement("files-view")
export class FilesView extends LitElement {
  static readonly TREE_PANE_WIDTH_KEY = "cortex.files.treePaneWidth";
  static readonly TREE_PANE_WIDTH_DEFAULT = 240;
  static readonly TREE_PANE_WIDTH_MIN = 180;
  static readonly TREE_PANE_WIDTH_MAX = 720;

  static readonly PREVIEW_PANE_WIDTH_KEY = "cortex.files.previewPaneWidth";
  /** preview 缺省宽（拖动落盘前的初始轨道为比例 1:2，见 .desktop-layout；
      该值仅作 splitter 拖动起始宽与窄窗兜底的基准） */
  static readonly PREVIEW_PANE_WIDTH_DEFAULT = 320;
  static readonly PREVIEW_PANE_WIDTH_MIN = 240;
  static readonly PREVIEW_PANE_WIDTH_MAX = 1600;

  /** file-list（中间栏）最小宽度，用于动态限制 splitter 拖动 */
  static readonly MIDDLE_PANE_MIN = 300;
  /** 两个 splitter 的总宽度 */
  static readonly SPLITTERS_TOTAL = 8;

  static styles = [dialogCardStyles, buttonBaseStyles, css`
    :host {
      display: flex; flex-direction: column;
      flex: 1; min-height: 0;
      background: var(--cortex-bg);
      font-family: var(--cortex-font);
    }
    .desktop-layout {
      flex: 1;
      display: grid;
      /* 三栏：tree（固定 px，默认 240）｜file-list｜preview。
         窄窗口收缩修复（2026-10-09）：两侧栏改 minmax(0, …)——
         localStorage 恢复的固定 px 轨道在窗口变窄后超出容器宽会整轨溢出
         （html/body overflow:hidden 直接裁掉、无滚动条）。改后空间充足取
         恢复宽度，不足时按 grid 分配收缩，不再溢出。

         初始比例（2026-10-14）：file-list : preview = 1:2（剩余空间 tree 之后
         按 1:2 分）——首次进入（无 localStorage 恢复值）时 file-list 不再过宽、
         preview 不再过窄。--file-pane-flex / --preview-pane-flex 仅在无恢复值
         时为 1fr/2fr；拖动落盘后（有 px 恢复值）二者退化为 minmax(0, auto) 让
         固定 px 轨道接管（见 render 的 style 绑定）。中间栏 base 下限 300px
         与 MIDDLE_PANE_MIN 对齐；桌面布局仅 ≥1024px 显示，下限必有空间。 */
      grid-template-columns:
        minmax(0, var(--tree-pane-width, 240px))
        4px
        minmax(300px, var(--file-pane-flex, 1fr))
        4px
        minmax(0, var(--preview-pane-width, var(--preview-pane-flex, 2fr)));
      min-height: 0;
      min-width: 0;
    }
    .splitter {
      cursor: col-resize;
      background: var(--cortex-border-muted);
      transition: background 0.15s;
      min-height: 0;
    }
    .splitter:hover, .splitter:active { background: var(--cortex-primary); }
    .tree-pane {
      display: flex;
      flex-direction: column;
      min-height: 0;
      overflow: hidden;
    }
    .tree-pane file-tree {
      flex: 1;
      min-height: 0;
    }
    .mobile-layout {
      /* display:flex 让子元素(file-tree/file-list/.mobile-preview)的
         flex:1 生效，提供明确高度链。缺少这个会导致 .mobile-preview
         高度塌陷（因为 block 容器内 flex:1 无效），进而让 preview-pane
         内的 md-viewer（flex:1 1 0）塌陷为 0，预览内容不可见。 */
      display: flex; flex-direction: column;
      flex: 1; min-height: 0; position: relative;
    }
    .mobile-layout file-tree,
    .mobile-layout file-list,
    .mobile-layout file-search-results,
    .mobile-layout .mobile-preview {
      display: flex;
      flex-direction: column;
      flex: 1;
      min-height: 0;
    }
    .preview-col {
      display: flex;
      flex-direction: column;
      min-height: 0;
      background: var(--cortex-surface);
      border-left: 1px solid var(--cortex-border);
      overflow: hidden;
    }
    .preview-placeholder {
      flex: 1;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: var(--cortex-space-8);
      margin: var(--cortex-space-3);
      background: var(--cortex-surface-muted);
      border-radius: var(--cortex-radius-lg);
      color: var(--cortex-text-subtle);
      text-align: center;
      font-size: var(--cortex-fs-base);
    }
    .mobile-preview {
      flex: 1; min-height: 0; display: flex; flex-direction: column;
    }
    /* 移动端「未索引」提示页自带的返回条（对齐 preview-pane 的 mobile-header） */
    .preview-mobile-header {
      display: flex;
      align-items: center;
      gap: var(--cortex-space-2);
      padding: var(--cortex-space-2) var(--cortex-space-3);
      border-bottom: 1px solid var(--cortex-border);
      background: var(--cortex-surface);
      flex-shrink: 0;
    }
    .preview-mobile-header .mobile-back {
      background: var(--cortex-surface);
      color: var(--cortex-text-muted);
      border: 1px solid var(--cortex-border);
      cursor: pointer;
      width: 32px;
      height: 32px;
      border-radius: 50%;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 0;
      font-size: 18px;
      touch-action: manipulation;
      transition: background 0.15s, color 0.15s, border-color 0.15s;
    }
    .preview-mobile-header .mobile-back:hover {
      background: var(--cortex-primary-soft);
      color: var(--cortex-primary);
      border-color: var(--cortex-primary);
    }
    .preview-mobile-header .mobile-filename {
      flex: 1;
      min-width: 0;
      text-align: center;
      font-family: var(--cortex-font-mono);
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      /* 与左侧 32px 返回钮对称，保证文件名视觉居中 */
      margin-right: 32px;
    }
    /* 对话框卡片形态走公共块（AP-3）；此处仅保留本视图特有宽度 */
    dialog { min-width: 360px; }
    /* 深读技能删除确认（内联轻量确认框，非独立组件） */
    .confirm-dialog h3 {
      margin: 0 0 var(--cortex-space-3);
      font-size: var(--cortex-fs-md);
      color: var(--cortex-text);
    }
    .confirm-dialog p {
      margin: 0 0 var(--cortex-space-4);
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text-muted);
      line-height: 1.5;
    }
    .confirm-actions {
      display: flex;
      justify-content: flex-end;
      gap: var(--cortex-space-2);
    }
    /* 按钮形态走公共块（AP-4）：取消 = plain，删除 = danger */
    .toast {
      position: fixed; bottom: 24px; left: 50%;
      transform: translateX(-50%);
      padding: 8px 16px;
      background: var(--cortex-text);
      color: var(--cortex-surface);
      border-radius: var(--cortex-radius-md);
      font-size: var(--cortex-fs-sm);
      box-shadow: var(--cortex-shadow-lg);
      z-index: var(--cortex-z-modal);
      cursor: pointer;
    }
    /* 上传中：屏幕中心遮罩（大转圈 + 文案），两条上传路径共用 */
    .upload-overlay {
      position: fixed; inset: 0;
      display: flex; flex-direction: column;
      align-items: center; justify-content: center;
      gap: var(--cortex-space-4);
      background: color-mix(in srgb, var(--cortex-bg) 72%, transparent);
      backdrop-filter: blur(2px);
      z-index: var(--cortex-z-modal);
    }
    .upload-overlay .label {
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text-muted);
    }
    .back-btn {
      position: absolute; top: var(--cortex-space-2); left: var(--cortex-space-2);
      padding: 6px 12px;
      border: 1px solid var(--cortex-border);
      background: var(--cortex-surface);
      border-radius: var(--cortex-radius-sm);
      cursor: pointer;
      z-index: var(--cortex-z-base);
      font-size: var(--cortex-fs-sm);
    }
    /* 改动模式预览栏（diff header / 二进制占位卡片 / 预览按钮） */
    .diff-header {
      display: flex;
      align-items: center;
      gap: var(--cortex-space-2);
      padding: var(--cortex-space-2) var(--cortex-space-3);
      border-bottom: 1px solid var(--cortex-border);
      background: var(--cortex-surface);
      flex-shrink: 0;
      min-height: 44px;
    }
    .diff-header .diff-filename {
      flex: 1;
      min-width: 0;
      text-align: center;
      font-family: var(--cortex-font-mono);
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text);
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .diff-header .preview-btn {
      display: inline-flex;
      align-items: center;
      gap: var(--cortex-space-1);
      padding: 4px 10px;
      border: 1px solid var(--cortex-border);
      background: var(--cortex-surface);
      color: var(--cortex-text-muted);
      border-radius: var(--cortex-radius-sm);
      font-size: var(--cortex-fs-sm);
      cursor: pointer;
      transition: background 0.15s, color 0.15s, border-color 0.15s;
    }
    .diff-header .preview-btn:hover {
      background: var(--cortex-primary-soft);
      color: var(--cortex-primary);
      border-color: var(--cortex-primary);
    }
    .binary-card {
      flex: 1;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: var(--cortex-space-3);
      padding: var(--cortex-space-8);
      margin: var(--cortex-space-3);
      background: var(--cortex-surface-muted);
      border-radius: var(--cortex-radius-lg);
      color: var(--cortex-text-subtle);
      font-size: var(--cortex-fs-base);
      text-align: center;
    }
    .binary-card doclens-icon { font-size: 28px; }
    .binary-card .binary-title { color: var(--cortex-text); }
    .binary-card .binary-meta {
      display: flex;
      flex-direction: column;
      gap: var(--cortex-space-1);
      font-size: var(--cortex-fs-sm);
    }
    .binary-card .binary-meta > div {
      display: flex;
      align-items: center;
      gap: var(--cortex-space-2);
    }
    .binary-card .binary-meta span { color: var(--cortex-text-subtle); }
    .binary-card .binary-meta code {
      font-family: var(--cortex-font-mono);
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-muted);
    }
    @media (max-width: 1023px) {
      .desktop-layout { display: none; }
    }
    @media (min-width: 1024px) {
      .mobile-layout { display: none; }
    }
  `];;

  @state() private _dialog: DialogKind = null;
  @state() private _reparsePath = ""; // 重新解析目标图像路径
  /** 解压确认框目标：压缩包相对路径（ADR-0137） */
  @state() private _extractPath = "";
  /** 上传后待逐个确认解压的压缩包队列（多包逐个确认，ADR-0137 §10） */
  private _pendingExtracts: string[] = [];
  /** jsbridge 下载进行中（屏幕中心转圈遮罩，与 preview-pane 下载同视觉） */
  @state() private _downloading = false;
  @state() private _pickedSkill: SkillInfo | null = null; // 工具箱中选中的技能
  @state() private _toolboxSkills: SkillInfo[] | null = null; // 工具箱候选（null=加载中）
  @state() private _toolboxSkillsError: string | null = null;
  @state() private _toast: string | null = null;
  private _toastTimer: any = null;

  // preview state（与 search-view 同款，本地管理）
  /** 预览状态机（P1-2 收敛，reloadAfterSave=full：文件树宿主是管理语义，
   *  元数据可随重索引变化）。兼容 getter 保持渲染层零改动。 */
  private _preview = new PreviewController(this, {
    getPane: () => this.shadowRoot?.querySelector("preview-pane") ?? null,
    reloadAfterSave: "full",
  });
  private get _previewPath() { return this._preview.path; }
  private get _previewContent() { return this._preview.content; }
  private get _previewLanguage() { return this._preview.language; }
  private get _previewWritable() { return this._preview.writable; }
  private get _previewPages() { return this._preview.pages; }
  private get _previewPageStarts() { return this._preview.pageStarts; }
  private get _previewTokens() { return this._preview.tokens; }
  private get _previewAttachments() { return this._preview.attachments; }
  /** 文件字节数（ADR-0046 编辑阈值判定用）。 */
  private get _previewSizeBytes() { return this._preview.sizeBytes; }
  /** 预览失败态：NOT_INDEXED 特例（专属文案）或后端 detail 文案（如
   *  二进制 415「请下载后查看」）；null = 无错误。移动端 detail 层渲染
   *  带返回条的错误提示页（P1-2：状态在 controller，此 getter 归一）。
   *  ADR-0049 outsideWorkdir（workdir 外二进制）也是专属文案态。 */
  private get _previewError(): string | null {
    if (this._preview.notIndexed) return "NOT_INDEXED";
    if (this._preview.outsideWorkdir) {
      return this._preview.state.status === "outside-workdir"
        ? this._preview.state.message
        : null;
    }
    return this._preview.errorMessage;
  }

  @state() private _treePaneWidth = FilesView.TREE_PANE_WIDTH_DEFAULT;
  /** preview 栏宽；null = 无 localStorage 恢复值（首次），grid 用 1fr/2fr
   *  比例轨道（file-list:preview = 1:2）；拖动落盘后落 px 固定轨道。 */
  @state() private _previewPaneWidth: number | null = null;

  // 未提交改动模式 / 深读模式（CONTEXT.md 2026-10-01；ADR-0041）：
  // 状态机与副作用在 FilesModesController（AP-3 拆分），此处只留渲染接线。
  private _modes = new FilesModesController(this, {
    probeGitRoot: () => this._probeGitRoot(),
    probeBooks: () => this._probeBooks(),
    restoreNormalPreview: () => {
      if (this._previewPath) void this._previewPathWithDirtyCheck(this._previewPath);
    },
    toMobileList: () => {
      if (this._isMobile) actions.setMobilePane("list");
    },
    notify: (message) => this._showToast(message),
    onBookActivated: (book) => this._onBookActivated(book),
  });

  /** jsbridge 上传进行中（App 内）：禁用上传入口，防重复触发 */
  @state() private _uploading = false;

  /** 「设为工作目录」对话框（ADR-0049）：open 态 + 预填目标路径。 */
  @state() private _workdirDialogOpen = false;
  @state() private _workdirTarget = "";
  /** 家目录（快速跳转目标，ADR-0049；空 = 未取到，按钮隐藏）。 */
  @state() private _homeDir = "";

  private _unsubscribe?: () => void;
  /** 移动端 list↔detail 历史栈同步：上次看到的 pane / view（检测转换）+ 层退出注销 */
  private _lastMobilePane: "list" | "detail" = "list";
  private _lastViewSeen: import("../state/types").ViewId | undefined;
  private _unregisterLayerExit?: () => void;
  private _fileInput: HTMLInputElement | null = null;
  /** 文件名搜索防抖句柄（服务端化后按需发请求）。 */
  private _searchDebounce: number | undefined;
  /** 最近一次发起的搜索词：迟到响应守卫的比较基准（不能比 store——
   *  store.query 在响应落库前还是旧值，比 store 会把首个响应也判过期。 */
  private _lastSearchQuery = "";

  connectedCallback() {
    super.connectedCallback();
    this._unsubscribe = store.subscribe(() => this._onStoreChange());
    this._lastMobilePane = store.getState().files.mobilePane;
    this._lastViewSeen = store.getState().view;
    // 返回手势弹掉预览层（router.onLayerPop 分发）：回文件列表
    this._unregisterLayerExit = registerLayerExit(() => this._exitMobileDetail());
    this._ensureLoaded("");
    this._loadPaneWidths();
    // 家目录探测（ADR-0049 快速跳转）：复用 drives 端点顺带的 home 字段；
    // 失败静默（按钮不显示，不阻塞页面）
    void this._probeHomeDir();
    // 启动恢复：上次所在目录 + 选中文件（选择恢复，预览不自动拉）
    void this._restoreSelection();
    // reindex 完成后刷新当前目录，让 indexed 标志反映新索引（改名/新增后自动回填）
    window.addEventListener("cortex:watch-reindexed", this._onIndexUpdated);
    // 外部文件变化（编辑器/git pull 等，SSE status recent_changes 驱动）：
    // 命中当前预览文件时重拉预览——badge 已报变化而预览停旧内容的缺口。
    window.addEventListener("cortex:files-changed", this._onExternalFilesChanged);
  }

  /** store 订阅回调：改动/深读模式的相关切片已由 FilesModesController
   *  以 selector 订阅接管（同步轮次 + 当前目录）；此处只保留视图自身的
   *  重渲染触发 + 移动端 list↔detail 的历史栈同步（返回手势回列表）。 */
  private _onStoreChange() {
    const s = store.getState();
    const pane = s.files.mobilePane;
    if (pane !== this._lastMobilePane) {
      this._lastMobilePane = pane;
      if (pane === "detail") {
        focusHistory.enterLayer(FILES_PREVIEW_LAYER);
      } else if (focusHistory.isLayer(FILES_PREVIEW_LAYER)) {
        // 代码路径主动回列表（如 _goBack 的上溯分支）：把栈顶预览层弹掉，
        // 否则下次返回手势会多退一步。走 back() 交给 popstate，不直接 replace。
        focusHistory.leaveLayer(FILES_PREVIEW_LAYER, () => {});
      }
    } else if (pane === "detail" && !focusHistory.isLayer(FILES_PREVIEW_LAYER)) {
      if (s.view === "files" && this._lastViewSeen !== "files") {
        // 切回 files 且预览仍开：切走时 pop-before-navigate 已把预览层弹掉，
        // 就地重新标记当前 Tab 项，保证返回手势先关预览。与 chat 同构。
        focusHistory.reenterLayer(FILES_PREVIEW_LAYER);
      }
    }
    this._lastViewSeen = s.view;
    this.requestUpdate();
  }

  /** 返回手势弹掉预览层：回文件列表。按 store 的 mobilePane 判（不用视口）——
   *  栈的层与 pane 状态必须一致，否则断点切换后返回手势会错位。 */
  private _exitMobileDetail(): void {
    if (store.getState().files.mobilePane === "detail") {
      actions.setMobilePane("list");
    }
  }

  /** 探测知识库是否 git 根（入口显隐；非 git 根 / 探测失败均隐藏，Q6 决议）。 */
  private async _probeGitRoot(): Promise<boolean> {
    try {
      await gitApi.changes();
      return true;
    } catch {
      return false;
    }
  }

  /** 家目录探测（ADR-0049 快速跳转；drives 端点顺带，失败静默）。 */
  private async _probeHomeDir() {
    if (this._homeDir) return;
    try {
      const { home } = await filesApi.listDrives();
      if (home) this._homeDir = home;
    } catch { /* 静默：按钮不显示 */ }
  }

  /** 探测是否存在深读技能（入口显隐依据；失败静默隐藏，同 git 根探测）。 */
  private async _probeBooks(): Promise<boolean> {
    try {
      const books = await fetchBookSkills();
      return books.length > 0;
    } catch {
      return false;
    }
  }

  /** 深读书目行点击：跳 chat 新建技能会话，直发开场白（斜杠形态，
   *  与 files 工具箱同一条 pendingSkillChat 收尾链路；ADR-0041 D2）。 */
  private _onBookActivated(book: BookSkillItem) {
    const message = `/${book.name} 请按技能指引，先对本书内容做整体概要介绍，再以本书涉及的典型问题引导我开展深读。`;
    actions.setChatState({ state: "initial", currentSession: null, messages: [], streaming: false, lastError: null });
    actions.setPendingSkillChat({
      message,
      title: `深读 · ${book.title}`,
      isSkill: true,
    });
    router.navigate("chat");
  }

  /** 删除确认提交：真删技能目录（非内置 → DELETE 真删分支），刷新面板与入口。 */
  private async _onBookDeleteConfirm() {
    await this._modes.deleteBookConfirm();
  }

  /** 改动列表行点击 → 预览栏加载该文件的 Unified Diff。 */
  private async _onChangeActivated(e: CustomEvent<{ path: string }>) {
    if (this._isMobile) actions.setMobilePane("detail");
    await this._modes.openDiff(e.detail.path);
  }

  /** 祖先前缀链："a/b/c" → ["", "a", "a/b", "a/b/c"]。 */
  private _dirPrefixChain(dir: string): string[] {
    const parts = dir.split("/").filter(Boolean);
    return ["", ...parts.map((_, i) => parts.slice(0, i + 1).join("/"))];
  }

  /** 启动恢复（幂等）：展开并加载 currentDir 祖先链，让 file-tree 定位到
   *  上次目录、file-list 显示其内容；目录失效回退根目录并清选择；已删
   *  文件的幽灵选择按 live 列表过滤。预览 pane 不拉内容（用户点行触发）。
   *  login 卸载重挂载后重跑无害：treeCache 命中时 _ensureLoaded no-op。 */
  private async _restoreSelection() {
    const { currentDir, selectedPaths } = store.getState().files;
    if (!currentDir) return;
    // ADR-0049：外部浏览态不持久化（会话记忆写入侧已过滤）；防御性兜底
    // ——旧版本可能已写入绝对路径，重置回 workdir 根
    if (isOutsideWorkdir(currentDir)) {
      actions.setFilesState({ currentDir: "", selectedPaths: [], error: null });
      return;
    }
    for (const p of this._dirPrefixChain(currentDir)) {
      await this._ensureLoaded(p);
      if (!(p in store.getState().files.treeCache)) {
        // 目录已删/workdir 变更（_ensureLoaded 吞错，用 cache 缺 key 判定失效）
        actions.setFilesState({ currentDir: "", selectedPaths: [], error: null });
        return;
      }
      actions.expandDir(p);
    }
    const entries = store.getState().files.treeCache[currentDir] ?? [];
    const live = new Set(entries.map((e) => e.path));
    const kept = selectedPaths.filter((p) => live.has(p));
    if (kept.length !== selectedPaths.length) {
      actions.setFilesState({ selectedPaths: kept });
    }
  }

  /** reindex 完成后（cortex:watch-reindexed）：刷新当前目录列表与已索引文档列表，
   *  让 indexed 标志反映新索引（改名/新增/删除后自动回填）。仅在 files 视图挂载时生效。 */
  private _onIndexUpdated = () => {
    void this._refreshFileList();
  };

  /** 外部文件变化（cortex:files-changed）：当前预览文件在变化清单中 → 重拉
   *  预览（content + tokens 一起换新）。编辑态不打扰——用户正在改，外部
   *  改动等退出编辑后再看；文件列表不动（reindexed 已管）。 */
  private _onExternalFilesChanged = (e: Event) => {
    const paths = (e as CustomEvent<{ paths: string[] }>).detail?.paths ?? [];
    if (this._previewPath && paths.includes(this._previewPath) && this._dialog !== "skill-run") {
      void this._reloadPreview();
    }
  };

  /** 失效当前目录缓存并重拉目录列表（下拉刷新与 reindex 回调共用）。
   *  2026-10-25：不再重拉全量文档清单（79MB）——文件名搜索已服务端化，
   *  清单没有消费方了；目录 indexed 标志走 /files/list 本身。 */
  private async _refreshFileList(): Promise<void> {
    const dir = store.getState().files.currentDir;
    actions.invalidateDir(dir);
    void this._ensureLoaded(dir);
  }

  /** 下拉刷新（移动端 pull-to-refresh）：list 层刷新当前目录；
   *  detail 层正常已被 data-ptr-off 拦截，这里双保险直接跳过。 */
  async refresh(): Promise<void> {
    if (this._state.mobilePane === "detail") return;
    await this._refreshFileList();
  }

  private _loadPaneWidths() {
    const treeSaved = localStorage.getItem(FilesView.TREE_PANE_WIDTH_KEY);
    if (treeSaved) {
      const w = Number(treeSaved);
      if (!Number.isNaN(w)) {
        this._treePaneWidth = Math.max(
          FilesView.TREE_PANE_WIDTH_MIN,
          Math.min(FilesView.TREE_PANE_WIDTH_MAX, w),
        );
      }
    }
    const previewSaved = localStorage.getItem(FilesView.PREVIEW_PANE_WIDTH_KEY);
    if (previewSaved) {
      const w = Number(previewSaved);
      if (!Number.isNaN(w)) {
        this._previewPaneWidth = Math.max(
          FilesView.PREVIEW_PANE_WIDTH_MIN,
          Math.min(FilesView.PREVIEW_PANE_WIDTH_MAX, w),
        );
      }
    }
    // previewSaved 缺失：保持 null → grid 走 1:2 比例轨道（首次进入）
  }

  /** 左 splitter：拖动 file-tree 右边缘。dx 正 = 变宽。
   *  动态上限 = files-view 实际宽 - preview 宽 - 中间栏最小 - splitters，避免挤掉中间栏。 */
  private _onTreeSplitterMouseDown = (e: MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const startWidth = this._treePaneWidth;
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const onMove = (ev: MouseEvent) => {
      const dx = ev.clientX - startX;
      const hostWidth = this.clientWidth;
      const previewW = this._previewPaneWidth ?? FilesView.PREVIEW_PANE_WIDTH_DEFAULT;
      const dynMax = hostWidth > 0
        ? hostWidth - previewW - FilesView.MIDDLE_PANE_MIN - FilesView.SPLITTERS_TOTAL
        : FilesView.TREE_PANE_WIDTH_MAX;
      const cap = Math.min(FilesView.TREE_PANE_WIDTH_MAX, dynMax);
      const w = Math.max(
        FilesView.TREE_PANE_WIDTH_MIN,
        Math.min(cap, startWidth + dx),
      );
      if (w !== this._treePaneWidth) this._treePaneWidth = w;
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      localStorage.setItem(
        FilesView.TREE_PANE_WIDTH_KEY,
        String(this._treePaneWidth),
      );
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  };

  /** 右 splitter：拖动 preview-col 左边缘。dx 负 = 变宽。
   *  动态上限 = files-view 实际宽 - tree 宽 - 中间栏最小 - splitters，避免挤掉中间栏。 */
  private _onPreviewSplitterMouseDown = (e: MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    // 起始宽：优先当前实测渲染宽（比例轨道下 _previewPaneWidth 为 null，
    // 拖动应基于用户眼前实际宽度，不能跳回 DEFAULT 造成跳动）
    const col = this.renderRoot.querySelector(".preview-col") as HTMLElement | null;
    const startWidth = this._previewPaneWidth ?? (col?.getBoundingClientRect().width || FilesView.PREVIEW_PANE_WIDTH_DEFAULT);
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const onMove = (ev: MouseEvent) => {
      const dx = ev.clientX - startX;
      const hostWidth = this.clientWidth;
      const dynMax = hostWidth > 0
        ? hostWidth - this._treePaneWidth - FilesView.MIDDLE_PANE_MIN - FilesView.SPLITTERS_TOTAL
        : FilesView.PREVIEW_PANE_WIDTH_MAX;
      const cap = Math.min(FilesView.PREVIEW_PANE_WIDTH_MAX, dynMax);
      const w = Math.max(
        FilesView.PREVIEW_PANE_WIDTH_MIN,
        Math.min(cap, startWidth - dx),
      );
      if (w !== this._previewPaneWidth) this._previewPaneWidth = w;
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      localStorage.setItem(
        FilesView.PREVIEW_PANE_WIDTH_KEY,
        String(this._previewPaneWidth),
      );
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  };

  disconnectedCallback() {
    this._unsubscribe?.();
    this._unregisterLayerExit?.();
    if (this._toastTimer) clearTimeout(this._toastTimer);
    window.removeEventListener("cortex:watch-reindexed", this._onIndexUpdated);
    window.removeEventListener("cortex:files-changed", this._onExternalFilesChanged);
    super.disconnectedCallback();
  }

  private get _state() { return store.getState().files; }

  private get _isMobile() {
    return typeof window !== "undefined" && window.innerWidth < 1024;
  }

  private async _ensureLoaded(path: string) {
    const { treeCache } = store.getState().files;
    if (path in treeCache) return;
    try {
      actions.setFilesState({ listing: true });
      // 「此电脑」虚拟层（ADR-0049）：盘符清单转 Entry 形态（path=盘符根）
      let entries;
      if (isDrivesLayer(path)) {
        const { drives, home } = await filesApi.listDrives();
        if (home) this._homeDir = home;  // 快速跳转缓存（ADR-0049）
        entries = drives.map<FileEntryLike>((d) => ({
          name: d,
          path: d,
          is_dir: true,
          size: 0,
          modified_at: "",
          indexed: false,
          writable: false,
          has_child_dirs: true,
        }));
      } else {
        const res = await filesApi.list(path);
        entries = res.entries;
      }
      if (store.getState().files.treeCache !== treeCache) {
        // 期间 treeCache 已被其他请求替换，做 merge 而非覆盖
        const fresh = store.getState().files.treeCache;
        if (path in fresh) return;
        actions.setFilesState({
          treeCache: { ...fresh, [path]: entries },
          listing: false,
        });
        return;
      }
      actions.setFilesState({
        treeCache: { ...treeCache, [path]: entries },
        listing: false,
      });
    } catch (e: any) {
      actions.setFilesState({ listing: false, error: e?.message || "加载失败" });
      this._showToast(e?.message || "加载失败");
    }
  }

  /** 面包屑分段跳转（ADR-0049）：selectDir + 加载（绝对链/此电脑层没有
   *  下钻逐级 ensureLoaded 的既有缓存保证，事件驱动宿主统一走这里）。 */
  private _onGoDir = async (e: CustomEvent<{ path: string }>) => {
    const path = e.detail.path;
    actions.selectDir(path);
    await this._ensureLoaded(path);
  };

  /** 「设为工作目录」（ADR-0049）：file-list 面包屑行尾按钮 → 弹现有
   *  workdir-switch-dialog（预填路径），确认链路（孤儿任务警告/切换窗口
   *  遮罩/整页 reload）全部复用。 */
  private _onSetWorkdir = (e: CustomEvent<{ path: string }>) => {
    this._workdirTarget = e.detail.path;
    this._workdirDialogOpen = true;
  };

  private _closeWorkdirDialog = () => {
    this._workdirDialogOpen = false;
    this._workdirTarget = "";
  };

  updated() {
    // preview 由 _onFileListActivated 主动驱动，无需在 update 中被动触发
    // 登记模式列表组件句柄（AP-3：controller 经公共 refresh() 调子组件，
    // 消 `as any` 直捣子组件内部）
    this._modes.registerChangesList(
      this.shadowRoot?.querySelector<GitChangesList>("git-changes-list") ?? null,
    );
    this._modes.registerDeepReadList(
      this.shadowRoot?.querySelector<DeepReadList>("deep-read-list") ?? null,
    );
  }

  private _showToast(msg: string) {
    this._toast = msg;
    if (this._toastTimer) clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => { this._toast = null; }, 3500);
  }

  private _onAction(e: CustomEvent<{ name: string }>) {
    const name = e.detail.name;
    if (name === "refresh") {
      // 桌面工具栏刷新按钮：与移动端下拉刷新同一路径
      void this._refreshFileList();
      return;
    }
    if (name === "set-workdir") {
      // 移动端 more 菜单入口（ADR-0049）：对当前浏览目录弹切换确认
      const dir = store.getState().files.currentDir;
      if (dir) this._onSetWorkdir(new CustomEvent("set-workdir", { detail: { path: dir } }));
      return;
    }
    if (name === "goto-workdir") {
      // 快速跳转回工作目录根（ADR-0049）：外部浏览的回程捷径
      actions.selectDir("");
      void this._ensureLoaded("");
      if (this._isMobile) actions.setMobilePane("list");
      return;
    }
    if (name === "goto-home") {
      // 快速跳转家目录（ADR-0049）：外部绝对路径直入
      if (this._homeDir) {
        actions.selectDir(this._homeDir);
        void this._ensureLoaded(this._homeDir);
        if (this._isMobile) actions.setMobilePane("list");
      }
      return;
    }
    if (name === "git-changes") {
      this._modes.toggleChangesMode();
      return;
    }
    if (name === "deep-read") {
      this._modes.toggleDeepReadMode();
      return;
    }
    if (name === "upload") {
      this._openFilePicker();
      return;
    }
    if (name === "copy-path") {
      this._copySelectedPaths();
      return;
    }
    if (name === "download") {
      // 单选生效（与重命名同口径）；目录无下载意义，列表层已置灰、此处双保险
      if (this._state.selectedPaths.length !== 1) return;
      void this._downloadSelected(this._state.selectedPaths[0]);
      return;
    }
    if (name === "extract") {
      // 单选压缩包（ADR-0137：解压是压缩包的一等操作）
      if (this._state.selectedPaths.length !== 1) return;
      const p = this._state.selectedPaths[0];
      if (!isArchiveName(p.split("/").pop() || "")) return;
      this._openExtract(p);
      return;
    }
    if (name === "skill-toolbox") {
      // 目录也可入选（accept_dirs 技能如 knowledge-base 可做目录范围问答），
      // 只要勾选非空即可开工具箱
      if (this._state.selectedPaths.length === 0) return;
      this._pickedSkill = null;
      this._dialog = "skill-toolbox";
      void this._loadToolboxSkills();
      return;
    }
    if (["mkdir", "new-file", "rename", "move", "delete"].includes(name)) {
      if (name === "rename" && this._state.selectedPaths.length !== 1) return;
      if ((name === "move" || name === "delete") && this._state.selectedPaths.length === 0) return;
      this._dialog = name as DialogKind;
    }
  }

  /** 下载选中文件（单选）：与 preview-pane 共用 utils/download.ts 的统一
   *  编排（WebView 内 jsbridge 原生通道 / 浏览器 `<a>` 兜底），同视觉
   *  （下载中屏幕中心转圈遮罩 download-overlay）。 */
  private async _downloadSelected(path: string): Promise<void> {
    if (this._downloading) return;
    this._downloading = true;
    try {
      const r = await downloadServerFile(path);
      if (r.via !== "jsbridge") return;
      if (r.name) this._showToast(`已保存到下载目录：${r.name}`);
      else if (r.error) this._showToast(`下载失败：${r.error}`);
      // 两字段皆空 = unauthorized 已在公共编排内跳登录，此处静默
    } finally {
      this._downloading = false;
    }
  }

  /** 选中项里过滤掉目录，只留文件（技能 read_document 只能读文件）。 */
  private _selectedFilePaths(): string[] {
    const { treeCache, selectedPaths } = this._state;
    // 多选可跨目录：从各目录缓存收集 entry 判定 is_dir
    const entryByPath = new Map<string, { path: string; is_dir: boolean }>();
    for (const entries of Object.values(treeCache)) {
      for (const en of entries) entryByPath.set(en.path, en);
    }
    return selectedPaths.filter((p) => {
      const en = entryByPath.get(p);
      return en ? !en.is_dir : true; // 缓存未知时保留（宁可传错不漏选）
    });
  }

  /** 按技能能力决定清单：accept_dirs 技能保留目录（目录范围问答），否则只留文件。 */
  private _pathsForSkill(skill: SkillInfo): string[] {
    return skill.accept_dirs
      ? [...this._state.selectedPaths]
      : this._selectedFilePaths();
  }

  /** 拉取工具箱白名单技能（对话框数据源，ADR-0016 §5 起由调用方供给）。 */
  private async _loadToolboxSkills() {
    this._toolboxSkills = null;
    this._toolboxSkillsError = null;
    try {
      this._toolboxSkills = await fetchSkills();
    } catch (e) {
      this._toolboxSkillsError = (e as Error)?.message || "技能列表加载失败";
    }
  }

  /** 工具箱中点选技能 → 进入确认对话框。 */
  private _onSkillPick(e: CustomEvent<{ skill: SkillInfo }>) {
    this._pickedSkill = e.detail.skill;
    this._dialog = "skill-run";
  }

  /** 确认对话框「开始对话」：拼消息 → pendingSkillChat → 切 chat 视图。 */
  private _onSkillRunSubmit(e: CustomEvent<{ prompt: string }>) {
    const skill = this._pickedSkill;
    const paths = skill ? this._pathsForSkill(skill) : [];
    this._dialog = null;
    if (!skill || paths.length === 0) return;

    // 斜杠形态（与对话页直发/手敲 /技能名 同链路）：后端检测前缀注入
    // load_skill hint；文件清单保留在消息正文（供模型与提取式引文使用）。
    const lines = [
      `/${skill.name} 按技能指引处理以下文件`,
      "",
      "文件：",
      ...paths.map((p) => `- ${p}`),
      "",
      `补充要求：${e.detail.prompt || "无"}`,
    ];
    // 用户显式点选技能 → 记入最近技能（ADR-0016 §2，与对话页直发同一账本）
    recordSkillUse(skill.name);
    const firstFile = paths[0].split("/").pop() ?? paths[0];
    // 技能对话总是新建会话：重置 chat 视图态（旧对话保留在历史列表，可回）
    actions.setChatState({ state: "initial", currentSession: null, messages: [], streaming: false, lastError: null });
    actions.setPendingSkillChat({
      message: lines.join("\n"),
      title: `${skill.name} · ${firstFile}`,
      isSkill: true,
    });
    actions.clearSelection();
    // 必须走 router：hash 是 view 的唯一真相源。直接 actions.setView 会让
    // hash 停留在 #/files，之后点 files tab 时 navigate() 因 hash 未变
    // 提前 return，表现为「tab 点击无响应」
    router.navigate("chat");
  }

  /** 拷贝选中项路径到剪贴板（相对 workdir，多选时每行一个、逐个加双引号）。
   *  AP-5：改走 utils/clipboard 单一入口（含非安全上下文降级）。 */
  private _copySelectedPaths() {
    const paths = this._state.selectedPaths;
    if (paths.length === 0) return;
    const text = quotePaths(paths);
    void copyText(text).then((ok) =>
      this._showToast(ok ? `已复制 ${paths.length} 个路径` : "复制失败（剪贴板不可用）"),
    );
  }

  private _openFilePicker() {
    // NexBox WebView 内 X5 内核不弹 input file 选择器 → 走 jsbridge 原生通道
    //（App 版本过旧未实现该接口时自动降级回 input 方案）
    if (jsbridgeUploadAvailable()) {
      void this._uploadViaJsbridge(this._state.currentDir);
      return;
    }
    if (!this._fileInput) {
      this._fileInput = document.createElement("input");
      this._fileInput.type = "file";
      this._fileInput.multiple = true;
      this._fileInput.style.display = "none";
      this._fileInput.addEventListener("change", () => {
        if (this._fileInput && this._fileInput.files && this._fileInput.files.length > 0) {
          this._uploadFiles(Array.from(this._fileInput.files), this._state.currentDir);
          this._fileInput.value = "";
        }
      });
      document.body.appendChild(this._fileInput);
    }
    this._fileInput.click();
  }

  private async _onMkdirSubmit(e: CustomEvent<{ path: string }>) {
    this._dialog = null;
    try {
      await filesApi.mkdir(e.detail.path);
      const parent = e.detail.path.includes("/")
        ? e.detail.path.slice(0, e.detail.path.lastIndexOf("/"))
        : "";
      actions.invalidateDir(parent);
      await this._ensureLoaded(parent);
      actions.expandDir(parent);
      this._showToast("目录已创建");
    } catch (e: any) {
      this._showToast(e?.message || "创建失败");
    }
  }

  private async _onNewFileSubmit(e: CustomEvent<{ path: string }>) {
    const path = e.detail.path;
    this._dialog = null;
    try {
      await filesApi.createFile(path);
      const parent = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
      actions.invalidateDir(parent);
      await this._ensureLoaded(parent);
      this._showToast("文件已创建");
      // 直接打开新文件的预览，衔接后续编辑（空文件可能尚未入索引，
      // NOT_INDEXED 属预期态，预览栏会给出占位提示）
      void this._previewPathWithDirtyCheck(path);
      if (this._isMobile) actions.setMobilePane("detail");
    } catch (e: any) {
      this._showToast(e?.message || "创建失败");
    }
  }

  private async _onRenameSubmit(e: CustomEvent<{ newName: string }>) {
    const path = this._state.selectedPaths[0];
    this._dialog = null;
    try {
      await filesApi.rename(path, e.detail.newName);
      actions.invalidateDir(this._state.currentDir);
      await this._ensureLoaded(this._state.currentDir);
      // 若重命名的是当前预览文件，更新 previewPath 并重载内容
      if (this._previewPath === path) {
        const newPath = path.includes("/")
          ? path.slice(0, path.lastIndexOf("/") + 1) + e.detail.newName
          : e.detail.newName;
        this._preview.renamePath(newPath);
        void this._reloadPreview();
      }
      this._showToast("已重命名");
    } catch (e: any) {
      this._showToast(e?.message || "重命名失败");
    }
  }

  private async _onMoveSubmit(e: CustomEvent<{ destDir: string; overwrite: boolean }>) {
    const sel = [...this._state.selectedPaths];
    this._dialog = null;
    try {
      const res = await filesApi.move(sel, e.detail.destDir, e.detail.overwrite);
      const parents = new Set<string>();
      sel.forEach(p => {
        parents.add(p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "");
      });
      parents.add(e.detail.destDir);
      parents.forEach(p => actions.invalidateDir(p));
      for (const p of parents) await this._ensureLoaded(p);
      actions.clearSelection();
      this._showToast(res.skipped.length
        ? `已移动 ${res.moved.length} 项，${res.skipped.length} 项跳过`
        : `已移动 ${res.moved.length} 项`);
    } catch (e: any) {
      this._showToast(e?.message || "移动失败");
    }
  }

  private async _onDeleteSubmit(e: CustomEvent<{ paths: string[] }>) {
    const paths = [...e.detail.paths];
    this._dialog = null;
    let deleted = 0;
    let failed = 0;
    for (const p of paths) {
      try {
        await filesApi.remove(p);
        deleted++;
        actions.invalidateSubtree(p);
        const parent = p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : "";
        actions.invalidateDir(parent);
      } catch {
        failed++;
      }
    }
    const parents = new Set<string>();
    paths.forEach(p => parents.add(p.includes("/") ? p.slice(0, p.lastIndexOf("/")) : ""));
    for (const p of parents) await this._ensureLoaded(p);
    // 若删除了正在预览的文件，清空 preview state
    if (this._previewPath && paths.includes(this._previewPath)) {
      this._preview.clear();
    }
    actions.clearSelection();
    this._showToast(failed
      ? `已删除 ${deleted}，失败 ${failed}`
      : `已删除 ${deleted} 项`);
  }

  private _onDropFiles(e: CustomEvent<{ files: File[]; destDir: string }>) {
    this._uploadFiles(e.detail.files, e.detail.destDir);
  }

  private async _uploadFiles(files: File[], destDir: string) {
    if (this._uploading) return;
    this._uploading = true;
    let ok = 0;
    let skipped = 0;
    let lastError = "";
    /** 经 hash 反查确认覆盖原文件的数量（toast 单列）。 */
    let restored = 0;
    /** 覆盖原文件后须失效刷新的额外目录（原文件所在目录 ≠ 上传目标目录）。 */
    const extraDirs = new Set<string>();
    try {
      for (const f of files) {
        // hash 反查分流（恢复预览栏上传删除后丢失的「覆盖原文件」闭环）：
        // 文件名带 hash6（doclens 下载产物）且索引命中 → 用户确认后走
        // /api/preview/upload 覆盖原位；否则/取消 → 常规目录上传
        const probe = await probeUploadTarget(f.name);
        if (probe.match && probe.path) {
          const dir = probe.path.includes("/")
            ? probe.path.slice(0, probe.path.lastIndexOf("/"))
            : "";
          const yes = window.confirm(
            `"${f.name}" 看起来源自知识库文件 "${probe.path}"。\n` +
            "确定 = 覆盖原文件；取消 = 作为新文件存入当前目录",
          );
          if (yes) {
            try {
              await uploadPreview(f);
              restored++;
              // 原文件在别的目录 → 额外失效刷新该目录；同目录则 destDir 覆盖
              if (dir && dir !== destDir) extraDirs.add(dir);
              continue;
            } catch (e: any) {
              lastError = e?.message || "覆盖原文件失败";
              continue;
            }
          }
        }
        try {
          const res = await filesApi.upload(f, destDir, false);
          ok++;
          // 可解压压缩包 → 入队，上传收尾后逐个弹确认（ADR-0137）
          if (res.archive && isArchiveName(f.name)) this._pendingExtracts.push(res.path);
        } catch (e: any) {
          if (e?.code === "ALREADY_EXISTS") {
            skipped++;
          } else {
            lastError = e?.message || "上传失败";
          }
        }
      }
      await this._finishUpload(destDir, ok, skipped, lastError, restored, extraDirs);
    } finally {
      this._uploading = false;
      this._drainExtractQueue();
    }
  }

  /** 打开解压确认框（上传后入队 / 文件列表选中压缩包「解压」共用）。 */
  private _openExtract(path: string) {
    this._extractPath = path;
    this._dialog = "extract";
  }

  /** 逐个弹出待确认的压缩包；用户处理完一个再弹下一个。 */
  private _drainExtractQueue() {
    if (this._dialog === "extract") return; // 正在处理
    const next = this._pendingExtracts.shift();
    if (next) this._openExtract(next);
  }

  private _onExtractDone = (e: CustomEvent<{ targetDir: string; extracted: number; deletedArchive: boolean }>) => {
    const { targetDir, extracted, deletedArchive } = e.detail;
    this._dialog = null;
    this._extractPath = "";
    const parent = targetDir.includes("/") ? targetDir.slice(0, targetDir.lastIndexOf("/")) : "";
    actions.invalidateDir(parent);
    actions.invalidateDir(targetDir);
    void this._ensureLoaded(parent);
    const parts = [`已解压 ${extracted} 个文件到 ${targetDir}/`];
    if (deletedArchive) parts.push("压缩包已删除");
    this._showToast(parts.join("，"));
    this._drainExtractQueue();
  };

  private _onExtractCancel = () => {
    this._dialog = null;
    this._extractPath = "";
    this._drainExtractQueue();
  };

  /** 上传收尾：失效缓存 + 刷新目录 + toast 汇总（input 路径与 jsbridge 路径共用）。
   *  restored/extraDirs 仅 Web 目录上传路径使用（hash 反查覆盖原文件的
   *  计数与原文件所在目录的额外刷新）。 */
  private async _finishUpload(
    destDir: string, ok: number, skipped: number, lastError: string,
    restored = 0, extraDirs: Set<string> = new Set(),
  ) {
    actions.invalidateDir(destDir);
    for (const d of extraDirs) actions.invalidateDir(d);
    await this._ensureLoaded(destDir);
    for (const d of extraDirs) await this._ensureLoaded(d);
    if (lastError && ok === 0 && restored === 0) {
      this._showToast(lastError);
    } else {
      const parts = [`已上传 ${ok}`];
      if (restored > 0) parts.push(`覆盖原文件 ${restored}`);
      if (skipped > 0) parts.push(`跳过 ${skipped}`);
      if (lastError) parts.push(`部分失败`);
      this._showToast(parts.join("，"));
    }
  }

  /**
   * App 内上传（jsbridge 通道）：原生选文件并直传服务器（大文件不走 base64 回传）。
   * 契约见 docs/jsbridge/upload_bridge.md；用户取消静默；401 跳登录页。
   */
  private async _uploadViaJsbridge(destDir: string) {
    if (this._uploading) return;
    this._uploading = true;
    try {
      const res = await pickAndUploadFiles({
        destDir,
        uploadUrl: `${window.location.origin}/api/files/upload`,
      });
      if (!res) return; // 用户在选择器取消
      if (res.unauthorized) {
        // 原生上传遇 401：与 client.ts 的 401 统一钩子行为对齐（app.ts 注入）
        actions.setAuthState({ authenticated: false });
        router.navigate("login");
        return;
      }
      let lastError = "";
      for (const r of res.results) {
        if (!r.ok && r.code !== "ALREADY_EXISTS") {
          lastError = r.detail || r.code || "上传失败";
        }
        // 原生回传不含 archive 标记，按文件名后缀识别（与后端 _archive_ext 同源）
        if (r.ok && r.path && isArchiveName(r.name)) this._pendingExtracts.push(r.path);
      }
      await this._finishUpload(destDir, res.uploadedCount, res.skippedCount, lastError);
    } catch (e) {
      this._showToast(e instanceof Error ? e.message : "上传失败");
    } finally {
      this._uploading = false;
      this._drainExtractQueue();
    }
  }

  private _goBack() {
    const pane = this._state.mobilePane;
    if (pane === "detail") {
      // detail → list（文件名搜索结果也渲染在 list 层，无独立 tree 层）
      actions.setMobilePane("list");
    } else {
      // list 是第一层：返回 = 上溯一级目录（ADR-0049：workdir 根可继续
      // 上溯到 workdir 父目录；盘符根之上是「此电脑」层）
      const { currentDir } = this._state;
      if (currentDir === "") {
        const parent = parentOfBrowseRoot(store.getState().status?.workdir);
        if (parent) {
          actions.selectDir(parent);
          void this._ensureLoaded(parent);
        }
        return;
      }
      const parent = parentBrowsePath(currentDir);
      if (parent === null) return;
      actions.selectDir(parent);
      void this._ensureLoaded(parent);
    }
  }

  private async _onFileListActivated(e: CustomEvent<{ path: string; is_dir: boolean }>) {
    if (e.detail.is_dir) {
      actions.selectDir(e.detail.path);
      await this._ensureLoaded(e.detail.path);
      return;
    }
    // 文件：dirty 检查后切换预览
    await this._previewPathWithDirtyCheck(e.detail.path);
    if (this._isMobile) {
      actions.setMobilePane("detail");
    }
  }

/** dirty 检查后切换预览；用户拒绝丢弃时不切换。复用给所有触发预览的入口。 */
  private _previewPathWithDirtyCheck(path: string) {
    return this._preview.safeAction(() => this._fetchPreview(path));
  }

  private async _fetchPreview(path: string) {
    // PST 拦截/错误三分支已收敛 controller（P1-2）；其他失败（如二进制
    // 415）toast 仍弹一瞬作即时反馈（controller 只管状态）。
    const before = this._preview.path;
    await this._preview.open(path);
    if (this._preview.errorMessage && this._preview.path !== before) {
      this._showToast(this._preview.errorMessage);
    }
  }

  private _reloadPreview() {
    return this._preview.reload();
  }

  /** PST 邮件列表行点击 → 打开派生邮件预览（走普通 preview 流程，含附件清单）。 */
  private _onOpenPstEmail = async (e: CustomEvent<{ path: string }>) => {
    await this._previewPathWithDirtyCheck(e.detail.path);
    if (this._isMobile) {
      actions.setMobilePane("detail");
    }
  };

  private _onPreviewDirty = (e: CustomEvent<{ dirty: boolean }>) => {
    this._preview.onDirtyChange(e.detail.dirty);
  };

  private _onPreviewSaved = (e: CustomEvent<{ content: string }>) => {
    // content 回填 + tokens 清空 + 全量重拉已收敛 controller（P1-2）
    void this._preview.onSaved(e.detail.content);
    this._showToast("已保存");
  };

  private _onPreviewSaveFailed = (e: CustomEvent<{ message: string }>) => {
    this._showToast(`保存失败：${e.detail.message}`);
  };

  /** 预览 pane 下载成功（App 内 jsbridge 通道） */
  private _onPreviewDownloadSuccess = (e: CustomEvent<{ name: string }>) => {
    this._showToast(`已保存到下载目录：${e.detail.name}`);
  };

  /** 预览 pane 拷贝路径结果（clipboard 不可用时可见失败）。 */
  private _onPathCopied = (e: CustomEvent<{ ok: boolean }>) => {
    if (e.detail.ok) this._showToast("已复制路径");
    else this._showToast("复制失败（剪贴板不可用）");
  };

  /** 预览 md 复制失败（AP-5 遗留接线：md-viewer 的 copy-failed 冒泡穿
   *  shadow 到宿主，此前预览页无监听——失败无反馈）。 */
  private _onPreviewCopyFailed = (): void =>
    this._showToast("复制失败，请手动选择文本");

  /** 预览 pane 阅读书签收藏反馈（added / duplicate / full）。 */
  private _onBookmarkAdded = () => this._showToast("已收藏书签");
  private _onBookmarkDuplicate = () => this._showToast("此处已有书签");
  private _onBookmarkFull = () => this._showToast("书签已满（200 条），请先清理");

  private _onPreviewDownloadFailed = (e: CustomEvent<{ message: string }>) => {
    this._showToast(`下载失败：${e.detail.message}`);
  };

  private _renderPreviewErrorHint(mobile = false) {
    // ADR-0049：workdir 外二进制（合成预览依赖索引）专属提示
    let hint: ReturnType<typeof html>;
    if (this._preview.outsideWorkdir) {
      hint = html`<div class="preview-placeholder">
          ${this._previewError ?? "该格式的预览依赖索引。"}<br>
          请将所在目录设为工作目录后重试。
        </div>`;
    } else if (this._previewError === "NOT_INDEXED") {
      hint = html`<div class="preview-placeholder">
          该文件未索引，无法预览。<br>
          请先执行 doclens index 后重试。
        </div>`;
    } else {
      hint = html`<div class="preview-placeholder">
          ${this._previewError ?? "预览失败"}
        </div>`;
    }
    // 移动端 detail 层无 preview-pane 的 mobile-header，须自带返回条，
    // 否则用户卡在「未索引」提示页无法回文件列表
    if (!mobile) return hint;
    const name = this._previewPath?.split("/").pop() ?? "";
    return html`
      <div class="preview-mobile-header">
        <button
          class="mobile-back"
          type="button"
          aria-label="返回"
          @click=${() => this._goBack()}
        ><doclens-icon name="arrow-left"></doclens-icon></button>
        <span class="mobile-filename" title=${this._previewPath}>${name}</span>
      </div>
      ${hint}
    `;
  }

  /** 改动模式预览栏：极简 header（Q14）+ diff-viewer / 二进制占位卡片（Q8）。 */
  private _renderDiffPane(mobile: boolean) {
    const name = this._modes.diffPath ? this._modes.diffPath.split("/").pop() ?? this._modes.diffPath : "";
    const header = html`
      <div class="diff-header">
        ${mobile
          ? html`<button
              class="mobile-back"
              type="button"
              aria-label="返回"
              @click=${() => this._goBack()}
            ><doclens-icon name="arrow-left"></doclens-icon></button>`
          : null}
        <span class="diff-filename" title=${this._modes.diffPath}>${name}</span>
        ${this._modes.diffPath && this._modes.diffResp?.kind !== "deleted"
          ? html`<button
              class="preview-btn"
              type="button"
              title="打开该文件的常规预览（退出 diff 视图）"
              @click=${() => this._openNormalPreview()}
            ><doclens-icon name="file"></doclens-icon><span class="btn-label">预览</span></button>`
          : null}
      </div>
    `;
    let body: unknown;
    if (!this._modes.diffPath) {
      body = html`<div class="preview-placeholder">点击改动列表中的文件查看差异</div>`;
    } else if (this._modes.diffError) {
      body = html`<div class="preview-placeholder">${this._modes.diffError}</div>`;
    } else if (!this._modes.diffResp) {
      body = html`<div class="preview-placeholder">加载差异…</div>`;
    } else if (this._modes.diffResp.is_binary) {
      const info = this._modes.diffResp.binary_info;
      const fmt = (n: number | null) => (n === null ? "—" : `${n} B`);
      body = html`
        <div class="binary-card">
          <doclens-icon name="alert-triangle"></doclens-icon>
          <div class="binary-title">二进制文件${this._modes.diffResp.kind === "deleted" ? "已删除" : "已修改"}，无行级差异</div>
          <div class="binary-meta">
            <div><span>旧版本</span><code>${info?.old_sha ?? "—"}</code><span>${fmt(info?.old_size ?? null)}</span></div>
            <div><span>新版本</span><code>${info?.new_sha ?? "—"}</code><span>${fmt(info?.new_size ?? 0)}</span></div>
          </div>
        </div>
      `;
    } else {
      body = html`<diff-viewer .diff=${this._modes.diffResp.diff}></diff-viewer>`;
    }
    return html`${header}${body}`;
  }

  /** diff header「预览」按钮：退出改动模式并常规预览该文件（Q14 次级入口）。 */
  private async _openNormalPreview() {
    if (!this._modes.diffPath) return;
    const path = this._modes.diffPath;
    this._modes.changesMode = false;
    this._modes.diffPath = "";
    this._modes.diffResp = null;
    this._modes.diffError = null;
    await this._previewPathWithDirtyCheck(path);
  }

  private _renderPreviewPane(opts: { mobile?: boolean } = {}) {
    if (this._previewError) {
      return this._renderPreviewErrorHint(opts.mobile ?? false);
    }
    if (!this._previewPath) {
      return html`<div class="preview-placeholder">点击文件预览</div>`;
    }
    // PST 物理文件：分页邮件列表（点击行进派生邮件预览）
    if (isPstFilePath(this._previewPath)) {
      return html`<pst-email-list
        .pstPath=${this._previewPath}
        ?showBack=${opts.mobile ?? false}
        @open-email=${this._onOpenPstEmail}
        @back=${() => this._goBack()}
      ></pst-email-list>`;
    }
    return html`<preview-pane
      ?mobile=${opts.mobile ?? false}
      ?enableReparse=${true}
      ?rememberScroll=${true}
      path=${this._previewPath}
      language=${this._previewLanguage}
      content=${this._previewContent}
      ?writable=${this._previewWritable}
      .sizeBytes=${this._previewSizeBytes}
      .pages=${this._previewPages}
      .pageStarts=${this._previewPageStarts}
      .attachments=${this._previewAttachments}
      .tokens=${this._previewTokens}
      ?showBack=${isPstEmailPath(this._previewPath)}
      backLabel="邮件列表"
      @dirty-change=${this._onPreviewDirty}
      @saved=${this._onPreviewSaved}
      @save-failed=${this._onPreviewSaveFailed}
      @download-success=${this._onPreviewDownloadSuccess}
      @path-copied=${this._onPathCopied}
      @copy-failed=${this._onPreviewCopyFailed}
      @download-failed=${this._onPreviewDownloadFailed}
      @bookmark-added=${this._onBookmarkAdded}
      @bookmark-duplicate=${this._onBookmarkDuplicate}
      @bookmark-full=${this._onBookmarkFull}
      @reparse=${this._onReparse}
      @back=${this._onPreviewBack}
    ></preview-pane>`;
  }

  /** preview-pane「重新解析」按钮 → 打开 reparse-dialog。 */
  private _onReparse = (e: CustomEvent<{ path: string }>) => {
    this._reparsePath = e.detail.path;
    this._dialog = "reparse";
  };

  /** reparse-dialog 解析成功 → 关 dialog + toast + 重载预览。 */
  private _onReparseDone = () => {
    this._dialog = null;
    this._showToast("已重新解析");
    void this._reloadPreview();
  };

  /** 预览区返回：PST 派生邮件 → 回到该 PST 的邮件列表；其余走原导航。 */
  private _onPreviewBack = async () => {
    if (isPstEmailPath(this._previewPath)) {
      await this._previewPathWithDirtyCheck(this._previewPath.split("#")[0]);
      return;
    }
    this._goBack();
  };

  private get _searchBoxState() {
    // ADR-0049：外部浏览时禁用文件名搜索（数据源是 workdir 索引，与
    // 「搜眼前目录」的用户预期错位）；回 workdir 自动恢复
    if (isOutsideWorkdir(store.getState().files.currentDir)) {
      return { disabled: true, placeholder: "搜索仅覆盖工作目录" };
    }
    return { disabled: false, placeholder: "按文件名搜索…" };
  }

  private get _isFilenameSearchActive(): boolean {
    return store.getState().files.filenameSearch.isActive;
  }

  private _onFilenameSearch = (e: CustomEvent<{ query: string }>) => {
    const query = e.detail.query;
    if (query.trim() === "") {
      actions.clearFilenameSearch();
      return;
    }
    // 服务端化搜索（2026-10-25）：LIKE 下推到 SQL，替代旧「全量拉取本地
    // filter」（285k 库 79MB/16s → ~0.5s 几 KB）。防抖 200ms 收敛连续按键。
    window.clearTimeout(this._searchDebounce);
    this._lastSearchQuery = query;
    this._searchDebounce = window.setTimeout(async () => {
      try {
        const { results, total } = await searchFilenames(query);
        // 迟到响应守卫：期间用户已改词（或清空）则丢弃本次结果
        if (this._lastSearchQuery !== query) return;
        actions.setFilenameSearchQuery({ query, results, totalMatches: total });
        if (results[0]) {
          void this._previewPathWithDirtyCheck(results[0].path);
        }
      } catch {
        /* 搜索失败静默：保留旧结果，不打断浏览 */
      }
    }, 200);
  };

  private _onFilenameClear = () => {
    window.clearTimeout(this._searchDebounce);
    this._lastSearchQuery = "";
    actions.clearFilenameSearch();
  };

  private _onFilenameResultActivated = async (e: CustomEvent<{ path: string }>) => {
    await this._previewPathWithDirtyCheck(e.detail.path);
    if (this._isMobile) {
      actions.setMobilePane("detail");
    }
  };

  private _cancelDialog = () => {
    this._dialog = null;
  };

  render() {
    return html`
      ${this._isMobile ? this._renderMobile() : this._renderDesktop()}
      ${this._renderDialogs()}
      <drop-zone .targetDir=${this._state.currentDir} @drop-files=${this._onDropFiles}></drop-zone>
      <download-overlay ?open=${this._downloading} label="下载中…"></download-overlay>
      ${this._workdirDialogOpen
        ? html`<workdir-switch-dialog
            open
            .currentWorkdir=${store.getState().status?.workdir ?? ""}
            .prefillPath=${this._workdirTarget}
            @close=${this._closeWorkdirDialog}
            @swap-start=${this._onSwapStart}
          ></workdir-switch-dialog>`
        : ""}
      ${this._uploading
        ? html`<div class="upload-overlay" role="status" aria-live="polite">
            <c-spinner size="40" border="4"></c-spinner>
            <div class="label">上传中…</div>
          </div>`
        : ""}
      ${this._toast
        ? html`<div class="toast" @click=${() => this._toast = null}>${this._toast}</div>`
        : ""}
    `;
  }

  /** workdir 切换请求已发出（ADR-0049 files 页入口）：转发 app 层遮罩
   *  事件（与 app-bar._onSwapStart 同协议）。 */
  private _onSwapStart = (e: Event) => {
    const target = (e as CustomEvent).detail?.target ?? "";
    window.dispatchEvent(new CustomEvent("cortex:workdir-swap-start", {
      detail: { target },
    }));
  };

  /** 桌面布局 grid 轨道 CSS 变量：preview 无恢复值（null）时输出 1fr/2fr
   *  比例轨道（file-list:preview = 1:2），有恢复值（拖动落盘）输出固定 px。 */
  private _paneWidthStyle(): string {
    const parts = [`--tree-pane-width: ${this._treePaneWidth}px`];
    if (this._previewPaneWidth === null) {
      parts.push("--file-pane-flex: 1fr", "--preview-pane-flex: 2fr");
    } else {
      parts.push(`--preview-pane-width: ${this._previewPaneWidth}px`);
    }
    return parts.join("; ");
  }

  private _renderDesktop() {
    const { disabled: searchDisabled, placeholder: searchPlaceholder } = this._searchBoxState;
    return html`
      <div
        class="desktop-layout"
        style="${this._paneWidthStyle()}"
      >
        <aside class="tree-pane">
          <file-search-box
            .value=${store.getState().files.filenameSearch.query}
            ?disabled=${searchDisabled}
            .placeholder=${searchPlaceholder}
            @search=${this._onFilenameSearch}
            @clear=${this._onFilenameClear}
          ></file-search-box>
          <file-tree></file-tree>
        </aside>
        <div
          class="splitter"
          role="separator"
          aria-orientation="vertical"
          aria-label="调整文件树栏宽度"
          @mousedown=${this._onTreeSplitterMouseDown}
        ></div>
        ${this._isFilenameSearchActive
          ? html`<file-search-results
              @activated=${this._onFilenameResultActivated}
              @clear=${this._onFilenameClear}
            ></file-search-results>`
          : this._modes.deepReadMode
            ? html`<deep-read-list
                @activated=${(e: CustomEvent<{ book: BookSkillItem }>) => this._modes.emitBookActivated(e.detail.book)}
                @delete=${(e: CustomEvent<{ book: BookSkillItem }>) => { this._modes.deleteBook = e.detail.book; }}
                @exit=${() => this._modes.toggleDeepReadMode()}
              ></deep-read-list>`
            : this._modes.changesMode
            ? html`<git-changes-list
                .activePath=${this._modes.diffPath}
                @activated=${this._onChangeActivated}
                @exit=${() => this._modes.toggleChangesMode()}
              ></git-changes-list>`
            : html`<file-list
                .activePath=${this._previewPath}
                .uploading=${this._uploading}
                .gitChangesAvailable=${this._modes.isGitRoot === true}
                .changesMode=${this._modes.changesMode}
                .deepReadAvailable=${this._modes.hasBooks === true}
                .deepReadMode=${this._modes.deepReadMode}
                .homeDir=${this._homeDir}
                @action=${this._onAction}
                @activated=${this._onFileListActivated}
                @go-dir=${this._onGoDir}
                @set-workdir=${this._onSetWorkdir}
              ></file-list>`}
        <div
          class="splitter"
          role="separator"
          aria-orientation="vertical"
          aria-label="调整预览栏宽度"
          @mousedown=${this._onPreviewSplitterMouseDown}
        ></div>
        <div class="preview-col">${this._modes.changesMode ? this._renderDiffPane(false) : this._renderPreviewPane()}</div>
      </div>
    `;
  }

  private _renderMobile() {
    const pane = this._state.mobilePane;
    const searchState = this._searchBoxState;
    return html`
      <div class="mobile-layout">
        ${pane === "list"
          ? html`
              <file-search-box
                .value=${store.getState().files.filenameSearch.query}
                ?disabled=${searchState.disabled}
                .placeholder=${searchState.placeholder}
                @search=${this._onFilenameSearch}
                @clear=${this._onFilenameClear}
              ></file-search-box>
              ${this._isFilenameSearchActive
                ? html`<file-search-results
                    @activated=${this._onFilenameResultActivated}
                    @clear=${this._onFilenameClear}
                  ></file-search-results>`
                  : this._modes.deepReadMode
                  ? html`<deep-read-list
                      @activated=${(e: CustomEvent<{ book: BookSkillItem }>) => this._modes.emitBookActivated(e.detail.book)}
                      @delete=${(e: CustomEvent<{ book: BookSkillItem }>) => { this._modes.deleteBook = e.detail.book; }}
                      @exit=${() => this._modes.toggleDeepReadMode()}
                    ></deep-read-list>`
                  : this._modes.changesMode
                  ? html`<git-changes-list
                      .activePath=${this._modes.diffPath}
                      @activated=${this._onChangeActivated}
                      @exit=${() => this._modes.toggleChangesMode()}
                    ></git-changes-list>`
                  : html`<file-list
                      .activePath=${this._previewPath}
                      .uploading=${this._uploading}
                      .gitChangesAvailable=${this._modes.isGitRoot === true}
                      .changesMode=${this._modes.changesMode}
                      .deepReadAvailable=${this._modes.hasBooks === true}
                      .deepReadMode=${this._modes.deepReadMode}
                      .homeDir=${this._homeDir}
                      ?mobile=${true}
                      @action=${this._onAction}
                      @activated=${this._onFileListActivated}
                      @go-dir=${this._onGoDir}
                      @set-workdir=${this._onSetWorkdir}
                      @back=${() => this._goBack()}
                    ></file-list>`}
            `
          : ""}
        ${pane === "detail"
          ? html`<div class="mobile-preview" data-ptr-off>${this._modes.changesMode ? this._renderDiffPane(true) : this._renderPreviewPane({ mobile: true })}</div>`
          : ""}
      </div>
    `;
  }

  private _renderDialogs() {
    if (this._dialog === "mkdir") {
      return html`<c-dialog ?open=${true} minWidth="360" @cancel=${this._cancelDialog}>
        <mkdir-dialog
          @submit=${this._onMkdirSubmit}
          @cancel=${this._cancelDialog}
        ></mkdir-dialog>
      </c-dialog>`;
    }
    if (this._dialog === "new-file") {
      return html`<c-dialog ?open=${true} minWidth="360" @cancel=${this._cancelDialog}>
        <new-file-dialog
          @submit=${this._onNewFileSubmit}
          @cancel=${this._cancelDialog}
        ></new-file-dialog>
      </c-dialog>`;
    }
    if (this._dialog === "rename") {
      const sel = this._state.selectedPaths[0] || "";
      const name = sel.split("/").pop() || "";
      return html`<c-dialog ?open=${true} minWidth="360" @cancel=${this._cancelDialog}>
        <rename-dialog
          .currentName=${name}
          @submit=${this._onRenameSubmit}
          @cancel=${this._cancelDialog}
        ></rename-dialog>
      </c-dialog>`;
    }
    if (this._dialog === "move") {
      return html`<c-dialog ?open=${true} minWidth="360" @cancel=${this._cancelDialog}>
        <move-dialog
          @submit=${this._onMoveSubmit}
          @cancel=${this._cancelDialog}
        ></move-dialog>
      </c-dialog>`;
    }
    if (this._dialog === "delete") {
      return html`<c-dialog ?open=${true} minWidth="360" @cancel=${this._cancelDialog}>
        <delete-dialog
          @submit=${this._onDeleteSubmit}
          @cancel=${this._cancelDialog}
        ></delete-dialog>
      </c-dialog>`;
    }
    if (this._dialog === "reparse") {
      return html`<c-dialog ?open=${true} minWidth="360" @cancel=${this._cancelDialog}>
        <reparse-dialog
          .path=${this._reparsePath}
          @done=${this._onReparseDone}
          @cancel=${this._cancelDialog}
        ></reparse-dialog>
      </c-dialog>`;
    }
    if (this._dialog === "extract") {
      const name = this._extractPath.split("/").pop() || this._extractPath;
      return html`<c-dialog ?open=${true} minWidth="360" @cancel=${this._onExtractCancel}>
        <archive-extract-dialog
          .path=${this._extractPath}
          .name=${name}
          @done=${this._onExtractDone}
          @cancel=${this._onExtractCancel}
        ></archive-extract-dialog>
      </c-dialog>`;
    }
    if (this._dialog === "skill-toolbox") {
      return html`<c-dialog ?open=${true} minWidth="360" @cancel=${this._cancelDialog}>
        <skill-toolbox-dialog
          .skills=${this._toolboxSkills}
          .error=${this._toolboxSkillsError}
          @pick=${this._onSkillPick}
          @cancel=${this._cancelDialog}
        ></skill-toolbox-dialog>
      </c-dialog>`;
    }
    if (this._dialog === "skill-run") {
      return html`<c-dialog ?open=${true} minWidth="360" @cancel=${this._cancelDialog}>
        <skill-run-dialog
          .skill=${this._pickedSkill}
          .filePaths=${this._pickedSkill ? this._pathsForSkill(this._pickedSkill) : []}
          @submit=${this._onSkillRunSubmit}
          @cancel=${this._cancelDialog}
        ></skill-run-dialog>
      </c-dialog>`;
    }
    if (this._modes.deleteBook) {
      // 深读技能删除确认（ADR-0041：真删，源书文件不动，可随时重新生成）
      const b = this._modes.deleteBook;
      return html`<c-dialog ?open=${true} @cancel=${() => { this._modes.deleteBook = null; }}>
        <div class="confirm-dialog">
          <h3>删除深读技能</h3>
          <p>将删除「${b.title}」的深读技能（技能目录真删，不可恢复）。源文件不受影响，可随时用 /deep-read 重新生成。</p>
          <div class="confirm-actions">
            <button class="plain" @click=${() => { this._modes.deleteBook = null; }}>取消</button>
            <button class="danger" @click=${() => void this._onBookDeleteConfirm()}>删除</button>
          </div>
        </div>
      </c-dialog>`;
    }
    return html``;
  }
}

declare global {
  interface HTMLElementTagNameMap { "files-view": FilesView; }
}
