import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fixture } from "@open-wc/testing";
import { html } from "lit";
import "../src/components/chat-stream";
import "../src/components/chat-message";
import { ChatStream } from "../src/components/chat-stream";
import {
  TURN_HOP_THRESHOLD,
  TURN_HOP_TOP_GAP,
} from "../src/utils/chat-turn-hop-controller";

/** 回合跳转（Turn Hop，2026-12-06）：手机端两指同向滑动在回合间步进，
 *  用户提问置顶。controller 只管手势判定；锚点/落位在 chat-stream.hopTurn。
 *  jsdom 无布局，getBoundingClientRect / scrollTop 全 stub。 */

type TouchLike = { clientX: number; clientY: number };

function touchEvent(
  type: "touchstart" | "touchmove" | "touchend" | "touchcancel",
  touches: TouchLike[],
  target: EventTarget,
): TouchEvent {
  const ev = new Event(type, {
    bubbles: true,
    composed: true, // 真实 TouchEvent 天然穿透 shadow boundary
    cancelable: true,
  }) as TouchEvent;
  Object.defineProperty(ev, "touches", { value: touches });
  Object.defineProperty(ev, "target", { value: target });
  return ev;
}

/** 模拟移动端：窄视口 + 粗指针。 */
function stubMobile(): void {
  vi.spyOn(window, "matchMedia").mockImplementation((q: string) => ({
    matches: q.includes("1023px") || q.includes("coarse"),
    media: q,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }) as unknown as MediaQueryList);
}

const nodes = (n: number) =>
  Array.from({ length: n }, (_, i) => ({
    type: "message" as const,
    message: {
      role: (i % 2 === 0 ? "user" : "assistant") as "user" | "assistant",
      content: `m${i}`,
    },
  }));

/** stub 几何：消息区 top=0；锚点 i 的视口相对位置 = tops[i] - scrollTop。 */
function stubGeometry(el: ChatStream, tops: number[], initialTop = 0): void {
  let top = initialTop;
  Object.defineProperty(el, "scrollTop", {
    configurable: true,
    get: () => top,
    set: (v: number) => { top = v; },
  });
  el.getBoundingClientRect = () => ({ top: 0 }) as DOMRect;
  const anchors = el.turnAnchors();
  expect(anchors.length).toBe(tops.length);
  anchors.forEach((a, i) => {
    a.getBoundingClientRect = () => ({ top: tops[i] - top }) as DOMRect;
  });
}

describe("Turn Hop gesture (ChatTurnHopController)", () => {
  beforeEach(stubMobile);
  afterEach(() => {
    // 用例间卫生：上一用例若停在 locked 态，controller 仍在 document 上挂
    // touchmove 监听，会吞掉下一用例的手势——统一抬指释放。
    document.dispatchEvent(touchEvent("touchend", [], document));
    vi.restoreAllMocks();
  });

  it("two-finger same-direction swipe up fires hop(+1)", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    const spy = vi.spyOn(el, "hopTurn");
    el.dispatchEvent(touchEvent("touchstart", [{ clientX: 100, clientY: 300 }, { clientX: 200, clientY: 310 }], el));
    const mv = touchEvent("touchmove", [{ clientX: 100, clientY: 300 - TURN_HOP_THRESHOLD }, { clientX: 200, clientY: 310 - TURN_HOP_THRESHOLD }], el);
    el.dispatchEvent(mv);
    expect(spy).toHaveBeenCalledWith(1);
    expect(mv.defaultPrevented).toBe(true);
  });

  it("swipe down fires hop(-1)", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    const spy = vi.spyOn(el, "hopTurn");
    el.dispatchEvent(touchEvent("touchstart", [{ clientX: 100, clientY: 100 }, { clientX: 200, clientY: 110 }], el));
    el.dispatchEvent(touchEvent("touchmove", [{ clientX: 100, clientY: 100 + TURN_HOP_THRESHOLD }, { clientX: 200, clientY: 110 + TURN_HOP_THRESHOLD }], el));
    expect(spy).toHaveBeenCalledWith(-1);
  });

  it("below threshold does not fire and is not preventDefault", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    const spy = vi.spyOn(el, "hopTurn");
    el.dispatchEvent(touchEvent("touchstart", [{ clientX: 100, clientY: 300 }, { clientX: 200, clientY: 310 }], el));
    const mv = touchEvent("touchmove", [{ clientX: 100, clientY: 300 - 10 }, { clientX: 200, clientY: 310 - 10 }], el);
    el.dispatchEvent(mv);
    expect(spy).not.toHaveBeenCalled();
    expect(mv.defaultPrevented).toBe(false);
  });

  it("pinch (fingers moving apart) does not fire", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    const spy = vi.spyOn(el, "hopTurn");
    el.dispatchEvent(touchEvent("touchstart", [{ clientX: 100, clientY: 200 }, { clientX: 200, clientY: 200 }], el));
    // 反向分离：指 A 上移、指 B 下移 → 中点位移为 0 且位移差大
    el.dispatchEvent(touchEvent("touchmove", [{ clientX: 100, clientY: 150 }, { clientX: 200, clientY: 250 }], el));
    expect(spy).not.toHaveBeenCalled();
  });

  it("one gesture = one hop: locked until all fingers lift", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    const spy = vi.spyOn(el, "hopTurn");
    el.dispatchEvent(touchEvent("touchstart", [{ clientX: 100, clientY: 300 }, { clientX: 200, clientY: 310 }], el));
    el.dispatchEvent(touchEvent("touchmove", [{ clientX: 100, clientY: 260 }, { clientX: 200, clientY: 270 }], el));
    // 继续滑：锁定，不二次触发
    const mv2 = touchEvent("touchmove", [{ clientX: 100, clientY: 100 }, { clientX: 200, clientY: 110 }], el);
    el.dispatchEvent(mv2);
    expect(spy).toHaveBeenCalledTimes(1);
    expect(mv2.defaultPrevented).toBe(true);
    // 一指抬起（touches=1）→ 仍需全部抬起才解锁；全部抬起后再来一手势
    el.dispatchEvent(touchEvent("touchend", [{ clientX: 100, clientY: 100 }], el));
    el.dispatchEvent(touchEvent("touchend", [], el));
    el.dispatchEvent(touchEvent("touchstart", [{ clientX: 100, clientY: 300 }, { clientX: 200, clientY: 310 }], el));
    el.dispatchEvent(touchEvent("touchmove", [{ clientX: 100, clientY: 260 }, { clientX: 200, clientY: 270 }], el));
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it("works when touch target is inside shadow DOM (real-device path)", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    const spy = vi.spyOn(el, "hopTurn");
    // 真实设备：target 是 shadow 内部节点（chat-message 气泡），
    // host.contains() 对它返回 false——须靠 composedPath 判定
    const inner = el.turnAnchors()[0].shadowRoot?.firstElementChild ?? el.turnAnchors()[0];
    inner.dispatchEvent(touchEvent("touchstart", [{ clientX: 100, clientY: 300 }, { clientX: 200, clientY: 310 }], inner));
    inner.dispatchEvent(touchEvent("touchmove", [{ clientX: 100, clientY: 260 }, { clientX: 200, clientY: 270 }], inner));
    expect(spy).toHaveBeenCalledWith(1);
  });

  it("not on desktop (fine pointer)", async () => {
    vi.spyOn(window, "matchMedia").mockImplementation((q: string) => ({
      matches: false, media: q,
    }) as unknown as MediaQueryList);
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    const spy = vi.spyOn(el, "hopTurn");
    el.dispatchEvent(touchEvent("touchstart", [{ clientX: 100, clientY: 300 }, { clientX: 200, clientY: 310 }], el));
    el.dispatchEvent(touchEvent("touchmove", [{ clientX: 100, clientY: 260 }, { clientX: 200, clientY: 270 }], el));
    expect(spy).not.toHaveBeenCalled();
  });
});

describe("chat-stream.hopTurn landing", () => {
  beforeEach(stubMobile);
  afterEach(() => vi.restoreAllMocks());

  it("anchors = live user messages only", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    expect(el.turnAnchors().length).toBe(3);
    expect(el.turnAnchors().every((a) => a.getAttribute("role") === "user")).toBe(true);
  });

  it("swipe up from bottom (pinned) lands on next turn with user bubble on top", async () => {
    // 三回合，锚点绝对位置 0 / 1000 / 2000；视口在底部 scrollTop=1900 →
    // 本回合 = 第 2 回合（2000-1900=100 在视口下方 → current 取第 1 回合？）
    // 视口顶 1900 落在第 1 回合（1000）与第 2 回合（2000）之间 → current=1，
    // 下一回合 = 第 2 回合 → 落位 scrollTop = 2000 - GAP
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    stubGeometry(el, [0, 1000, 2000], 1900);
    el.hopTurn(1);
    expect(el.scrollTop).toBe(2000 - TURN_HOP_TOP_GAP);
    expect(el.pinned).toBe(false);
  });

  it("swipe down mid-turn first returns to current turn start", async () => {
    // 视口顶 1500 在第 1 回合中途（锚点 1000 已滚出视口上方）
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    stubGeometry(el, [0, 1000, 2000], 1500);
    el.hopTurn(-1);
    expect(el.scrollTop).toBe(1000 - TURN_HOP_TOP_GAP); // 回本回合起点，不是第 0 回合
  });

  it("swipe down at turn start goes to previous turn", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    // 视口顶恰在第 1 回合起点（1000 - GAP）
    stubGeometry(el, [0, 1000, 2000], 1000 - TURN_HOP_TOP_GAP);
    el.hopTurn(-1);
    // 落位 = 第 0 回合锚点 - GAP = -12（浏览器会钳到 0；stub 不钳，断言计算值）
    expect(el.scrollTop).toBe(0 - TURN_HOP_TOP_GAP);
  });

  it("swipe down at first turn start: no-op", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    stubGeometry(el, [0, 1000, 2000], 0);
    el.hopTurn(-1);
    expect(el.scrollTop).toBe(0);
  });

  it("swipe up at last turn: no-op", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(6)}></chat-stream>`) as ChatStream;
    stubGeometry(el, [0, 1000, 2000], 2000 - TURN_HOP_TOP_GAP);
    el.hopTurn(1);
    expect(el.scrollTop).toBe(2000 - TURN_HOP_TOP_GAP);
  });
});
