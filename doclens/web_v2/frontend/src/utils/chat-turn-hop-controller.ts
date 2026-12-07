import type { ReactiveController, ReactiveControllerHost } from "lit";
import { isCoarsePointer } from "./device";

/** 两指同向滑动触发阈值（px，沿滑动主轴的累计位移）。
 *  下拉刷新 arm 阈值为 8px；这里取 3 倍防两指点按误触。 */
export const TURN_HOP_THRESHOLD = 24;
/** 两指位移方向一致性容差：两指各自位移的差 ≤ 该值视为「同向并拢」；
 *  反向分离（pinch）或一指乱动 → 不触发。 */
export const TURN_HOP_SAME_DIR_SLOP = 24;
/** 落位后用户气泡顶边距消息区顶部的呼吸位（px）。 */
export const TURN_HOP_TOP_GAP = 12;
/** 移动端视口断点（与 pull-to-refresh 的 PTR_MOBILE_QUERY 一致）。 */
const TURN_HOP_MOBILE_QUERY = "(max-width: 1023px)";

/** 回合跳转宿主协议：chat-stream 实现，controller 经 capability check 消费。 */
export interface TurnHopHost extends HTMLElement {
  /** 跳转执行：宿主负责算锚点、瞬跳、脱离粘滞。
   *  dir = +1 下一回合 / -1 上一回合（中途下滑先回本回合起点的语义
   *  由宿主按视口位置判定，controller 不懂「回合」）。 */
  hopTurn(dir: -1 | 1): void;
}

/**
 * 回合跳转（Turn Hop）手势控制器——手机端两指同向滑动在对话回合间步进，
 * 目标回合的用户提问置顶。
 *
 * 语义（2026-12-06 决议，见 CONTEXT.md「回合跳转」）：
 * - 上滑 = 下一回合；下滑 = 上一回合
 * - 一次手势只跳一步：触发后锁定到两指全部抬起
 * - 触发后手势被吞掉（preventDefault，不落回原生滚动）；阈值以下放手 →
 *   释放，不干预原生滚动
 *
 * 与邻居的边界：
 * - ≠ 下拉刷新（PullToRefreshController，单指 + 仅 initial 态；chat focus 态
 *   已 canRefresh()=false，两指手势不会与之抢顶部手势）
 * - ≠ 双指缩放（pinch-gesture.ts，两指反向分离；本手势要求同向）
 * - ≠ 三钮组（桌面回顶/回底；移动端本就是手势导航、按钮组隐藏）
 *
 * 仅粗指针设备 + 移动端断点生效；桌面端触控板双指滑动派发 wheel 事件，
 * 不进 touch 链路，自然不触发（有意不接管桌面滚动）。
 */
export class ChatTurnHopController implements ReactiveController {
  private _state: "idle" | "tracking" | "locked" = "idle";
  private _startY: [number, number] = [0, 0];
  private _startX: [number, number] = [0, 0];

  constructor(
    private host: ReactiveControllerHost & TurnHopHost,
    private _onHop: (dir: -1 | 1) => void,
  ) {
    this.host.addController(this);
  }

  hostConnected() {
    this.host.addEventListener("touchstart", this._onTouchStart, {
      passive: true,
    });
  }

  hostDisconnected() {
    this.host.removeEventListener("touchstart", this._onTouchStart);
    this._detachTracking();
    this._reset();
  }

  /** 手势起点是否在宿主内（两指都在消息区上）。target 在 shadow DOM 内
   *  时是 shadow 内部节点，host.contains() 不穿透 shadow boundary → 用
   *  composedPath 判定（真实设备上必走这条路；jsdom 测试 target 为宿主自身）。 */
  private _inHost(e: TouchEvent): boolean {
    if (typeof e.composedPath === "function") {
      const path = e.composedPath();
      if (path.length > 0) return path.includes(this.host);
    }
    return this.host.contains(e.target as Node | null);
  }

  /** 粗指针 + 移动端断点（桌面触屏笔记本的窄窗口同样算移动）。 */
  private _isMobile(): boolean {
    return (
      typeof window.matchMedia === "function" &&
      window.matchMedia(TURN_HOP_MOBILE_QUERY).matches &&
      isCoarsePointer()
    );
  }

  private _onTouchStart = (e: TouchEvent): void => {
    // 两指落下时浏览器会再派发一次 touchstart（touches=2）；单指不进本链路。
    // 合成事件可能无 touches（既有 spec 裸派发 touchstart）→ 视同非两指。
    const touches = e.touches;
    if (!touches || touches.length !== 2) return;
    if (this._state !== "idle") return;
    if (!this._isMobile()) return;
    if (!this._inHost(e)) return;
    const [a, b] = e.touches;
    this._startX = [a.clientX, b.clientX];
    this._startY = [a.clientY, b.clientY];
    this._state = "tracking";
    document.addEventListener("touchmove", this._onTouchMove, {
      passive: false,
    });
    document.addEventListener("touchend", this._onTouchEnd);
    document.addEventListener("touchcancel", this._onTouchEnd);
  };

  private _onTouchMove = (e: TouchEvent): void => {
    if (this._state !== "tracking" && this._state !== "locked") return;
    if (this._state === "locked") {
      // 已触发：吞掉后续 move（不落回原生滚动），等抬指
      if (e.cancelable) e.preventDefault();
      return;
    }
    const touches = e.touches;
    if (!touches || touches.length !== 2) {
      this._release();
      return;
    }
    const dxA = touches[0].clientX - this._startX[0];
    const dxB = touches[1].clientX - this._startX[1];
    const dyA = touches[0].clientY - this._startY[0];
    const dyB = touches[1].clientY - this._startY[1];
    // 两指须同向并拢：位移差超容差（pinch 反向分离 / 一指乱动）→ 放弃
    if (Math.abs(dyA - dyB) > TURN_HOP_SAME_DIR_SLOP) {
      this._release();
      return;
    }
    // 横滑为主 → 放弃，交还原生滚动
    const dy = (dyA + dyB) / 2;
    const dx = (dxA + dxB) / 2;
    if (Math.abs(dx) > Math.abs(dy)) return;
    if (Math.abs(dy) < TURN_HOP_THRESHOLD) return;
    // 触发：上滑（dy<0）= 下一回合；下滑 = 上一回合
    if (e.cancelable) e.preventDefault();
    this._state = "locked";
    this._onHop(dy < 0 ? 1 : -1);
  };

  private _onTouchEnd = (e: TouchEvent): void => {
    // 还有手指在屏上（两指先后抬起）→ 继续锁定，直到全部抬起
    if (e.touches && e.touches.length > 0) return;
    this._release();
  };

  private _release(): void {
    this._detachTracking();
    this._reset();
  }

  private _detachTracking(): void {
    document.removeEventListener("touchmove", this._onTouchMove);
    document.removeEventListener("touchend", this._onTouchEnd);
    document.removeEventListener("touchcancel", this._onTouchEnd);
  }

  private _reset(): void {
    this._state = "idle";
  }
}
