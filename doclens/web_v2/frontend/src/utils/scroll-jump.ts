import { html, css } from "lit";
import type { ReactiveController, ReactiveControllerHost } from "lit";

/**
 * scroll-jump —— 「跳转到第一行 / 跳转到最后一行」悬浮按钮的共享逻辑。
 *
 * 三个消费方（滚动容器各不相同）：
 * - md-viewer   : scroller = :host 自身（overflow-y: auto）
 * - cm-editor   : scroller = CM6 内部 .cm-scroller（内核自管滚动，本组件不消费）
 * - preview-pane: scroller = 纯文本预览的 .body div
 * - chat-stream : scroller = :host 自身；threshold=1000 + unify（三钮组统一显隐，
 *                 中间钮是「展开/收起思考过程」，非滚动动作）；手机端另挂
 *                 flick 模式两钮组（回顶/回底，快滑唤出、停手隐去）
 *
 * controller 负责：显隐状态（按滚动位置条件显示）、scroll/resize 监听、
 * 默认跳转动作。消费方各自渲染按钮（renderScrollJumpFabs）并引入
 * scrollJumpFabStyles，按钮定位（sticky / absolute）由消费方 CSS 决定。
 */

/** 距顶/底超过该值（px）才显示对应按钮；短文档（无需滚动）两个都不显示 */
export const SCROLL_JUMP_THRESHOLD = 300;

/** 「内容可滚动」的判定余量（px）：scrollHeight-clientHeight 超过此值
 *  才认为内容超出视口（AP-7 命名常量，原裸数字 8——消除亚像素/边框
 *  误差的容差）。 */
const SCROLLABLE_EPS_PX = 8;

export interface ScrollJumpOptions {
  /** 滚动动画：预览用 smooth（有位置感）；编辑器用 auto 瞬跳（对齐 Ctrl+Home 手感） */
  behavior?: ScrollBehavior;
  /** 覆盖默认「跳到顶」动作（如编辑器移动光标 + focus） */
  onJumpTop?: (scroller: HTMLElement) => void;
  /** 覆盖默认「跳到底」动作 */
  onJumpBottom?: (scroller: HTMLElement) => void;
  /** 距顶/距底超过该值才显示按钮（默认 SCROLL_JUMP_THRESHOLD）。
   *  长会话（chat-stream）用更大的门槛，避免短对话也挂按钮。 */
  threshold?: number;
  /** 组内统一显隐：任一方向过门槛 → 显示全部按钮（含消费方额外按钮），
   *  而不是各方向独立显隐。chat-stream 三钮组（回顶/展开/回底）依赖此模式。 */
  unify?: boolean;
  /** 快滑唤出（手机端）：仅当最近一次滚动够快才显示，停手后 hideAfterMs
   *  自动隐去；**按方向单钮**——下滑只显「回到底」、上滑只显「回到顶」，
   *  且该端仍可跳。chat-stream 移动端两钮组依赖此模式（桌面仍按距离显隐）。 */
  flick?: boolean;
  /** flick 模式下停手后多久隐去（ms，默认 1200）。 */
  hideAfterMs?: number;
}

/** 快滑速度阈值（px/ms）：单次采样位移 / 时间差超过该速率才算一次「快滑采样」。
 *  常规阅读式慢滚（≈0.1–0.3 px/ms）不触发；中等翻页 ≈0.5–1.0 px/ms 也不触发；
 *  刻意的快刷（惯性滑动起步段 >1.5 px/ms）才计入。 */
export const SCROLL_JUMP_FLICK_VELOCITY = 1.2;
/** 一次手势内须累计的快滑位移（px）：速度达标只是「计入」，还要累计够远
 *  才唤出——单次起步尖峰（一两百 px）不够，须持续快刷。
 *  按累计距离而非采样次数：与事件频率解耦，不同机型/刷新率表现一致。
 *  （目标平台 Android Chrome：scroll 事件不节流，约每帧一个。） */
const FLICK_ACCUM_PX = 400;
/** 手势窗口（ms）：两次快滑采样间隔超过此值视为新手势，累计清零。
 *  Android Chrome 每帧派发 scroll（~16ms），抬手后惯性衰减几百 ms 内停止；
 *  200ms 足以覆盖同一次手势内的所有采样，又能及时把「停一下再滑」判为新 gesture。 */
const FLICK_GESTURE_WINDOW_MS = 200;
/** 速度采样的最长间隔（ms）：超过视为两次独立滚动，不跨段平均。
 *  Android 下正常采样间隔 ~16ms；放宽到 100ms 容纳低端机掉帧。 */
const FLICK_SAMPLE_WINDOW_MS = 100;
/** 点钮后延迟隐去（ms）：让 :active 按压态（120ms 缩放过渡）可见——
 *  瞬跳后若立刻隐藏，用户看不到「按下了」的反馈，以为没反应。 */
export const FLICK_PRESS_FEEDBACK_MS = 150;

export class ScrollJumpController implements ReactiveController {
  showTop = false;
  showBottom = false;

  private _scroller: HTMLElement | null = null;
  private _ro: ResizeObserver | null = null;
  private _opts: ScrollJumpOptions;
  /** flick 模式：上一采样点（scrollTop / 时间戳），null = 无有效采样 */
  private _lastTop: number | null = null;
  private _lastTs = 0;
  /** flick 模式：本次快滑方向（+1 下滑 / -1 上滑 / 0 未唤出） */
  private _flickDir = 0;
  /** flick 模式：最近一次采样的位移（正 = scrollTop 增大 = 用户下滑） */
  private _flickDelta = 0;
  /** flick 模式：程序性滚动抑制窗口截止（performance.now），0 = 无抑制 */
  private _flickSuppressUntil = 0;
  /** flick 模式：上次快滑采样时间戳（手势窗口判据） */
  private _flickLastTs = 0;
  /** flick 模式：一次手势内快滑位移累计与方向（累计 ≥ FLICK_ACCUM_PX 才唤出） */
  private _flickAccum = 0;
  private _flickAccumDir = 0;
  /** 新手势标志（锁存到下次唤出，见 _onFlickScroll） */
  private _flickNewGesture = false;
  /** flick 模式：停手后自动隐去的定时器 */
  private _hideTimer: number | undefined;

  constructor(
    private host: ReactiveControllerHost,
    opts: ScrollJumpOptions = {},
  ) {
    this.host.addController(this);
    this._opts = opts;
  }

  hostDisconnected() {
    this.detach();
  }

  /** 绑定滚动容器。重复绑定同一元素是 no-op。 */
  attach(scroller: HTMLElement) {
    if (this._scroller === scroller) return;
    this.detach();
    this._scroller = scroller;
    scroller.addEventListener("scroll", this._onScroll, { passive: true });
    // 视口尺寸变化（窗口缩放 / splitter 拖动）→ 重算显隐
    this._ro = new ResizeObserver(this._onScroll);
    this._ro.observe(scroller);
    this.refresh();
  }

  detach() {
    if (this._scroller) {
      this._scroller.removeEventListener("scroll", this._onScroll);
      this._scroller = null;
    }
    this._ro?.disconnect();
    this._ro = null;
    this._clearHideTimer();
  }

  /** 重算显隐状态。内容变化（新文档渲染完）后消费方应主动调用。
   *  flick 模式下：若当前已显形，则按位置更新两端按钮（到顶后「回顶」钮
   *  消失）；若未显形则不在此处唤出（唤出只由滚动事件判定）。 */
  refresh(flicked = false, newGesture = false) {
    const el = this._scroller;
    if (!el) return;
    const threshold = this._opts.threshold ?? SCROLL_JUMP_THRESHOLD;
    const canScroll = el.scrollHeight - el.clientHeight > SCROLLABLE_EPS_PX;
    let nextTop = canScroll && el.scrollTop > threshold;
    let nextBottom =
      canScroll &&
      el.scrollHeight - el.scrollTop - el.clientHeight > threshold;
    // 统一组模式：任一方向够远 → 整组显形（含中间的非滚动按钮）
    if (this._opts.unify && (nextTop || nextBottom)) {
      nextTop = true;
      nextBottom = true;
    }
    if (this._opts.flick) {
      // flick 模式（按方向）：下滑 → 只显「回到底」，上滑 → 只显「回到顶」。
      // 显隐**只在唤出那一刻**按位置决定（已在顶则上滑不显、已在底则下滑
      // 不显），唤出后保持到停手定时器到期，不随滚动位置抖动——手动滑到
      // 底时触边回弹（橡皮筋）会让 canBottom 在 true/false 间抖，若每次
      // 都重算，按钮就会消失又重现（真机重影抖动）。
      // **方向锁定**：同一次手势内（FLICK_GESTURE_WINDOW_MS 内的连续快滑采样）
      // 方向不翻转——触底回弹的反向 scroll 事件不换钮。
      const canTop = canScroll && el.scrollTop > SCROLLABLE_EPS_PX;
      const canBottom =
        canScroll &&
        el.scrollHeight - el.scrollTop - el.clientHeight > SCROLLABLE_EPS_PX;
      if (flicked) {
        if (newGesture || this._flickDir === 0) {
          this._flickDir = this._flickDelta > 0 ? 1 : -1;
          // 新手势：按当前位置决定这一钮是否可跳
          nextTop = this._flickDir < 0 && canTop;
          nextBottom = this._flickDir > 0 && canBottom;
        } else {
          // 同一手势内：保持已显示的钮，不重算位置
          nextTop = this.showTop;
          nextBottom = this.showBottom;
        }
      } else {
        // 非快滑事件（慢滚 / updated() / ResizeObserver / 定时到期前的回弹）：
        // 保持现状——不唤出也不收起（收起只由停手定时器与点钮负责）
        nextTop = this.showTop;
        nextBottom = this.showBottom;
        if (!this.showTop && !this.showBottom) this._flickDir = 0;
      }
      if (nextTop || nextBottom) {
        // 停手隐去：已到顶/底不再有 scroll 事件 → 定时收起
        this._scheduleHide();
      }
    }
    if (nextTop !== this.showTop || nextBottom !== this.showBottom) {
      this.showTop = nextTop;
      this.showBottom = nextBottom;
      this.host.requestUpdate();
    }
  }

  jumpTop() {
    const el = this._scroller;
    if (!el) return;
    this._suppressFlick();
    if (this._opts.flick) this._vibrate(10);
    if (this._opts.onJumpTop) {
      this._opts.onJumpTop(el);
      return;
    }
    el.scrollTo({ top: 0, behavior: this._opts.behavior ?? "smooth" });
  }

  jumpBottom() {
    const el = this._scroller;
    if (!el) return;
    this._suppressFlick();
    if (this._opts.flick) this._vibrate(10);
    if (this._opts.onJumpBottom) {
      this._opts.onJumpBottom(el);
      return;
    }
    el.scrollTo({
      top: el.scrollHeight - el.clientHeight,
      behavior: this._opts.behavior ?? "smooth",
    });
  }

  /** flick 模式：点钮后的跳转是程序性滚动（smooth 动画 / 强制回底 tick），
   *  速度高但不是用户手势——立即进入抑制窗口不采样，否则按钮会在跳转途中
   *  反复唤出/消失（重影抖动）。隐去延迟 FLICK_PRESS_FEEDBACK_MS 让按压态
   *  可见；抑制窗口从现在起算，期间任何 scroll 事件都不会唤出。 */
  private _suppressFlick(): void {
    if (!this._opts.flick) return;
    this._flickSuppressUntil = performance.now() + (this._opts.hideAfterMs ?? 1200);
    this._clearHideTimer();
    this._flickDir = 0;
    this._flickAccum = 0;
    this._flickAccumDir = 0;
    this._flickNewGesture = false;
    if (this.showTop || this.showBottom) {
      this._hideTimer = window.setTimeout(() => {
        this._hideTimer = undefined;
        this.showTop = false;
        this.showBottom = false;
        this.host.requestUpdate();
      }, FLICK_PRESS_FEEDBACK_MS);
    }
  }

  /** 触觉反馈：Android 支持navigator.vibrate；iOS Safari 不支持（静默忽略）。 */
  private _vibrate(ms: number): void {
    try {
      navigator.vibrate?.(ms);
    } catch {
      /* 不支持或被策略阻止：忽略 */
    }
  }

  private _onScroll = (): void => {
    if (this._opts.flick) {
      this._onFlickScroll();
      return;
    }
    this.refresh();
  };

  /** flick 模式滚动采样：速度达标的位移累计到 _flickAccum，累计 ≥ FLICK_ACCUM_PX
   *  才唤出（见常量注释——按距离而非次数，适配 iOS scroll 事件节流）。
   *  点钮后的程序性滚动在抑制窗口内跳过采样（见 _suppressFlick）；
   *  流式跟底等其他程序性滚动速度低，不会计入。 */
  private _onFlickScroll(): void {
    const el = this._scroller;
    if (!el) return;
    const now = performance.now();
    const top = el.scrollTop;
    if (now < this._flickSuppressUntil) {
      // 抑制期内：只刷新采样基线，不判速度、不改显隐
      this._lastTop = top;
      this._lastTs = now;
      return;
    }
    // 手势超时 → 累计清零（停顿后再滑算新手势）。newGesture 锁存到下次
    // 唤出：新手势的第一笔 fast 采样往往累计未达标（< FLICK_ACCUM_PX），
    // 不唤出；若不锁存，第二笔达标时已判为「同手势」，方向锁死不换钮。
    const newGesture = now - this._flickLastTs > FLICK_GESTURE_WINDOW_MS;
    if (newGesture) {
      this._flickAccum = 0;
      this._flickAccumDir = 0;
      this._flickNewGesture = true;
    }
    if (this._lastTop !== null && now - this._lastTs <= FLICK_SAMPLE_WINDOW_MS) {
      const dt = Math.max(1, now - this._lastTs);
      const delta = top - this._lastTop;
      const fast = Math.abs(delta) / dt >= SCROLL_JUMP_FLICK_VELOCITY;
      if (fast) {
        const dir = Math.sign(delta);
        if (this._flickAccumDir === dir) this._flickAccum += Math.abs(delta);
        else {
          this._flickAccumDir = dir;
          this._flickAccum = Math.abs(delta);
        }
        this._flickDelta = delta;
        this._flickLastTs = now;
      }
      // 低于阈值：不累计也不清零（快刷中的短暂降速不打断手势），
      // 但反向位移清零
      else if (Math.sign(delta) !== 0 && Math.sign(delta) !== this._flickAccumDir) {
        this._flickAccum = 0;
        this._flickAccumDir = 0;
      }
    }
    this._lastTop = top;
    this._lastTs = now;
    const flickedNow = this._flickAccum >= FLICK_ACCUM_PX;
    this.refresh(flickedNow, this._flickNewGesture);
    if (flickedNow) this._flickNewGesture = false; // 唤出即消耗
  }

  private _scheduleHide(): void {
    this._clearHideTimer();
    this._hideTimer = window.setTimeout(() => {
      this._hideTimer = undefined;
      // 停手后收起；若中途又有快滑，refresh(flicked=true) 会重新唤出
      if (this.showTop || this.showBottom) {
        this.showTop = false;
        this.showBottom = false;
        this.host.requestUpdate();
      }
    }, this._opts.hideAfterMs ?? 1200);
  }

  private _clearHideTimer(): void {
    if (this._hideTimer !== undefined) {
      window.clearTimeout(this._hideTimer);
      this._hideTimer = undefined;
    }
  }
}

/** FAB 样式片段 —— 消费方拼进自己的 static styles。
 *  提供两种定位方式：
 *  1. .scroll-jump-anchor（sticky 锚点）—— 作为滚动内容的最后一个子元素
 *     渲染（height:0 不占布局），FAB 固定在滚动视口右下角不随内容滚走。
 *     适用：md-viewer :host、preview-pane .body（自身即滚动容器）。
 *  2. absolute 覆盖 —— 消费方自行给 .scroll-jump-fabs 加 position 规则。
 *     适用：已无（cm-editor 用 CM6 内核滚动，不再需要 FAB 覆盖层）。 */
export const scrollJumpFabStyles = css`
  .scroll-jump-anchor {
    position: sticky;
    bottom: var(--cortex-space-3);
    height: 0;
    display: flex;
    justify-content: flex-end;
    align-items: flex-start;  /* height:0 容器防止 stretch 压扁按钮组 */
    z-index: var(--cortex-z-base);
  }
  .scroll-jump-anchor .scroll-jump-fabs {
    /* height:0 锚点：把按钮组整体上移到锚点线之上（translate 不影响滚动范围） */
    transform: translateY(-100%);
    padding-right: var(--cortex-space-1);
  }
  .scroll-jump-fabs {
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: var(--cortex-space-2);
    /* 容器可能覆盖在文本上方：默认不拦截指针，仅按钮本体可点 */
    pointer-events: none;
  }
  .scroll-jump-fab {
    pointer-events: auto;
    width: 32px;
    height: 32px;
    padding: 0;
    border-radius: 50%;
    border: 1px solid var(--cortex-border);
    background: var(--cortex-surface);
    color: var(--cortex-text-muted);
    box-shadow: var(--cortex-shadow-md);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 16px;
    cursor: pointer;
    touch-action: manipulation;
    transition: background 0.15s, color 0.15s, border-color 0.15s;
  }
  .scroll-jump-fab:hover {
    background: var(--cortex-primary-soft);
    color: var(--cortex-primary);
    border-color: var(--cortex-primary);
  }
  /* 禁用态（匹配导航零匹配时置灰，2026-09-28 匹配导航决议） */
  .scroll-jump-fab:disabled {
    opacity: 0.4;
    cursor: default;
  }
  .scroll-jump-fab:disabled:hover {
    background: var(--cortex-surface);
    color: var(--cortex-text-muted);
    border-color: var(--cortex-border);
  }
  .scroll-jump-fab:focus-visible {
    outline: none;
    box-shadow: var(--cortex-focus-ring);
  }
`;

/** 渲染悬浮按钮组（都不该显示时返回 null）。 */
export function renderScrollJumpFabs(ctrl: ScrollJumpController) {
  if (!ctrl.showTop && !ctrl.showBottom) return null;
  return html`
    <div class="scroll-jump-fabs">
      ${ctrl.showTop
        ? html`<button
            class="scroll-jump-fab"
            type="button"
            aria-label="跳转到第一行"
            title="跳转到第一行"
            @click=${() => ctrl.jumpTop()}
          ><doclens-icon name="arrow-up-to-line"></doclens-icon></button>`
        : null}
      ${ctrl.showBottom
        ? html`<button
            class="scroll-jump-fab"
            type="button"
            aria-label="跳转到最后一行"
            title="跳转到最后一行"
            @click=${() => ctrl.jumpBottom()}
          ><doclens-icon name="arrow-down-to-line"></doclens-icon></button>`
        : null}
    </div>
  `;
}
