import { LitElement, html, css } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import { repeat } from "lit/directives/repeat.js";
import type { Session, SessionFilter } from "../state/types";
import { emptyStateStyles } from "../styles/empty-state-styles";
import "./icon";

@customElement("history-list")
export class HistoryList extends LitElement {
  static styles = [emptyStateStyles, css`
    :host {
      display: flex;
      flex-direction: column;
      gap: 0;
      padding: 6px var(--cortex-space-6) var(--cortex-space-3);
      flex: 1;
      /* min-height:0 允许在 flex column 容器内收缩到 content 以下，
         配合 overflow-y:auto 实现内部滚动。缺少时 min-height 默认为
         auto(=min-content)，历史会话多时会撑开父容器，把底部 tab-bar
         推出视口。 */
      min-height: 0;
      overflow-y: auto;
      /* 隐藏滚动条：内容溢出时仍可用鼠标滚轮滚动（scrollbar-width: none
         + ::-webkit-scrollbar { display: none } 是 Firefox/Chrome 双覆盖） */
      scrollbar-width: none;
      -ms-overflow-style: none;
    }
    :host::-webkit-scrollbar {
      display: none;
    }
    .header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin: var(--cortex-space-2) 0 var(--cortex-space-1) 0;
    }
    .title {
      font-size: var(--cortex-fs-xs);
      text-transform: uppercase;
      letter-spacing: 0.8px;
      color: var(--cortex-text-subtle);
      font-weight: 500;
    }
    .clear-btn {
      background: transparent;
      border: none;
      padding: 2px 6px;
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-subtle);
      cursor: pointer;
      border-radius: var(--cortex-radius-sm);
      transition: color 0.15s, background 0.15s;
    }
    .clear-btn:hover {
      color: var(--cortex-danger);
      background: var(--cortex-surface-muted);
    }
    .clear-btn:disabled {
      color: var(--cortex-text-subtle);
      cursor: not-allowed;
      opacity: 0.6;
    }
    .import-btn {
      background: transparent;
      border: none;
      padding: 2px 6px;
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-subtle);
      cursor: pointer;
      border-radius: var(--cortex-radius-sm);
      transition: color 0.15s, background 0.15s;
      margin-right: 2px;
    }
    .import-btn:hover {
      color: var(--cortex-text);
      background: var(--cortex-surface-muted);
    }
    .pin-btn {
      background: transparent;
      border: none;
      padding: 2px 6px;
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-subtle);
      cursor: pointer;
      border-radius: var(--cortex-radius-sm);
      transition: color 0.15s, background 0.15s;
      margin-right: 2px;
    }
    .pin-btn:hover {
      color: var(--cortex-text);
      background: var(--cortex-surface-muted);
    }
    .pin-btn.on {
      color: var(--cortex-primary, var(--cortex-text));
    }
    /* 搜索图标钮 / 退出搜索（ADR-0062）：与 pin-btn 同形态，图标 1em */
    .icon-btn {
      background: transparent;
      border: none;
      padding: 2px 6px;
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text-subtle);
      cursor: pointer;
      border-radius: var(--cortex-radius-sm);
      transition: color 0.15s, background 0.15s;
      display: inline-flex;
      align-items: center;
      gap: 4px;
    }
    .icon-btn:hover {
      color: var(--cortex-text);
      background: var(--cortex-surface-muted);
    }
    .icon-btn.on {
      color: var(--cortex-primary, var(--cortex-text));
    }
    .search-title {
      display: inline-flex;
      align-items: center;
      gap: var(--cortex-space-2);
    }
    .search-title .kw {
      color: var(--cortex-text);
      font-weight: 500;
      text-transform: none;
      letter-spacing: 0;
    }
    .actions {
      display: flex;
      align-items: center;
      gap: 2px;
    }
    /* 会话类别筛选（ADR-0138）：按钮 + 下拉复选面板 */
    .filter-wrap {
      position: relative;
      display: inline-flex;
      align-items: center;
    }
    .filter-menu {
      position: absolute;
      top: calc(100% + 4px);
      right: 0;
      z-index: var(--cortex-z-overlay);
      min-width: 132px;
      padding: 6px;
      display: flex;
      flex-direction: column;
      gap: 2px;
      background: var(--cortex-surface);
      border: 1px solid var(--cortex-border);
      border-radius: var(--cortex-radius-md);
      box-shadow: var(--cortex-shadow-md);
    }
    .filter-item {
      display: flex;
      align-items: center;
      gap: 6px;
      padding: 4px 6px;
      border-radius: var(--cortex-radius-sm);
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text);
      cursor: pointer;
      white-space: nowrap;
    }
    .filter-item:hover {
      background: var(--cortex-surface-muted);
    }
    .pager {
      display: flex;
      justify-content: center;
      align-items: center;
      gap: var(--cortex-space-2);
      padding: var(--cortex-space-2) 0 var(--cortex-space-3);
    }
    .pager button {
      background: transparent;
      border: 1px solid var(--cortex-border);
      padding: 4px 12px;
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-muted);
      cursor: pointer;
      border-radius: var(--cortex-radius-pill);
      transition: color 0.15s, background 0.15s, border-color 0.15s;
    }
    .pager button:hover:not(:disabled) {
      color: var(--cortex-text);
      background: var(--cortex-surface-muted);
    }
    .pager button:disabled {
      opacity: 0.35;
      cursor: not-allowed;
    }
    .pager .page-info {
      font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-subtle);
      font-family: var(--cortex-font-mono);
      min-width: 48px;
      text-align: center;
    }
    /* 派活子行（ADR-0068）：主会话条目下可展开的归属折叠组 */
    .assign-toggle {
      display: flex; align-items: center; gap: 4px;
      width: 100%; border: none; background: transparent;
      padding: 2px 4px 4px 4px; cursor: pointer;
      font-size: var(--cortex-fs-xs); font-family: var(--cortex-font);
      color: var(--cortex-text-subtle); text-align: left;
    }
    .assign-toggle:hover { color: var(--cortex-primary); }
    .assign-toggle doclens-icon { font-size: 12px; }
    .assign-children { display: flex; flex-direction: column; }
    .assign-child {
      display: flex; align-items: center; gap: 6px;
      padding: 5px 4px;
      border: none; border-bottom: 1px solid var(--cortex-border-muted);
      background: transparent; cursor: pointer; text-align: left;
      font-size: var(--cortex-fs-xs); font-family: var(--cortex-font);
      color: var(--cortex-text-muted);
    }
    .assign-child:hover { background: var(--cortex-surface-muted); }
    .assign-child doclens-icon { font-size: 13px; color: var(--cortex-primary); flex-shrink: 0; }
    .assign-child .t {
      flex: 1 1 auto; min-width: 0;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .assign-child .st { flex-shrink: 0; font-family: var(--cortex-font-mono); }
    .assign-child .st.passed { color: var(--cortex-success-ink); }
    .assign-child .st.uncond { color: var(--cortex-primary); }
    .assign-child .st.warn { color: var(--cortex-warning); }
    .assign-child .st.failed { color: var(--cortex-danger); }
    .assign-child .st.running { color: var(--cortex-primary); }
  `];;

  @property() title = "历史会话";
  @property({ attribute: false }) sessions: Session[] = [];
  /** 调用方类型，仅作文档化用；实际清空范围由父组件决定 */
  @property() type?: "search" | "chat";
  /** 显示「导入」按钮（ADR-0038 会话导入入口；search 历史不提供） */
  @property({ type: Boolean }) importable = false;
  /** 清空中状态：禁用按钮 + 文字变化 */
  @property({ type: Boolean }) clearing = false;
  /** 高亮条目 id（重启恢复的「上次会话」纯展示高亮） */
  @property({ attribute: false }) activeId: string | null = null;
  /** 当前页码（1-based）；仅当 hasMore=true 时展示翻页器 */
  @property({ type: Number }) page = 1;
  /** 是否还有更早的会话（上一页方向：page > 1；下一页方向：本页满 200 条） */
  @property({ type: Boolean }) hasMore = false;
  /** 星标置顶开关（父组件持有真实状态并负责排序与持久化） */
  @property({ type: Boolean }) starPin = true;
  /** 展开的派活子行组（主会话 id 集合；默认折叠） */
  @state() private _expandedAssign = new Set<string>();
  /** 搜索态关键字；null = 完整列表（ADR-0062）。搜索态由父组件持有，本组件
   *  只负责显式化呈现与退出入口。 */
  @property({ attribute: false }) searchQ: string | null = null;
  /** 搜索命中的会话总数（搜索态标题用）。 */
  @property({ type: Number }) searchMatched = 0;
  /** 类别筛选（ADR-0138）：普通会话 / 编排类会话是否显示（父组件持久化）。 */
  @property({ attribute: false }) sessionFilter: SessionFilter = { normal: true, orchestration: true };
  /** 显示类别筛选按钮（chat 会话历史专属；search 历史不显示）。 */
  @property({ type: Boolean }) filterable = false;
  @state() private _filterOpen = false;

  connectedCallback(): void {
    super.connectedCallback();
    document.addEventListener("click", this._onDocClick, true);
  }

  disconnectedCallback(): void {
    document.removeEventListener("click", this._onDocClick, true);
    super.disconnectedCallback();
  }

  /** 点击筛选面板外部关闭（面板内点击不关，含复选框）。 */
  private _onDocClick = (e: Event): void => {
    if (!this._filterOpen) return;
    const wrap = this.shadowRoot?.querySelector(".filter-wrap");
    if (wrap && e.composedPath().includes(wrap)) return;
    this._filterOpen = false;
  };

  private _onToggleFilterMenu(): void {
    this._filterOpen = !this._filterOpen;
  }

  private _onToggleFilter(key: "normal" | "orchestration"): void {
    const next: SessionFilter = {
      ...this.sessionFilter,
      [key]: !this.sessionFilter[key],
    };
    this.dispatchEvent(new CustomEvent("session-filter-change", {
      detail: { filter: next }, bubbles: true, composed: true,
    }));
  }

  /** 是否处于「只显示部分类别」的筛选态（按钮高亮 / 空态文案用）。 */
  private get _filterActive(): boolean {
    return this.filterable && !(this.sessionFilter.normal && this.sessionFilter.orchestration);
  }

  /** 按类别筛选后的可见会话（未筛选时原样返回）。 */
  private get _filteredSessions(): Session[] {
    if (!this.filterable) return this.sessions;
    const f = this.sessionFilter;
    if (f.normal && f.orchestration) return this.sessions;
    return this.sessions.filter((s) => (s.orchestration ? f.orchestration : f.normal));
  }

  private _onClear() {
    if (this.clearing) return;
    this.dispatchEvent(new CustomEvent("clear", {
      bubbles: true, composed: true,
    }));
  }

  private _onSearch() {
    this.dispatchEvent(new CustomEvent("search", {
      bubbles: true, composed: true,
    }));
  }

  private _onExitSearch() {
    this.dispatchEvent(new CustomEvent("exit-search", {
      bubbles: true, composed: true,
    }));
  }

  private _onImport() {
    this.dispatchEvent(new CustomEvent("import", {
      bubbles: true, composed: true,
    }));
  }

  private _onPage(page: number) {
    this.dispatchEvent(new CustomEvent("page-change", {
      detail: { page }, bubbles: true, composed: true,
    }));
  }

  private _onToggleStarPin() {
    this.dispatchEvent(new CustomEvent("star-pin-change", {
      detail: { value: !this.starPin }, bubbles: true, composed: true,
    }));
  }

  private _toggleAssign(sessionId: string): void {
    const next = new Set(this._expandedAssign);
    if (next.has(sessionId)) next.delete(sessionId);
    else next.add(sessionId);
    this._expandedAssign = next;
  }

  /** 子行结局徽标（与 history-item 的 emp-tag 同文案）。 */
  private _childStatus(a: { outcome: string | null; score: number | null; unconditional?: boolean }): { text: string; cls: string } {
    const o = a.outcome;
    if (!o) return { text: "进行中", cls: "running" };
    if (o === "passed" && a.unconditional) return { text: `免检通过 · ${a.score ?? ""} 分`.trim(), cls: "uncond" };
    if (o === "passed") return { text: `✓ ${a.score ?? ""}`.trim(), cls: "passed" };
    if (o === "exhausted") return { text: `未达标 ${a.score ?? ""}`.trim(), cls: "warn" };
    if (o === "review_failed") return { text: "评审失败", cls: "failed" };
    if (o === "budget_exhausted") return { text: "预算耗尽", cls: "warn" };
    if (o === "stopped") return { text: "已停止", cls: "warn" };
    return { text: "已中断", cls: "warn" };
  }

  /** 主会话条目 + 其派活子行组（ADR-0068）。 */
  private _renderSession(s: Session) {
    const children = s.assignments ?? [];
    const expanded = this._expandedAssign.has(s.id);
    return html`
      <history-item .session=${s} ?active=${s.id === this.activeId}></history-item>
      ${children.length
        ? html`<button class="assign-toggle" type="button" aria-expanded=${expanded}
                @click=${() => this._toggleAssign(s.id)}>
            <doclens-icon name=${expanded ? "chevron-down" : "chevron-right"}></doclens-icon>
            ${expanded ? "收起" : ""}${children.length} 个派活
          </button>`
        : null}
      ${children.length && expanded
        ? html`<div class="assign-children">
            ${children.map((c) => {
              const st = this._childStatus(c);
              return html`<button class="assign-child" type="button" title=${c.title}
                @click=${() => this._onSelectChild(c.id)}>
                <doclens-icon name="user-round"></doclens-icon>
                <span class="t">${c.title}</span>
                <span class="st ${st.cls}">${st.text}</span>
              </button>`;
            })}
          </div>`
        : null}
    `;
  }

  /** 子行选中：以最小 Session 对象冒泡 select（chat-view 走 _loadSession 拉详情）。 */
  private _onSelectChild(id: string): void {
    const session: Session = {
      id, type: "chat", title: "", preview: "", updated_at: "",
      message_count: 0, mode: "employee",
    };
    this.dispatchEvent(new CustomEvent("select", {
      detail: { session }, bubbles: true, composed: true,
    }));
  }

  render() {
    const showBtn = this.sessions.length > 0;
    const searching = this.searchQ !== null;
    const filtered = this._filteredSessions;
    const filteredEmpty = this.sessions.length > 0 && filtered.length === 0;
    return html`
      <div class="header">
        ${searching
          ? html`<div class="title search-title" title=${`搜索 "${this.searchQ}"`}>
              <span>搜索</span><span class="kw">"${this.searchQ}"</span><span>· ${this.searchMatched} 个会话</span>
            </div>`
          : html`<div class="title">${this.title}</div>`}
        <div class="actions">
          ${this.filterable ? html`
            <span class="filter-wrap">
              <button
                class="icon-btn ${this._filterOpen || this._filterActive ? "on" : ""}"
                title=${this._filterActive ? "已启用类别筛选" : "筛选会话类别（普通 / 编排）"}
                aria-label="筛选会话类别"
                aria-expanded=${this._filterOpen ? "true" : "false"}
                @click=${this._onToggleFilterMenu}>
                <doclens-icon name="filter"></doclens-icon>
              </button>
              ${this._filterOpen ? html`
                <div class="filter-menu" role="menu">
                  <label class="filter-item">
                    <input type="checkbox" .checked=${this.sessionFilter.normal}
                           @change=${() => this._onToggleFilter("normal")}>
                    普通会话
                  </label>
                  <label class="filter-item">
                    <input type="checkbox" .checked=${this.sessionFilter.orchestration}
                           @change=${() => this._onToggleFilter("orchestration")}>
                    编排类会话
                  </label>
                </div>` : null}
            </span>` : null}
          <button
            class="icon-btn ${searching ? "on" : ""}"
            title=${searching ? "修改搜索条件" : "搜索历史会话"}
            @click=${this._onSearch}>
            <doclens-icon name="search"></doclens-icon>
          </button>
          ${searching ? html`
            <button
              class="icon-btn"
              title="退出搜索，回到完整列表"
              @click=${this._onExitSearch}>
              <doclens-icon name="x"></doclens-icon>
            </button>` : null}
          <button
            class="pin-btn ${this.starPin ? "on" : ""}"
            title=${this.starPin
              ? "加星条目置顶中，点击后加星与其他条目同等排序"
              : "加星条目按时间混排中，点击恢复加星置顶"}
            @click=${this._onToggleStarPin}>
            ${this.starPin ? "★ 置顶" : "★ 混排"}
          </button>
          ${this.importable ? html`
            <button
              class="import-btn"
              title="从导出文件导入会话（跨实例记忆转移）"
              @click=${this._onImport}>
              导入
            </button>` : null}
          ${showBtn ? html`
            <button
              class="clear-btn"
              ?disabled=${this.clearing}
              title=${searching ? "删除当前搜索结果中的非加星会话" : ""}
              @click=${this._onClear}>
              ${this.clearing ? "清空中..." : "清空"}
            </button>` : null}
        </div>
      </div>
      ${filtered.length === 0
        ? html`<div class="empty">${searching ? "无匹配会话" : filteredEmpty ? "没有符合筛选条件的会话" : `暂无历史${this.type === "search" ? "搜索" : "会话"}`}</div>`
        : repeat(
            filtered,
            (s) => s.id,
            (s) => this._renderSession(s)
          )}
      ${this.hasMore
        ? html`<div class="pager">
            <button
              ?disabled=${this.page <= 1}
              @click=${() => this._onPage(this.page - 1)}>
              上一页
            </button>
            <span class="page-info">${this.page}</span>
            <button @click=${() => this._onPage(this.page + 1)}>
              下一页
            </button>
          </div>`
        : null}
    `;
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "history-list": HistoryList;
  }
}
