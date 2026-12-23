/** 极简 Hash 路由模块。
 *
 * 职责：作为 URL ↔ store.view 之间的单向桥梁。
 *
 * 不变量：
 *   - URL 是 `view` 的唯一真相源
 *   - `actions.setView()` 只由本模块调用；业务代码必须通过
 *     `router.navigate(view)` 切换视图
 *   - `init()` 用 replaceState 规范化初始 hash（不污染 history 栈）
 *   - `navigate()` 用 `location.hash = ...` 触发 hashchange，由监听器
 *     完成 store 更新
 */
import type { ViewId } from "../state/types";
import { actions, store } from "../state/store";
import { VIEW_TO_HASH, parseHash, DEFAULT_VIEW } from "./route-map";

let initialized = false;

/** 最近访问的主视图（settings/login 之外的页面）——设置页「关闭」按钮的返回目标。 */
let lastMainView: ViewId = DEFAULT_VIEW;

/** navigate() 写 location.hash 产生的、尚未到达的 popstate 数。
 *
 *  按 HTML 规范，fragment 导航（location.hash = …）与用户按返回键一样会
 *  触发 popstate（先 popstate 再 hashchange），事件本身无法区分。navigate()
 *  这里 +1，focusHistory.onPop 据此跳过「自己 push 出来的 pop」，否则切 Tab
 *  回 chat 时会被误判成返回而关掉会话。hashchange 紧随 popstate 到达，
 *  onHashChange 清零兜底：若某环境 push 不触发 popstate，计数不会永久累积。 */
let pendingPushPops = 0;

/** replaceUrlToChat 后紧跟的那次 hashchange（目标 URL 已被改写）跳过。 */
let skipNextHashChange = false;

function trackMainView(view: ViewId): void {
  if (view !== "settings" && view !== "login" && view !== "automation") lastMainView = view;
}

function currentHash(): string {
  return typeof window !== "undefined" ? window.location.hash : "";
}

function normalizeView(): ViewId {
  return parseHash(currentHash()) ?? DEFAULT_VIEW;
}

/** 日记视图守卫（ADR-0030 D3）：diary 未启用（目录不存在）时重定向 files。

 * 覆盖 URL 直达 / 会话恢复 fallback / hashchange 三条路径（router 是
 * URL → store 的唯一通道）。status 未返回前（diary_enabled === undefined）
 * 放行，由 app._loadStatus 到达后补偿纠正——避免「status 迟到误弹走」。
 */
function guardView(view: ViewId): ViewId {
  if (view === "diary" && store.getState().status?.diary_enabled === false) {
    return "files";
  }
  return view;
}

/** 用 history.replaceState 修改 hash —— 不压入历史栈、不触发 hashchange。 */
function replaceHash(hash: string): void {
  if (typeof window === "undefined") return;
  const url = new URL(window.location.href);
  url.hash = hash;
  window.history.replaceState(null, "", url);
}

/* ---------- 视图内子页面的历史栈（focus / layer） ----------
 * Tab 内部有不走路由的子页面：chat 的会话（focus）与预览、files 移动端的
 * 文件预览。URL 不变，所以系统返回手势（= history.back()）默认会直接切 Tab
 * 或退出 App。进入子页面时压入一个带标记的历史项，返回手势弹回时由视图
 * 收尾——手机返回手势因此能「先关子页面、再退 Tab」，不依赖 jsbridge。
 *
 * 两类标记：
 *   { cortexFocus: true, sessionId, preview? }   chat 专用（会话层 / 预览层）
 *   { cortexLayer: true, layer: "files-preview" } 通用子层（files 等）
 *
 * 不变量：**子页面项只允许在栈顶**。切 Tab 时 router.navigate 先 back() 把它
 * 弹掉再写目标 hash（pop-before-navigate），所以栈里永远不会滞留已切走视图的
 * 子页面项——否则返回手势会在 Tab 之间来回跳。子页面 UI 由 store 保持
 * （files 预览切回仍在），切回时视图 reenter 把当前 Tab 项就地重新标记。
 */
export interface FocusHistoryState {
  cortexFocus: true;
  sessionId: string | null;
  /** 预览层（会话层之上）：移动端 preview-overlay 是纯 CSS 覆盖层不走 history */
  preview?: true;
}

export interface LayerHistoryState {
  cortexLayer: true;
  layer: string;
}

type SubPageState = FocusHistoryState | LayerHistoryState;

function isFocusState(s: unknown): s is FocusHistoryState {
  return !!s && typeof s === "object" && (s as FocusHistoryState).cortexFocus === true;
}

function isPreviewState(s: unknown): boolean {
  return isFocusState(s) && s.preview === true;
}

function isLayerState(s: unknown): s is LayerHistoryState {
  return !!s && typeof s === "object" && (s as LayerHistoryState).cortexLayer === true;
}

/** 栈顶是否为任一子页面项（focus / 预览 / layer）。 */
function isSubPageState(s: unknown): s is SubPageState {
  return isFocusState(s) || isLayerState(s);
}

function topState(): unknown {
  return typeof window === "undefined" ? undefined : window.history.state;
}

/** 当前栈顶 focus 项的 sessionId；栈顶不是 focus 项 → undefined。 */
function currentFocusSessionId(): string | null | undefined {
  const s = topState();
  return isFocusState(s) ? s.sessionId : undefined;
}

/* ---------- 子层退出处理器（通用 layer 的持有者注册） ---------- */
let layerExitHandler: ((layer: string) => void) | null = null;

/** 视图注册「返回手势弹掉了我的子层」处理器；返回注销函数。 */
export function registerLayerExit(handler: (layer: string) => void): () => void {
  layerExitHandler = handler;
  return () => {
    if (layerExitHandler === handler) layerExitHandler = null;
  };
}

function dispatchLayerExit(layer: string): void {
  layerExitHandler?.(layer);
}

/* ---------- pop-before-navigate 状态 ---------- */
/** navigate() 因栈顶有子页面而先 back() 时记住目标视图；popstate 处理器据此
 *  不分发退出、直接写目标 hash 完成导航。 */
let pendingNavigate: ViewId | null = null;

export const focusHistory = {
  /** 进入会话层：栈顶已是会话层则 replaceState 换 sessionId（会话 A→B 不叠栈），
   *  否则 pushState。URL 保持不变。 */
  enter(sessionId: string | null): void {
    if (typeof window === "undefined") return;
    const next: FocusHistoryState = { cortexFocus: true, sessionId };
    if (currentFocusSessionId() !== undefined) {
      window.history.replaceState(next, "", window.location.href);
    } else {
      window.history.pushState(next, "", window.location.href);
    }
  },

  /** 主动退出会话层（点「新会话」）：栈顶是会话层则 back()；栈顶是预览层
   *  （桌面分栏）则 go(-2) 一次退两层；否则直接回调。 */
  leave(onNotFocus: () => void): void {
    if (typeof window === "undefined") return;
    if (isPreviewState(topState())) {
      window.history.go(-2);
      return;
    }
    if (currentFocusSessionId() !== undefined) {
      window.history.back();
      return;
    }
    onNotFocus();
  },

  /** popstate 分发（chat-view 调）：弹到会话层（非预览）→ 刚从预览弹出 →
   *  onPreviewClose；弹到别的子页面 / navigate 的 pop → 不动；否则 onExit。 */
  onPop(e: PopStateEvent, onExit: () => void, onPreviewClose?: () => void): void {
    if (isNavigatePop(e)) return;
    if (pendingNavigate !== null) return; // pop-before-navigate 中，由 onLayerPop 续完
    if (isFocusState(e.state)) {
      if (!isPreviewState(e.state) && onPreviewClose) onPreviewClose();
      return;
    }
    if (isLayerState(e.state)) return;
    onExit();
  },

  /** 预览层：打开文件预览时压栈（栈顶已是预览层则 replace 不叠栈）。 */
  enterPreview(sessionId: string | null): void {
    if (typeof window === "undefined") return;
    const next: FocusHistoryState = { cortexFocus: true, sessionId, preview: true };
    if (isPreviewState(topState())) {
      window.history.replaceState(next, "", window.location.href);
    } else {
      window.history.pushState(next, "", window.location.href);
    }
  },

  /** 主动关预览（点 X / 预览区返回）：栈顶是预览层则 back()。 */
  leavePreview(onNotPreview: () => void): void {
    if (typeof window !== "undefined" && isPreviewState(topState())) {
      window.history.back();
      return;
    }
    onNotPreview();
  },

  isPreviewOpen(): boolean {
    return typeof window !== "undefined" && isPreviewState(topState());
  },

  /** 进入通用子层（栈顶已是任一子层则 replace 切换，不叠栈）。 */
  enterLayer(layer: string): void {
    if (typeof window === "undefined") return;
    const next: LayerHistoryState = { cortexLayer: true, layer };
    if (isSubPageState(topState())) {
      window.history.replaceState(next, "", window.location.href);
    } else {
      window.history.pushState(next, "", window.location.href);
    }
  },

  /** 主动退出子层（点返回条）：栈顶是该层则 back()。 */
  leaveLayer(layer: string, onNotLayer: () => void): void {
    if (typeof window === "undefined") return;
    const top = topState();
    if (isLayerState(top) && top.layer === layer) {
      window.history.back();
      return;
    }
    onNotLayer();
  },

  isLayer(layer: string): boolean {
    const top = topState();
    return typeof window !== "undefined" && isLayerState(top) && top.layer === layer;
  },

  /** 视图切回时调用：子页面仍打开但栈顶不是子页面项（切走时已被
   *  pop-before-navigate 弹掉），在当前 Tab 项之上 **push** 一个子页面项——
   *  不能 replace：Tab 项必须保留在下面，否则返回手势「关子页面」会直接
   *  变成「切回上一个 Tab」。 */
  reenterLayer(layer: string): void {
    if (typeof window === "undefined") return;
    if (isSubPageState(topState())) return;
    const next: LayerHistoryState = { cortexLayer: true, layer };
    window.history.pushState(next, "", window.location.href);
  },

  /** chat 版 reenter：切回 chat 且会话仍处 focus 态。previewOpen=true 时恢复
   *  成预览层（预览 overlay 跨 Tab 保持，返回手势应先关预览）。 */
  reenterIfFocus(sessionId: string | null, previewOpen = false): void {
    if (typeof window === "undefined") return;
    if (isSubPageState(topState())) return;
    const next: FocusHistoryState = previewOpen
      ? { cortexFocus: true, sessionId, preview: true }
      : { cortexFocus: true, sessionId };
    // push 而非 replace：理由同 reenterLayer
    window.history.pushState(next, "", window.location.href);
  },

  /** 栈顶是否为任一子页面项（router.navigate 据此决定先 back()）。 */
  hasTopSubPage(): boolean {
    return typeof window !== "undefined" && isSubPageState(topState());
  },

  /** 关会话后把当前历史项 URL 拉回 #/chat（栈上一项是别的 Tab 的场景）。 */
  replaceUrlToChat(): void {
    if (typeof window === "undefined") return;
    const url = new URL(window.location.href);
    url.hash = "#/chat";
    window.history.replaceState(null, "", url);
    pendingPushPops = 0;
    skipNextHashChange = true;
    actions.setView("chat");
  },

  peek(): string | null {
    const id = currentFocusSessionId();
    return id === undefined ? null : id;
  },
};

/** 监听器：hash 变化时规范化 + 同步 store。 */
function onHashChange(): void {
  if (skipNextHashChange) {
    skipNextHashChange = false;
    return; // 不清 pendingPushPops：被跳过的那次属于 pop-before-navigate，目标 hash 的 popstate 还要靠它识别
  }
  pendingPushPops = 0; // push 的 popstate 若会来必先于 hashchange 到达；没来则清零防累积
  const view = guardView(normalizeView());
  const expected = VIEW_TO_HASH[view];
  if (currentHash() !== expected) {
    // 非法 hash（含守卫重定向的 #/diary → #/files）：replaceState 修正 URL
    // （不会再次触发 hashchange，无递归）
    replaceHash(expected);
  }
  actions.setView(view);
  trackMainView(view);
}

/** 本次 popstate 是否由 navigate() 写 hash 产生（fragment 导航与用户返回同样
 *  触发 popstate）。同一次事件会被多个监听器（chat-view 的 onPop、路由的
 *  onLayerPop）看到，用 WeakSet 标记事件对象保证只扣减一次。 */
const navigatePops = new WeakSet<Event>();

function isNavigatePop(e: PopStateEvent): boolean {
  if (navigatePops.has(e)) return true;
  if (pendingPushPops > 0) {
    pendingPushPops -= 1;
    navigatePops.add(e);
    return true;
  }
  return false;
}

/** 通用子层级的 popstate 分发：从层级项弹到非层级项且非 navigate 自己
 *  push 的 → 通知持有者退出子层级。chat 的 focus/preview 由 chat-view 自己的
 *  监听器处理，这里只管 cortexLayer。 */
function onLayerPop(e: PopStateEvent): void {
  if (isNavigatePop(e)) return;
  if (pendingNavigate !== null) {
    // pop-before-navigate 的 back() 到达：子页面项已弹掉，续完导航。
    // 这里的 popstate 不分发退出（子页面 UI 由 store 保持，切回时 reenter）。
    // 标记事件：chat-view 的 onPop 等其他监听器看到同一事件要直接放行。
    navigatePops.add(e);
    const target = pendingNavigate;
    pendingNavigate = null;
    // 用 pushState 而非 location.hash：back() 可能落在与目标同 URL 的项上
    // （files 预览层下面就是 #/files Tab 项），此时写 hash 不会产生新历史项，
    // 栈顶就是那个 Tab 项本身——下次返回会直接退出 App。pushState 保证
    // 「目标 Tab」是一个独立的新项。store 同步手动做（pushState 不触发
    // hashchange）；若 back() 紧跟着派发了 hashchange，它读的是当前 URL，
    // 会得到同一个 view，幂等。
    window.history.pushState(null, "", VIEW_TO_HASH[target]);
    pendingPushPops = 0;
    actions.setView(target);
    trackMainView(target);
    return;
  }
  if (isSubPageState(e.state)) return; // 弹进了别的子页面项（如 chat 的层），与通用层无关
  dispatchLayerExit("");
}

export const router = {
  /** 应用启动时调用一次：规范化初始 hash + 订阅 hashchange + 同步 store。
   *
   * fallbackView：hash 为空/非法时的回退视图（会话恢复的上次 tab）。
   * URL 显式带 hash 时天然优先；恢复后 replaceState 物化为 #/<view>，
   * 后续刷新走 URL 分支。重复调用安全（内部 `initialized` 标志保护）。
   */
  init(fallbackView?: ViewId): void {
    if (initialized) return;
    initialized = true;

    const view = guardView(parseHash(currentHash()) ?? fallbackView ?? DEFAULT_VIEW);
    const expected = VIEW_TO_HASH[view];
    if (currentHash() !== expected) {
      replaceHash(expected);
    }
    actions.setView(view);
    trackMainView(view);

    if (typeof window !== "undefined") {
      window.addEventListener("hashchange", onHashChange);
      window.addEventListener("popstate", onLayerPop);
    }
  },

  /** 切换视图：写入 hash，由 hashchange 监听器完成 store 更新。
   *
   * hash 未变时浏览器不触发 hashchange：此时若 store.view 与目标不一致
   * （曾有调用方绕过 router 直接 setView 造成漂移），兜底直接同步 store，
   * 保证「点当前 hash 对应的 tab」永远不会无响应。
   */
  navigate(view: ViewId): void {
    const hash = VIEW_TO_HASH[view];
    if (currentHash() === hash) {
      if (store.getState().view !== view) actions.setView(view);
      return;
    }
    if (typeof window === "undefined") return;
    if (focusHistory.hasTopSubPage() && pendingNavigate === null) {
      // pop-before-navigate：栈顶是当前视图的子页面项（会话/预览/文件预览），
      // 先 back() 弹掉它再写目标 hash——否则该子页面项会滞留在栈中间，
      // 返回手势会在 Tab 之间来回跳。目标视图记在 pendingNavigate，由
      // onLayerPop 在 popstate 到达后续完导航。
      pendingNavigate = view;
      window.history.back();
      return;
    }
    pendingPushPops += 1;
    window.location.hash = hash;
  },

  /** 读当前视图（基于 hash 解析，非法/空回退 DEFAULT_VIEW）。 */
  current(): ViewId {
    return normalizeView();
  },

  /** 设置页「关闭」的返回目标：最近访问的主视图（未访问过则为 DEFAULT_VIEW）。 */
  lastMain(): ViewId {
    return lastMainView;
  },

  /** 测试专用：移除监听 + 清 initialized 标志。生产代码不应调用。 */
  _reset(): void {
    if (typeof window !== "undefined") {
      window.removeEventListener("hashchange", onHashChange);
      window.removeEventListener("popstate", onLayerPop);
    }
    initialized = false;
    lastMainView = DEFAULT_VIEW;
    pendingPushPops = 0;
    skipNextHashChange = false;
    pendingNavigate = null;
  },
};
