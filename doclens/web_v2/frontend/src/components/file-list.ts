import { LitElement, html, css } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { store, actions } from "../state/store";
import {
  breadcrumbSegments,
  DRIVES_SENTINEL,
  isDrivesLayer,
  isOutsideWorkdir,
  parentBrowsePath,
  parentOfBrowseRoot,
} from "../utils/browse-path";
import { sortFileEntries, type FileSortKey } from "../utils/file-sort";
import { isArchiveName } from "../api/files";
import { emptyStateStyles } from "../styles/empty-state-styles";
import { formStyles } from "../styles/form-styles";
import "./file-row";
import "./spinner";

const DEFAULT_COL_WIDTHS = [28, 28, 240, 80, 140] as const;
const COL_MINS = [20, 20, 80, 50, 80];
const COL_MAXS = [60, 60, 800, 200, 300];
const COL_COUNT = DEFAULT_COL_WIDTHS.length;
const COL_WIDTHS_KEY = "cortex.files.colWidths";

@customElement("file-list")
export class FileList extends LitElement {
  static styles = [emptyStateStyles, formStyles, css`
    :host {
      display: flex; flex-direction: column; flex: 1; min-height: 0; min-width: 0;
      background: var(--cortex-surface);
      overflow: hidden;
    }
    .breadcrumb {
      display: flex; align-items: center; gap: var(--cortex-space-2);
      padding: var(--cortex-space-2) var(--cortex-space-4);
      background: var(--cortex-surface);
      color: var(--cortex-text-muted);
      font-size: var(--cortex-fs-sm);
      border-bottom: 1px solid var(--cortex-border-muted);
      flex-shrink: 0;
    }
    .breadcrumb .crumb-trail {
      flex: 1; min-width: 0; overflow: hidden; white-space: nowrap;
      font-family: var(--cortex-font-mono); font-size: var(--cortex-fs-sm);
    }
    .crumb {
      border: none; background: none; cursor: pointer;
      color: var(--cortex-text-muted);
      font: inherit; font-family: inherit;
      padding: 0 var(--cortex-space-1);
      border-radius: var(--cortex-radius-sm);
    }
    .crumb:hover { background: var(--cortex-surface-muted); color: var(--cortex-text); }
    .crumb-current { color: var(--cortex-text); padding: 0 var(--cortex-space-1); }
    .crumb-sep { color: var(--cortex-text-subtle); margin: 0 2px; }
    .up-btn {
      padding: 2px 8px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-size: var(--cortex-fs-sm);
      border: 1px solid var(--cortex-border);
      background: var(--cortex-surface);
      color: var(--cortex-text);
      cursor: pointer;
      border-radius: var(--cortex-radius-pill);
      line-height: 1.4;
    }
    .up-btn:hover:not(:disabled) { background: var(--cortex-surface-muted); }
    .up-btn:disabled { opacity: 0.4; cursor: not-allowed; }
    /* 「设为工作目录」（ADR-0049）：面包屑行尾，primary 语义弱化版 */
    .set-workdir-btn {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 2px 10px;
      font-size: var(--cortex-fs-xs);
      border: 1px solid var(--cortex-primary);
      background: var(--cortex-surface);
      color: var(--cortex-primary);
      cursor: pointer;
      border-radius: var(--cortex-radius-pill);
      white-space: nowrap;
      flex-shrink: 0;
      transition: background 0.15s, color 0.15s;
    }
    .set-workdir-btn:hover {
      background: var(--cortex-primary-soft);
    }
    /* 外部浏览只读徽标（ADR-0049） */
    .readonly-hint {
      display: inline-flex;
      align-items: center;
      padding: 2px 10px;
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-subtle);
      border: 1px dashed var(--cortex-border);
      border-radius: var(--cortex-radius-pill);
      white-space: nowrap;
    }
    .toolbar {
      display: flex; gap: var(--cortex-space-2);
      padding: var(--cortex-space-2) var(--cortex-space-4);
      background: var(--cortex-surface);
      border-bottom: 1px solid var(--cortex-border-muted);
      flex-shrink: 0;
      flex-wrap: wrap;
    }
    .toolbar button {
      position: relative;
      padding: 6px 8px;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: var(--cortex-fs-sm);
      border: 1px solid var(--cortex-border);
      background: var(--cortex-surface);
      color: var(--cortex-text);
      cursor: pointer;
      border-radius: var(--cortex-radius-pill);
    }
    .toolbar button:hover:not(:disabled) {
      background: var(--cortex-surface-muted);
      border-color: var(--cortex-text-subtle);
    }
    .toolbar button:disabled { opacity: 0.4; cursor: not-allowed; }
    /* 上传中：图标换成旋转圆环动画（"上传中"感知，无进度通道的补偿 UX）；
       c-spinner 宽度锚定 1em（原图标宽度），避免替换时按钮抖动 */
    .toolbar button.uploading { opacity: 1; }
    .toolbar button.uploading doclens-icon { display: none; }
    .toolbar button.uploading c-spinner { width: 1em; }
    .toolbar button.danger { color: var(--cortex-danger); }
    .toolbar button.danger:hover:not(:disabled) {
      background: rgba(220, 38, 38, 0.06);
      border-color: var(--cortex-danger);
    }
    /* 桌面省空间：按钮只显图标，文字在 hover 时以 tooltip 浮现（上方，
       覆盖面包屑区域，z-index 保证在上），不撑宽按钮、无布局抖动 */
    .toolbar button .btn-label {
      display: none;
    }
    .toolbar button:hover:not(:disabled) .btn-label {
      display: block;
      position: absolute;
      bottom: calc(100% + 5px);
      left: 50%;
      transform: translateX(-50%);
      white-space: nowrap;
      background: var(--cortex-text);
      color: var(--cortex-surface);
      font-size: var(--cortex-fs-xs);
      line-height: 1.4;
      padding: 2px 10px;
      border-radius: var(--cortex-radius-pill);
      z-index: var(--cortex-z-raised);
      pointer-events: none;
    }
    .mobile-header {
      display: flex;
      align-items: center;
      gap: var(--cortex-space-2);
      padding: 8px 10px;
      border-bottom: 1px solid var(--cortex-border);
      background: var(--cortex-surface);
      flex-shrink: 0;
      position: relative;
    }
    .mobile-header .mobile-back,
    .mobile-header .mobile-more {
      border: none;
      background: transparent;
      color: var(--cortex-text);
      cursor: pointer;
      font-size: 18px;
      line-height: 1;
      padding: 0;
      width: 36px;
      height: 36px;
      border-radius: 50%;
      display: inline-flex;
      align-items: center;
      justify-content: center;
    }
    .mobile-header .mobile-back:hover:not(:disabled),
    .mobile-header .mobile-more:hover {
      background: var(--cortex-surface-muted);
    }
    .mobile-header .mobile-back:disabled {
      opacity: 0.4;
      cursor: not-allowed;
    }
    .mobile-header .mobile-crumbs {
      flex: 1;
      min-width: 0;
      font-family: var(--cortex-font-mono);
      font-size: var(--cortex-fs-sm);
      overflow-x: auto;
      white-space: nowrap;
    }
    .mobile-header .mobile-menu {
      position: absolute;
      top: 100%;
      right: var(--cortex-space-2);
      min-width: 160px;
      background: var(--cortex-surface);
      border: 1px solid var(--cortex-border);
      border-radius: var(--cortex-radius-md);
      box-shadow: var(--cortex-shadow-lg);
      z-index: var(--cortex-z-raised);
      padding: 4px 0;
    }
    .mobile-header .mobile-menu button {
      display: flex;
      align-items: center;
      gap: 8px;
      width: 100%;
      text-align: left;
      border: none;
      background: transparent;
      color: var(--cortex-text);
      font-family: inherit;
      font-size: var(--cortex-fs-sm);
      padding: 10px 14px;
      cursor: pointer;
    }
    .mobile-header .mobile-menu button:hover:not(:disabled) {
      background: var(--cortex-surface-muted);
    }
    .mobile-header .mobile-menu button:disabled {
      opacity: 0.4;
      cursor: not-allowed;
    }
    /* 上传中：菜单项图标换旋转圆环 + 文案（移动端主路径，App 内上传入口） */
    .mobile-header .mobile-menu button.uploading { opacity: 1; }
    .mobile-header .mobile-menu button.uploading doclens-icon { display: none; }
    .mobile-header .mobile-menu button.danger { color: var(--cortex-danger); }
    .header-row {
      display: grid;
      grid-template-columns:
        var(--col-1, 28px)
        var(--col-2, 28px)
        var(--col-3, 240px)
        var(--col-4, 80px)
        var(--col-5, 140px);
      gap: var(--cortex-space-2);
      padding: 6px var(--cortex-space-3);
      background: var(--cortex-surface-muted);
      font-size: var(--cortex-fs-xs);
      font-weight: 500;
      color: var(--cortex-text-muted);
      border-bottom: 1px solid var(--cortex-border);
      flex-shrink: 0;
    }
    @media (max-width: 1023px) {
      .col-resize { display: none !important; }
    }
    /* 移动端（mobile 模式）：名称列 min(100%, 420px)——普通手机占满整屏宽，
       折叠屏展开（>420px 剩余空间）时封顶 420px，大小/修改列直接进入屏内
       无需横滚。minmax(100%,1fr) 的问题：折叠屏上名称列过宽，屏外没有内容
       可滑。表头与行区横滚同步：@scroll 处理器把 .rows 的 scrollLeft 写到
       .header-row 的 scrollLeft（表头 touch-action:none 禁手势防抢滚动，
       且 pointer-events 不裁剪——不能用 transform 同步：transform 连裁剪
       窗口一起平移，滑出部分的列头点击失效）。右缘渐隐提示屏外还有列
       （滑到最右摘除）。 */
    @media (max-width: 1023px) {
      .header-row {
        /* 与 file-row .row 完全一致——窄屏档用 --cortex-files-name-col
           （file-list willUpdate 按 100vw-200px 注入 px 值）。不用百分比：
           行侧 100% 在 max-content 行宽下循环解析，表头 374px vs 行 420px
           的 46px 错位事故（2026-11-14）就是这类解析差异。 */
        grid-template-columns: 24px 20px var(--cortex-files-name-col, 420px) 67px 100px;
        gap: var(--cortex-space-1);
        padding: 6px var(--cortex-space-2);
        /* 同步行区滚动：scrollLeft 由 @scroll 处理器写入；
           touch-action:none 禁掉表头自身的手势滚动（手指只在行区滑） */
        overflow-x: hidden;
        touch-action: none;
        scrollbar-width: none;
      }
      .rows {
        overflow-x: auto;
        /* 列吸附：松手吸附到行首(0)或行尾(=修改列右缘)——滑一半时部分
           露出的列文字偏在屏幕一侧，看起来像右对齐；吸附后列要么完整
           可见要么不见，消除错觉。mandatory：proximity 对中间位置不强拉。
           shadow DOM 内列格不能做外层 scroller 的 snap 目标，用行 host 的
           start/end 两点对齐。 */
        scroll-snap-type: x mandatory;
      }
      .rows > file-row { scroll-snap-align: end; }
      /* 右缘渐隐：暗示屏外还有大小/修改列（滑到最右由 scroll-end class 摘除） */
      .rows {
        background:
          linear-gradient(to left, var(--cortex-surface), transparent 24px)
            right/24px 100% no-repeat local,
          linear-gradient(to left, var(--cortex-border-muted), transparent 1px)
            right/1px 100% no-repeat scroll;
      }
      .rows.scroll-end {
        background: none;
      }
    }
    .header-row > span { position: relative; }
    .col-resize {
      position: absolute;
      top: 0;
      right: -4px;
      width: 8px;
      height: 100%;
      cursor: col-resize;
      z-index: var(--cortex-z-base);
      user-select: none;
      background: transparent;
    }
    .col-resize::before {
      content: "";
      position: absolute;
      top: 0;
      left: 50%;
      transform: translateX(-50%);
      width: 1px;
      /* 2026-08-17 决议：竖线不再 100vh 贯穿整个列表（会从模态 dialog 旁
         穿出、列表区视觉突兀），仅表头行高内可见作列分隔指示；
         pointer-events:none 让视觉线不拦截行点击（拖动热区仍是 col-resize 主体） */
      height: 100%;
      background: var(--cortex-border-muted);
      transition: background 0.15s;
      pointer-events: none;
    }
    .col-resize:hover::before,
    .col-resize:active::before {
      background: var(--cortex-text-muted);
    }
    .select-all { display: flex; align-items: center; justify-content: center; }
    .header-row .cell-size,
    .header-row .cell-time,
    .header-row .cell-type {
      text-align: center;
      color: var(--cortex-text-muted);
      font-size: var(--cortex-fs-xs);
    }
    /* 可排序列头：点击切换排序键/方向 */
    /* 可排序列头：点击切换排序键/方向 */
    .header-row .sortable {
      cursor: pointer;
      user-select: none;
      display: inline-flex;
      align-items: center;
      gap: 4px;
      border-radius: var(--cortex-radius-sm);
    }
    .header-row .sortable:hover { color: var(--cortex-text); }
    .header-row .sortable:focus-visible {
      outline: 1px solid var(--cortex-primary);
      outline-offset: 1px;
    }
    .header-row .sortable.sorted { color: var(--cortex-primary); }
    /* 居中列（大小/修改）：inline-flex 需显式 justify 才居中 */
    .header-row .sortable.cell-size,
    .header-row .sortable.cell-time { justify-content: center; }
    .sort-arrow {
      font-size: 0.75em;
      line-height: 1;
      min-width: 0.75em;
    }
    /* 箭头用 CSS content 渲染——列头 DOM 文本保持纯标签（表头文本契约） */
    .sort-arrow::before { content: attr(data-arrow); }
    .rows { flex: 1; overflow-y: auto; }
  `];;

  private _unsubscribe?: () => void;

  /** 当前预览/焦点文件路径 —— 该行会加 active 高亮（区别于 checkbox 多选） */
  @property() activePath = "";

  /** 移动端启用顶部 bar（返回 / 路径 / more 下拉）。 */
  @property({ type: Boolean }) mobile = false;

  /** 上传进行中（App 内 jsbridge 通道）——禁用上传入口防重复触发 */
  @property({ type: Boolean }) uploading = false;

  /** 「改动」入口可用（知识库为 git 根；由 files-view 探测后传入，Q6 决议）。 */
  @property({ type: Boolean }) gitChangesAvailable = false;

  /** 改动模式激活中（按钮高亮反馈）。 */
  @property({ type: Boolean }) changesMode = false;

  /** 「深读」入口可用（存在 _bookskill_ 深读技能；由 files-view 探测后传入，ADR-0041）。 */
  @property({ type: Boolean }) deepReadAvailable = false;

  /** 深读模式激活中（按钮高亮反馈）。 */
  @property({ type: Boolean }) deepReadMode = false;

  /** 家目录绝对路径（ADR-0049 快速跳转；空 = 未取到，隐藏按钮）。 */
  @property() homeDir = "";

  /** 各列宽度（px），通过 --col-N CSS var 注入到 host，file-row 经继承读取 */
  @state() private _colWidths: number[] = [...DEFAULT_COL_WIDTHS];
  @state() private _showMobileMenu = false;

  connectedCallback() {
    super.connectedCallback();
    this._unsubscribe = store.subscribe(() => this.requestUpdate());
    this._loadColWidths();
    // 点击 outside 关闭 more 下拉
    document.addEventListener("click", this._onDocClick, true);
  }
  disconnectedCallback() {
    this._unsubscribe?.();
    document.removeEventListener("click", this._onDocClick, true);
    super.disconnectedCallback();
  }

  willUpdate(): void {
    // 把列宽注入到 :host 的 CSS 变量，子树（含 file-row 的 shadow DOM）继承读取
    // 移动端（mobile 模式）：跳过桌面列宽注入，改注入 --cortex-files-name-col。
    // ≤430px 视口：名称列固定为「可见区实际宽度」= 100vw − 243px（左侧
    // checkbox24+icon20+gaps16+padding16 = 76，右侧屏外大小67+修改100+gaps16
    // = 183，合计 259；再减 gap 已计入）→ 名称列右缘正好贴屏右缘，名称在
    // 屏内完整换行；大小/修改列整体滑出屏外，右滑露出。
    // 430~1023px（折叠屏档）：420px 固定。
    // px 值而非 vw/calc：行侧 max-content 行宽会与百分比循环解析（46px 错位事故）
    if (this.mobile) {
      const vw = window.innerWidth;
      // 布局：padding 8*2 + checkbox24 + icon20 + gaps 4*4 + size67 + time100
      // 名称列贴屏右缘 = vw − 8 − 24 − 4 − 20 − 4 = vw − 60；此后 size/time
      // 共 4(gap)+67+4+100+8(padding) = 183px 全部滑出屏外
      const nameCol = vw <= 430 ? Math.max(120, vw - 60) : 420;
      this.style.setProperty("--cortex-files-name-col", `${nameCol}px`);
      return;
    }
    for (let i = 0; i < COL_COUNT; i++) {
      this.style.setProperty(`--col-${i + 1}`, `${this._colWidths[i]}px`);
    }
  }

  private _loadColWidths() {
    const saved = localStorage.getItem(COL_WIDTHS_KEY);
    if (!saved) return;
    try {
      const arr = JSON.parse(saved);
      if (
        Array.isArray(arr) &&
        arr.length === COL_COUNT &&
        arr.every((n) => typeof n === "number" && Number.isFinite(n))
      ) {
        this._colWidths = arr.map((n, i) =>
          Math.max(COL_MINS[i], Math.min(COL_MAXS[i], n)),
        );
      }
    } catch {
      /* 损坏的 localStorage 值，忽略 */
    }
  }

  /** 在第 idx（0-indexed）列右边缘按下鼠标 → 拖动调整该列宽度 */
  private _makeColResizeHandler = (idx: number) => (e: MouseEvent) => {
    e.preventDefault();
    e.stopPropagation();
    const startX = e.clientX;
    const startWidth = this._colWidths[idx];
    document.body.style.cursor = "col-resize";
    document.body.style.userSelect = "none";

    const onMove = (ev: MouseEvent) => {
      const dx = ev.clientX - startX;
      const w = Math.max(
        COL_MINS[idx],
        Math.min(COL_MAXS[idx], startWidth + dx),
      );
      const next = [...this._colWidths];
      next[idx] = w;
      this._colWidths = next;
    };
    const onUp = () => {
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
      localStorage.setItem(COL_WIDTHS_KEY, JSON.stringify(this._colWidths));
    };
    document.addEventListener("mousemove", onMove);
    document.addEventListener("mouseup", onUp);
  };

  private _action(name: string) {
    this.dispatchEvent(new CustomEvent("action", {
      detail: { name },
      bubbles: true, composed: true,
    }));
  }

  private _onRowChecked(e: CustomEvent<{ path: string; ctrl: boolean; shift: boolean }>) {
    // 默认 checkbox 单击 = toggle（累积多选）；shift 保留范围选择语义
    const { path, shift } = e.detail;
    actions.selectEntry(path, { ctrl: !shift, shift });
  }

  private _onSelectAll(e: Event) {
    const cb = e.target as HTMLInputElement;
    const { currentDir, treeCache, selectedPaths } = store.getState().files;
    const entries = treeCache[currentDir] || [];
    if (cb.checked) {
      const all = entries.map(en => en.path);
      const merged = Array.from(new Set([...selectedPaths, ...all]));
      actions.setFilesState({ selectedPaths: merged });
    } else {
      const inDir = new Set(entries.map(en => en.path));
      actions.setFilesState({
        selectedPaths: selectedPaths.filter(p => !inDir.has(p)),
      });
    }
  }

  private _goUp() {
    const { currentDir } = store.getState().files;
    // ADR-0049：workdir 根的上溯 = 跨入绝对路径世界（workdir 父目录）；
    // 盘符根之上 = 「此电脑」层；再上无可上溯。目标目录统一经 go-dir
    // 事件交宿主加载——外部目录不在下钻逐级 ensureLoaded 的缓存保证内
    // （首版只 selectDir 漏加载，表现为「上溯后目录为空」）。
    if (currentDir === "") {
      const parent = parentOfBrowseRoot(store.getState().status?.workdir);
      if (parent) this._goDir(parent);
      return;
    }
    const parent = parentBrowsePath(currentDir);
    if (parent !== null) this._goDir(parent);
  }

  /** 统一导航出口（上溯按钮 + 面包屑分段共用）：go-dir 事件交宿主
   *  selectDir + ensureLoaded——外部目录/此电脑层不在下钻逐级
   *  ensureLoaded 的缓存保证内，必须走事件驱动加载。 */
  private _goDir(path: string) {
    if (path === store.getState().files.currentDir) return;
    this.dispatchEvent(new CustomEvent("go-dir", {
      detail: { path },
      bubbles: true, composed: true,
    }));
  }

  /** currentDir 拆成可导航分段：[{label: "根目录", path: ""}, {label: "a", path: "a"}, ...]。
   *  与 files-view._dirPrefixChain 同构（不跨组件复用私有方法）。 */
  private _breadcrumbSegments(currentDir: string): { label: string; path: string }[] {
    return breadcrumbSegments(currentDir);
  }

  /** 「设为工作目录」（ADR-0049）：交宿主弹 workdir-switch 确认链路。 */
  private _onSetWorkdirClick() {
    const { currentDir } = store.getState().files;
    if (!currentDir) return;
    this.dispatchEvent(new CustomEvent("set-workdir", {
      detail: { path: currentDir },
      bubbles: true, composed: true,
    }));
  }

  /** 分段面包屑：非末段可点击按钮，末段（当前目录）为静态文本。桌面/移动端共用。 */
  private _renderBreadcrumbTrail(currentDir: string) {
    const segs = this._breadcrumbSegments(currentDir);
    return segs.map((seg, i) => {
      const node = i === segs.length - 1
        ? html`<span class="crumb-current">${seg.label}</span>`
        : html`<button
            class="crumb"
            type="button"
            title=${seg.path || "根目录"}
            @click=${() => this._goDir(seg.path)}
          >${seg.label}</button>`;
      return html`${i > 0 ? html`<span class="crumb-sep">›</span>` : null}${node}`;
    });
  }

  /** 移动端返回按钮（语义 = 返回上级目录，根目录禁用）。父组件监听 @back 自行导航。 */
  private _onMobileBackClick = () => {
    this._showMobileMenu = false;
    this.dispatchEvent(new CustomEvent("back", {
      bubbles: true,
      composed: true,
    }));
  };

  private _onMobileMoreClick = (e: Event) => {
    e.stopPropagation();
    this._showMobileMenu = !this._showMobileMenu;
  };

  private _onDocClick = (e: MouseEvent) => {
    if (!this._showMobileMenu) return;
    const path = e.composedPath();
    // 仅在点击 menu 自身或 more 按钮时不关闭；其它位置（含 shadow 内的
    // header-row、rows）一律关闭。原先 path.includes(this) 太宽。
    const menu = this.shadowRoot?.querySelector(".mobile-menu");
    const more = this.shadowRoot?.querySelector(".mobile-more");
    if (menu && path.includes(menu)) return;
    if (more && path.includes(more)) return;
    this._showMobileMenu = false;
  };

  private _onMenuItemClick = (name: string) => (e: Event) => {
    e.stopPropagation();
    this._showMobileMenu = false;
    this._action(name);
  };

  /** 下载菜单可用：单选 ∧ 非目录（桌面 toolbar 与移动菜单共用同一判定；
   *  entry 不在当前目录缓存（跨目录残留选中）时放行由后端 404 兜底）。 */
  private _canDownloadSelected(
    entries: Array<{ path: string; is_dir: boolean }>,
    selectedPaths: string[],
  ): boolean {
    if (selectedPaths.length !== 1) return false;
    const selEntry = entries.find(e => e.path === selectedPaths[0]);
    return selEntry?.is_dir !== true;
  }

  /** 单选且文件名是可解压压缩包（ADR-0137：解压是压缩包的一等操作）。 */
  private _canExtractSelected(
    entries: Array<{ path: string; is_dir: boolean; name: string }>,
    selectedPaths: string[],
  ): boolean {
    if (selectedPaths.length !== 1) return false;
    const selEntry = entries.find(e => e.path === selectedPaths[0]);
    return !!selEntry && selEntry.is_dir !== true && isArchiveName(selEntry.name);
  }

  /** mobile header 与桌面 render 共用的七项派生态（AP-33：原先两路径各自
   *  重复计算 readOnly/canRename/canDownload/canAct/canGoUp/breadcrumb/
   *  showSetWorkdir，注释自认「独立计算」——口径靠手工保持一致，已现漂移风险）。 */
  private get _toolbarState(): {
    readOnly: boolean;
    canRename: boolean;
    canAct: boolean;
    canGoUp: boolean;
    breadcrumb: string;
    showSetWorkdir: boolean;
  } {
    const { currentDir, selectedPaths } = store.getState().files;
    // ADR-0049 外部浏览态：写操作全禁用（只读浏览），下载/拷贝路径照常
    const readOnly = isOutsideWorkdir(currentDir) || isDrivesLayer(currentDir);
    // 上溯（ADR-0049）：workdir 根也可上溯（→workdir 父目录）；仅当
    // workdir 未知/是盘符根本身时置灰。外部链/此电脑层照常逐级上溯。
    const canGoUp = currentDir !== ""
      ? true
      : parentOfBrowseRoot(store.getState().status?.workdir) !== null;
    const breadcrumb = currentDir === DRIVES_SENTINEL ? "此电脑"
      : currentDir === "" ? "/"
      : isOutsideWorkdir(currentDir) ? `${currentDir}/`
      : `/${currentDir}/`;
    // 「设为工作目录」：真实目录且非 workdir 本身时显示（ADR-0049）
    const showSetWorkdir = currentDir !== "" && !isDrivesLayer(currentDir);
    return {
      readOnly,
      canRename: selectedPaths.length === 1 && !readOnly,
      canAct: selectedPaths.length >= 1 && !readOnly,
      canGoUp,
      breadcrumb,
      showSetWorkdir,
    };
  }

  private _renderMobileHeader() {
    const { currentDir, treeCache, selectedPaths } = store.getState().files;
    const { readOnly, canRename, canAct, canGoUp, breadcrumb, showSetWorkdir } = this._toolbarState;
    const canDownload = this._canDownloadSelected(
      treeCache[currentDir] || [], selectedPaths,
    );
    const canExtract = !readOnly && this._canExtractSelected(
      treeCache[currentDir] || [], selectedPaths,
    );

    return html`
      <div class="mobile-header">
        <button
          class="mobile-back"
          type="button"
          aria-label="返回上级目录"
          title="返回上级目录"
          ?disabled=${!canGoUp}
          @click=${this._onMobileBackClick}
        ><doclens-icon name="arrow-left"></doclens-icon></button>
        <nav class="mobile-crumbs" title=${breadcrumb}>${this._renderBreadcrumbTrail(currentDir)}</nav>
        <button
          class="mobile-more"
          type="button"
          aria-label="更多操作"
          @click=${this._onMobileMoreClick}
        ><doclens-icon name="more-horizontal"></doclens-icon></button>
        ${this._showMobileMenu
          ? html`
              <div class="mobile-menu" role="menu">
                <button
                  type="button"
                  role="menuitem"
                  data-action="goto-workdir"
                  ?disabled=${currentDir === ""}
                  @click=${this._onMenuItemClick("goto-workdir")}
                ><doclens-icon name="hard-drive"></doclens-icon>回到工作目录</button>
                ${this.homeDir && this.homeDir !== currentDir
                  ? html`<button
                      type="button"
                      role="menuitem"
                      data-action="goto-home"
                      @click=${this._onMenuItemClick("goto-home")}
                    ><doclens-icon name="home"></doclens-icon>家目录</button>`
                  : null}
                ${showSetWorkdir
                  ? html`<button
                      type="button"
                      role="menuitem"
                      data-action="set-workdir"
                      @click=${this._onMenuItemClick("set-workdir")}
                    ><doclens-icon name="home"></doclens-icon>设为工作目录</button>`
                  : null}
                ${!readOnly && this.gitChangesAvailable
                  ? html`<button
                      type="button"
                      role="menuitem"
                      data-action="git-changes"
                      @click=${this._onMenuItemClick("git-changes")}
                    ><doclens-icon name="git-fork"></doclens-icon>${this.changesMode ? "退出改动模式" : "未提交改动"}</button>`
                  : null}
                ${!readOnly && this.deepReadAvailable
                  ? html`<button
                      type="button"
                      role="menuitem"
                      data-action="deep-read"
                      @click=${this._onMenuItemClick("deep-read")}
                    ><doclens-icon name="book-open"></doclens-icon>${this.deepReadMode ? "退出深读书目" : "深读书目"}</button>`
                  : null}
                <button
                  type="button"
                  role="menuitem"
                  data-action="new-file"
                  ?disabled=${readOnly}
                  @click=${this._onMenuItemClick("new-file")}
                ><doclens-icon name="file-plus"></doclens-icon>新文件</button>
                <button
                  type="button"
                  role="menuitem"
                  data-action="mkdir"
                  ?disabled=${readOnly}
                  @click=${this._onMenuItemClick("mkdir")}
                ><doclens-icon name="folder-plus"></doclens-icon>新目录</button>
                <button
                  type="button"
                  role="menuitem"
                  data-action="upload"
                  class=${this.uploading ? "uploading" : ""}
                  ?disabled=${this.uploading || readOnly}
                  @click=${this._onMenuItemClick("upload")}
                >${this.uploading ? html`<c-spinner size="14"></c-spinner>上传中…` : html`<doclens-icon name="upload"></doclens-icon>上传`}</button>
                <button
                  type="button"
                  role="menuitem"
                  data-action="rename"
                  ?disabled=${!canRename}
                  @click=${this._onMenuItemClick("rename")}
                ><doclens-icon name="pencil"></doclens-icon>重命名</button>
                <button
                  type="button"
                  role="menuitem"
                  data-action="download"
                  ?disabled=${!canDownload}
                  @click=${this._onMenuItemClick("download")}
                ><doclens-icon name="download"></doclens-icon>下载</button>
                ${canExtract
                  ? html`<button
                      type="button"
                      role="menuitem"
                      data-action="extract"
                      @click=${this._onMenuItemClick("extract")}
                    ><doclens-icon name="archive"></doclens-icon>解压</button>`
                  : null}
                <button
                  type="button"
                  role="menuitem"
                  data-action="move"
                  ?disabled=${!canAct}
                  @click=${this._onMenuItemClick("move")}
                ><doclens-icon name="arrow-right"></doclens-icon>移动</button>
                <button
                  type="button"
                  role="menuitem"
                  data-action="skill-toolbox"
                  ?disabled=${!canAct}
                  @click=${this._onMenuItemClick("skill-toolbox")}
                ><doclens-icon name="sparkles"></doclens-icon>技能工具箱</button>
                <button
                  type="button"
                  role="menuitem"
                  data-action="copy-path"
                  ?disabled=${selectedPaths.length === 0}
                  @click=${this._onMenuItemClick("copy-path")}
                ><doclens-icon name="copy"></doclens-icon>拷贝路径</button>
                <button
                  type="button"
                  role="menuitem"
                  data-action="delete"
                  ?disabled=${!canAct}
                  class="danger"
                  @click=${this._onMenuItemClick("delete")}
                ><doclens-icon name="trash-2"></doclens-icon>删除</button>
              </div>
            `
          : null}
      </div>
    `;
  }

  /**
   * 移动端：行区横滚（手指左右滑露出大小/修改列）时，表头 scrollLeft
   * 跟随（表头 overflow-x:hidden 下写 scrollLeft 同样裁剪内容并平移
   * 可视窗口，但命中测试与裁剪一致——列头滑入屏内即可点）。
   * 滑到最右摘除右缘渐隐提示（scroll-end）。
   * 桌面端 .rows 无横滚，此处理器为空操作。
   */
  private _onRowsScroll = (e: Event) => {
    const rows = e.target as HTMLElement;
    const header = this.renderRoot.querySelector<HTMLElement>(".header-row");
    if (header) header.scrollLeft = rows.scrollLeft;
    rows.classList.toggle("scroll-end", rows.scrollLeft >= rows.scrollWidth - rows.clientWidth - 1);
  };

  /**
   * 可排序列头：点击切换排序键/方向，当前列显示 ▲/▼ 指示。
   * 列宽拖拽句柄（col-resize）与点击排序共存于同一单元格。
   */
  private _renderSortHeader(
    key: FileSortKey,
    label: string,
    colIdx: number,
    extraClass = "",
  ) {
    const { sortKey, sortDir } = store.getState().files;
    const active = sortKey === key;
    const arrow = active ? (sortDir === "asc" ? "▲" : "▼") : "";
    const title = active
      ? `${label}（当前排序：${sortDir === "asc" ? "升序" : "降序"}，点击切换）`
      : `${label}（点击按${label}排序）`;
    return html`<span
      class="sortable ${extraClass} ${active ? "sorted" : ""}"
      role="button"
      tabindex="0"
      title=${title}
      aria-sort=${active ? (sortDir === "asc" ? "ascending" : "descending") : "none"}
      @click=${() => actions.toggleFileSort(key)}
      @keydown=${(e: KeyboardEvent) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          actions.toggleFileSort(key);
        }
      }}
    >${label}<span class="sort-arrow" data-arrow=${arrow}></span><span
        class="col-resize"
        title="拖动调整列宽"
        @mousedown=${this._makeColResizeHandler(colIdx)}
      ></span></span>`;
  }

  render() {
    const { currentDir, treeCache, selectedPaths, listing, sortKey, sortDir } =
      store.getState().files;
    // 列头排序在前端做（后端 /files/list 固定按名称排序且刻意不对全目录
    // stat——见 api/files.py:318-333），排序域 = 已加载的当页条目。
    const rawEntries = treeCache[currentDir] || [];
    const entries = sortFileEntries(rawEntries, sortKey, sortDir);
    const sel = new Set(selectedPaths);
    // 七项派生：与 mobile header 同口径（AP-33 归一，注释/ADR 见 _toolbarState）
    const { readOnly, canRename, canAct, canGoUp, breadcrumb, showSetWorkdir } = this._toolbarState;
    const canDownload = this._canDownloadSelected(entries, selectedPaths);
    const canExtract = !readOnly && this._canExtractSelected(entries, selectedPaths);
    const allSelected = entries.length > 0 && entries.every(e => sel.has(e.path));
    // 加载中判定：请求进行中且当前目录尚未进 cache（首次进入/切换目录）——
    // 与「已加载但为空」区分，避免加载期间闪现误导性的「目录为空」
    const loading = listing && !(currentDir in treeCache);
    const emptyBlock = html`<div class="empty ${loading ? "loading" : ""}">${loading ? "加载中…" : "目录为空"}</div>`;
    const outside = isOutsideWorkdir(currentDir);

    if (this.mobile) {
      return html`
        ${this._renderMobileHeader()}
        ${entries.length === 0
          ? emptyBlock
          : html`<div class="header-row">
              <span class="select-all">
                <input
                  type="checkbox"
                  aria-label="全选当前目录"
                  .checked=${allSelected}
                  @click=${this._onSelectAll}
                />
              </span>
              <span></span>
              ${this._renderSortHeader("name", "名称", 2)}
              ${this._renderSortHeader("size", "大小", 3, "cell-size")}
              ${this._renderSortHeader("mtime", "修改", 4, "cell-time")}
            </div>`}
        <div class="rows" @scroll=${this._onRowsScroll}>
          ${entries.map(e => html`
            <file-row
              .entry=${e}
              .selected=${sel.has(e.path)}
              .active=${e.path === this.activePath}
              ?mobile=${true}
              @checked=${this._onRowChecked}
            ></file-row>`)}
        </div>
      `;
    }

    return html`
      <div class="breadcrumb">
        <button
          class="up-btn"
          title=${outside ? "返回上一级（可回到此电脑/盘符根）" : currentDir === "" ? "上溯到工作目录的上级（整机浏览）" : "返回上一级目录"}
          ?disabled=${!canGoUp}
          @click=${this._goUp}
        ><doclens-icon name="arrow-up"></doclens-icon></button>
        <button
          class="up-btn"
          title="回到工作目录根"
          ?disabled=${currentDir === ""}
          @click=${() => this._action("goto-workdir")}
        ><doclens-icon name="hard-drive"></doclens-icon></button>
        ${this.homeDir && this.homeDir !== currentDir
          ? html`<button
              class="up-btn"
              title="跳转到家目录"
              @click=${() => this._action("goto-home")}
            ><doclens-icon name="home"></doclens-icon></button>`
          : null}
        <nav class="crumb-trail" title=${breadcrumb}>${this._renderBreadcrumbTrail(currentDir)}</nav>
        ${showSetWorkdir
          ? html`<button
              class="set-workdir-btn"
              type="button"
              title="将当前目录设为工作目录（切换后会重建索引并刷新页面）"
              @click=${this._onSetWorkdirClick}
            ><doclens-icon name="home"></doclens-icon><span>设为工作目录</span></button>`
          : null}
      </div>
      <div class="toolbar">
        <button data-action="refresh" title="刷新当前目录（与移动端下拉刷新等效）" @click=${() => this._action("refresh")}><doclens-icon name="refresh-cw"></doclens-icon><span class="btn-label">刷新</span></button>
        ${!readOnly && this.gitChangesAvailable
          ? html`<button data-action="git-changes" class=${this.changesMode ? "active" : ""} title="未提交改动" @click=${() => this._action("git-changes")}><doclens-icon name="git-fork"></doclens-icon><span class="btn-label">改动</span></button>`
          : null}
        ${!readOnly && this.deepReadAvailable
          ? html`<button data-action="deep-read" class=${this.deepReadMode ? "active" : ""} title="深读书目（deep-read 生成的书籍技能）" @click=${() => this._action("deep-read")}><doclens-icon name="book-open"></doclens-icon><span class="btn-label">深读</span></button>`
          : null}
        ${readOnly
          ? html`<span class="readonly-hint" title="浏览工作目录外的目录为只读">只读浏览</span>`
          : null}
        <button data-action="new-file" title=${readOnly ? "工作目录外只读" : "在当前目录新建文本文件（如 笔记.md）"} ?disabled=${readOnly} @click=${() => this._action("new-file")}><doclens-icon name="file-plus"></doclens-icon><span class="btn-label">新文件</span></button>
        <button data-action="mkdir" title=${readOnly ? "工作目录外只读" : "新建目录"} ?disabled=${readOnly} @click=${() => this._action("mkdir")}><doclens-icon name="folder-plus"></doclens-icon><span class="btn-label">新目录</span></button>
        <button data-action="upload" class=${this.uploading ? "uploading" : ""} ?disabled=${this.uploading || readOnly} @click=${() => this._action("upload")}>${this.uploading ? html`<c-spinner size="12"></c-spinner><span class="btn-label">上传中</span>` : html`<doclens-icon name="upload"></doclens-icon><span class="btn-label">上传</span>`}</button>
        <button data-action="rename" ?disabled=${!canRename} @click=${() => this._action("rename")}><doclens-icon name="pencil"></doclens-icon><span class="btn-label">重命名</span></button>
        <button data-action="download" title="下载选中文件（单选）" ?disabled=${!canDownload} @click=${() => this._action("download")}><doclens-icon name="download"></doclens-icon><span class="btn-label">下载</span></button>
        ${canExtract
          ? html`<button data-action="extract" title="解压选中的压缩包到同名子目录" @click=${() => this._action("extract")}><doclens-icon name="archive"></doclens-icon><span class="btn-label">解压</span></button>`
          : ""}
        <button data-action="move" ?disabled=${!canAct} @click=${() => this._action("move")}><doclens-icon name="arrow-right"></doclens-icon><span class="btn-label">移动</span></button>
        <button data-action="copy-path" ?disabled=${selectedPaths.length === 0} title="复制选中项的路径（多选时每行一个）" @click=${() => this._action("copy-path")}><doclens-icon name="copy"></doclens-icon><span class="btn-label">拷贝路径</span></button>
        <button data-action="skill-toolbox" ?disabled=${!canAct} title="对选中文件运行技能（AI 对话）" @click=${() => this._action("skill-toolbox")}><doclens-icon name="sparkles"></doclens-icon><span class="btn-label">技能工具箱</span></button>
        <button data-action="delete" ?disabled=${!canAct} class="danger" @click=${() => this._action("delete")}><doclens-icon name="trash-2"></doclens-icon><span class="btn-label">删除</span></button>
      </div>
      ${entries.length === 0
        ? emptyBlock
        : html`<div class="header-row">
            <span class="select-all">
              ${readOnly ? null : html`<input
                type="checkbox"
                aria-label="全选当前目录"
                .checked=${allSelected}
                @click=${this._onSelectAll}
              />`}
            </span>
            <span></span>
            ${this._renderSortHeader("name", "名称", 2)}
            ${this._renderSortHeader("size", "大小", 3, "cell-size")}
            ${this._renderSortHeader("mtime", "修改", 4, "cell-time")}
          </div>`}
      <div class="rows">
        ${entries.map(e => html`
          <file-row
            .entry=${e}
            .selected=${sel.has(e.path)}
            .active=${e.path === this.activePath}
            @checked=${this._onRowChecked}
          ></file-row>`)}
      </div>
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap { "file-list": FileList; }
}
