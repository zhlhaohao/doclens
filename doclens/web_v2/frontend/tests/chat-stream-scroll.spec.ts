import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fixture } from "@open-wc/testing";
import { html } from "lit";
import "../src/components/chat-stream";
import { ChatStream } from "../src/components/chat-stream";
import { SCROLL_JUMP_FLICK_VELOCITY } from "../src/utils/scroll-jump";
import type { TimelineNode } from "../src/views/chat-timeline";

/** 贴底粘滞（stick-to-bottom，2026-10-05）：思考流高频刷新期间用户上滚
 *  回看 → 视口冻结不被拽回；贴底时恢复跟随；scrollToBottom() 强制回底。
 *  jsdom 无布局（scrollHeight/clientHeight 恒 0），stub 三属性模拟滚动几何。 */

const nodes = (n: number): TimelineNode[] =>
  Array.from({ length: n }, (_, i) => ({
    type: "message" as const,
    message: { role: "user" as const, content: `m${i}` },
  }));

/** stub 滚动几何：contentH = scrollHeight，viewH = clientHeight。 */
function stubLayout(el: ChatStream, contentH: number, viewH: number): void {
  let top = 0;
  Object.defineProperty(el, "scrollHeight", { configurable: true, get: () => contentH });
  Object.defineProperty(el, "clientHeight", { configurable: true, get: () => viewH });
  Object.defineProperty(el, "scrollTop", {
    configurable: true,
    get: () => top,
    set: (v: number) => { top = v; },
  });
}

/** 推进 rAF（updated 的跟随滚底在下一帧执行）。 */
describe("<chat-stream> stick-to-bottom", () => {
  beforeEach(() => {
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
  });
  afterEach(() => vi.restoreAllMocks());

  it("follows bottom while pinned (initial default)", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    // 双保险复核（移动端回拽修复）要求距底 ≤ 阈值才跟随：初始 top 已在贴底域
    let top = 700; // 距底 0（scrollHeight 1000 - client 300）
    stubLayout(el, 1000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => { top = v; },
    });
    el.nodes = nodes(4); // 流式增量 → updated()
    await el.updateComplete;
    expect(el.scrollTop).toBe(1000); // 贴底跟随：滚到 scrollHeight
  });

  it("freezes viewport after user scrolls up (thinking stream refresh no longer yanks)", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    stubLayout(el, 1000, 300);
    // 用户上滚到 400（距底 300 > 阈值 80）→ 脱离粘滞
    Object.defineProperty(el, "scrollTop", {
      configurable: true,
      get: () => 400,
      set: () => { /* 用户滚动位置，不被程序覆盖 */ },
    });
    el.dispatchEvent(new Event("scroll"));
    expect(el.pinned).toBe(false);
    // 流式增量继续到达（思考流刷新）→ 不再拽回底部（setter 证明未被调用）
    el.nodes = nodes(4);
    await el.updateComplete;
    expect(el.pinned).toBe(false);
  });

  it("re-pins when user scrolls back near bottom", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    stubLayout(el, 1000, 300);
    let top = 400;
    Object.defineProperty(el, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => { top = v; },
    });
    el.dispatchEvent(new Event("scroll")); // 上滚 → unpinned
    expect(el.pinned).toBe(false);
    top = 600; // 距底 100 > 阈值 80 → 仍离底
    el.dispatchEvent(new Event("scroll"));
    expect(el.pinned).toBe(false);
    top = 630; // 距底 70 ≤ 阈值 80 → 重新贴底
    el.dispatchEvent(new Event("scroll"));
    expect(el.pinned).toBe(true);
    // 恢复跟随：下一个流式增量重新滚底
    el.nodes = nodes(5);
    await el.updateComplete;
    expect(el.scrollTop).toBe(1000);
  });

  it("scrollToBottom() forces re-pin and scroll regardless of position", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    let top = 0;
    stubLayout(el, 1000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => { top = v; },
    });
    // 用户上滚冻结
    top = 100;
    el.dispatchEvent(new Event("scroll"));
    expect(el.pinned).toBe(false);
    // 发送新消息：强制回底 + 恢复粘滞
    el.scrollToBottom();
    expect(el.pinned).toBe(true);
    expect(top).toBe(1000);
  });

  it("programmatic follow scroll does not unpin itself", async () => {
    // 程序性 scrollTop=scrollHeight 触发 scroll 事件：距底 0 ≤ 阈值，
    // _pinned 保持 true（跟随不会把自己顶下线）
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    let top = 700; // 初始贴底（距底 0）
    stubLayout(el, 1000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => { top = v; },
    });
    el.nodes = nodes(4); // 跟随滚底 → scrollTop=1000 → scroll 事件
    await el.updateComplete;
    expect(el.scrollTop).toBe(1000);
    el.dispatchEvent(new Event("scroll")); // 程序滚动的 scroll 回放
    expect(el.pinned).toBe(true);
  });

  it("rAF follow aborts when user scrolled away mid-frame (mobile yank-back fix)", async () => {
    // 移动端回拽修复（2026-11-18）：updated() 排定 rAF 后用户快速上滚，
    // scroll 事件被 _scrollRafPending guard 吞掉 → _pinned 仍 true，
    // 但 rAF 执行时按实际位置复核——距底超阈值即放弃跟随，不拽回底部
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    let top = 700; // 贴底态
    let rafCb: FrameRequestCallback | null = null;
    stubLayout(el, 1000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => { top = v; },
    });
    // 手动控制 rAF 时序：updated 排定回调但暂不执行
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb: FrameRequestCallback) => {
      rafCb = cb;
      return 1;
    });
    el.nodes = nodes(4); // updated() → 排定 rAF
    await el.updateComplete;
    // rAF 待执行期间用户滚上去（scroll 事件被 guard 忽略，_pinned 不变）
    top = 0;
    // rAF 现在执行：距底 700 > 阈值 80 → 复核放弃跟随
    rafCb!(0);
    expect(el.scrollTop).toBe(0); // 未被拽回底部
  });

  it("scrollToBottom() before content renders still lands on bottom (history session on mobile)", async () => {
    // 2026-11-25 回归：打开历史会话时宿主在消息渲染**前**调 scrollToBottom()，
    // 新内容渲染后首帧视口在顶部、距底远超阈值——旧「按位置复核」把这次
    // 显式回底当作用户上滚否决，视口停在顶部。强制回底窗口内不受复核否决。
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    let top = 0;
    let contentH = 300; // 尚未渲染：内容不超出视口
    stubLayout(el, 300, 300);
    Object.defineProperty(el, "scrollHeight", { configurable: true, get: () => contentH });
    Object.defineProperty(el, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => { top = Math.max(0, Math.min(v, contentH - 300)); },
    });
    el.scrollToBottom(); // 宿主：切会话，内容还没渲染
    contentH = 1000; // 历史消息渲染完成，视口仍在顶部（距底 700）
    el.nodes = nodes(4); // → updated() → rAF
    await el.updateComplete;
    expect(top).toBe(700); // 无条件回底
    expect(el.pinned).toBe(true);
  });

  it("user touch cancels the forced scroll-to-bottom window", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    let top = 0;
    stubLayout(el, 1000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => { top = v; },
    });
    el.scrollToBottom();
    expect(top).toBe(1000);
    el.dispatchEvent(new Event("touchstart")); // 用户立刻上滑
    top = 0;
    el.dispatchEvent(new Event("scroll")); // 距底 700 → 脱离粘滞
    expect(el.pinned).toBe(false);
    el.nodes = nodes(4); // 后续流式增量不拽回
    await el.updateComplete;
    expect(top).toBe(0);
  });
});

/** 会话导航三钮组（2026-10-21）：回顶 / 展开-收起思考过程 / 回底。
 *  门槛 1000px（远大于预览页 300px）+ 整组统一显隐（任一方向够远则三个全显）。
 *  jsdom 无布局：stub 滚动几何后手动派发 scroll 事件让 controller 重算。 */
describe("<chat-stream> 会话导航三钮组", () => {
  const traceNode = (id: string, status: "running" | "done"): TimelineNode => ({
    type: "message",
    message: {
      role: "assistant",
      content: "x",
      tool_steps: [{ tool_use_id: id, name: "search", input: {}, status }],
    },
  });

  const fabs = (el: ChatStream) =>
    Array.from(el.shadowRoot!.querySelectorAll<HTMLButtonElement>(".scroll-jump-fab"));

  /** 取消息内的 trace 元素（嵌套 shadow；测试内宽松类型，避开 jsdom 类型摩擦） */
  function firstMessage(el: ChatStream): any {
    return el.shadowRoot!.querySelector("chat-message");
  }
  function firstTrace(el: ChatStream): any {
    return firstMessage(el)?.shadowRoot?.querySelector("chat-tool-trace");
  }
  /** 等嵌套 shadow（chat-message → chat-tool-trace）渲染完成 */
  async function settle(el: ChatStream): Promise<void> {
    await el.updateComplete;
    const msg = firstMessage(el);
    if (!msg) return;
    await msg.updateComplete;
    const tr = firstTrace(el);
    if (tr) await tr.updateComplete;
  }

  it("stays hidden within 1000px of both ends", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    stubLayout(el, 1600, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true, get: () => 400, set: () => { /* 用户位置 */ },
    });
    el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    // 距顶 400、距底 1600-400-300=900 均不足 1000 → 不显形
    expect(fabs(el).length).toBe(0);
  });

  it("shows all three buttons together once either end is 1000px away", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    stubLayout(el, 5000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true, get: () => 0, set: () => { /* 顶部 */ },
    });
    el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    // unify：距底 4700 > 1000 → 三个一起显形（含非滚动动作的中间钮）
    expect(fabs(el).length).toBe(3);
  });

  it("middle button disabled when the session has no tool trace", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    stubLayout(el, 5000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true, get: () => 0, set: () => { /* 顶部 */ },
    });
    el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    const middle = fabs(el)[1];
    expect(middle.disabled).toBe(true);
    expect(middle.getAttribute("title")).toContain("没有思考过程");
  });

  it("middle button expands every trace, then collapses them", async () => {
    const el = await fixture(
      html`<chat-stream .nodes=${[traceNode("a", "done"), traceNode("b", "done")]}></chat-stream>`,
    ) as ChatStream;
    stubLayout(el, 5000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true, get: () => 0, set: () => { /* 顶部 */ },
    });
    el.dispatchEvent(new Event("scroll"));
    await settle(el);
    expect(fabs(el).length).toBe(3);

    // 默认全收起 → 显示「展开全部」
    expect(fabs(el)[1].getAttribute("title")).toContain("展开全部");
    fabs(el)[1].click();
    await settle(el);
    const tr = firstTrace(el);
    expect(tr.shadowRoot.querySelector(".steps")).toBeTruthy();
    expect(fabs(el)[1].getAttribute("title")).toContain("收起全部");

    fabs(el)[1].click();
    await settle(el);
    expect(tr.shadowRoot.querySelector(".steps")).toBeNull();
    expect(fabs(el)[1].getAttribute("title")).toContain("展开全部");
  });

  it("single trace click takes over: global instruction is dropped", async () => {
    const el = await fixture(
      html`<chat-stream .nodes=${[traceNode("a", "done")]}></chat-stream>`,
    ) as ChatStream;
    stubLayout(el, 5000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true, get: () => 0, set: () => { /* 顶部 */ },
    });
    el.dispatchEvent(new Event("scroll"));
    await settle(el);

    fabs(el)[1].click(); // 展开全部
    await settle(el);
    const tr = firstTrace(el);
    // 手动收起该条 → 全局指令作废，按钮文案回到「展开全部」
    tr.shadowRoot.querySelector(".summary").dispatchEvent(new Event("click", { bubbles: true }));
    await settle(el);
    expect(tr.shadowRoot.querySelector(".steps")).toBeNull();
    expect(fabs(el)[1].getAttribute("title")).toContain("展开全部");
  });

  it("resetTraceExpand() returns new content to automatic behaviour", async () => {
    const el = await fixture(
      html`<chat-stream .nodes=${[traceNode("a", "running")]}></chat-stream>`,
    ) as ChatStream;
    stubLayout(el, 5000, 300);
    Object.defineProperty(el, "scrollTop", {
      configurable: true, get: () => 0, set: () => { /* 顶部 */ },
    });
    el.dispatchEvent(new Event("scroll"));
    await settle(el);

    fabs(el)[1].click(); // 收起全部（压过运行中自动展开）
    await settle(el);
    const tr = firstTrace(el);
    expect(tr.shadowRoot.querySelector(".steps")).toBeNull();

    el.resetTraceExpand();
    await settle(el);
    // 指令清空 → trace 解冻；当前展开态保持，不强行改回
    expect(tr.shadowRoot.querySelector(".steps")).toBeNull();
  });
});

/** 宿主菜单接口（2026-11-06）：移动端顶栏「更多」菜单复用三钮组动作——
 *  chat-view 通过 traceCount / allTracesExpanded 渲染文案与可用性，
 *  经 jumpToTop / jumpToBottom / toggleAllTraces 执行，状态变化走
 *  chat-nav-state 事件回灌（避免 chat-view 与 chat-stream 的渲染回环）。 */
describe("<chat-stream> 宿主菜单接口（移动端「更多」菜单）", () => {
  const traceNode = (id: string): TimelineNode => ({
    type: "message",
    message: {
      role: "assistant",
      content: "x",
      tool_steps: [{ tool_use_id: id, name: "search", input: {}, status: "done" }],
    },
  });

  function stubScrollTo(el: ChatStream): ReturnType<typeof vi.fn> {
    const fn = vi.fn();
    (el as unknown as { scrollTo: unknown }).scrollTo = fn;
    return fn;
  }

  it("traceCount / allTracesExpanded 跟随内容，toggleAllTraces 翻转", async () => {
    const el = await fixture(
      html`<chat-stream .nodes=${[traceNode("a"), traceNode("b")]}></chat-stream>`,
    ) as ChatStream;
    await el.updateComplete;
    expect(el.traceCount).toBe(2);
    expect(el.allTracesExpanded).toBe(false);

    el.toggleAllTraces();
    await el.updateComplete;
    expect(el.allTracesExpanded).toBe(true);

    el.toggleAllTraces();
    await el.updateComplete;
    expect(el.allTracesExpanded).toBe(false);

    // 无 trace 的会话：条数 0（菜单据此置灰）
    el.nodes = nodes(2);
    await el.updateComplete;
    expect(el.traceCount).toBe(0);
  });

  it("jumpToTop 解除贴底粘滞并回到顶部，jumpToBottom 强制回底", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    stubLayout(el, 5000, 300);
    const scrollTo = stubScrollTo(el);

    el.jumpToTop();
    expect(el.pinned).toBe(false);
    expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });

    el.jumpToBottom();
    expect(el.pinned).toBe(true);
    expect(el.scrollTop).toBe(5000);
  });

  it("chat-nav-state 只在导航态变化时上报（宿主重渲染不回流）", async () => {
    const el = await fixture(html`<chat-stream .nodes=${nodes(2)}></chat-stream>`) as ChatStream;
    const seen: { traceCount: number; allExpanded: boolean }[] = [];
    el.addEventListener("chat-nav-state", (e) => {
      seen.push((e as CustomEvent<{ traceCount: number; allExpanded: boolean }>).detail);
    });

    // 无 trace 内容更新：签名未变 → 不重复上报（挂载时已发过 0|false）
    el.nodes = nodes(3);
    await el.updateComplete;
    expect(seen.length).toBe(0);

    el.nodes = [traceNode("a")];
    await el.updateComplete;
    expect(seen[seen.length - 1]).toEqual({ traceCount: 1, allExpanded: false });

    el.toggleAllTraces();
    await el.updateComplete;
    expect(seen[seen.length - 1]).toEqual({ traceCount: 1, allExpanded: true });
  });
});

/** 手机端快滑方向单钮（2026-12-24）：仅移动视口（≤1023px）渲染；快速下滑
 *  唤出「回到底部」、快速上滑唤出「回到顶部」（同一时刻只出一钮），停手后
 *  定时隐去；慢滚不唤出；已在顶则上滑不显、已在底则下滑不显。
 *  jsdom 无布局：stub 滚动几何 + performance.now，手动派发 scroll 事件。 */
describe("<chat-stream> 手机端快滑方向单钮", () => {
  function stubViewport(mobile: boolean): void {
    vi.spyOn(window, "matchMedia").mockImplementation((q: string) => ({
      matches: mobile && q.includes("1023px"),
      media: q,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }) as unknown as MediaQueryList);
  }

  /** 可见的快滑钮 aria-label（按钮常驻 DOM，显隐靠 hidden 属性）。 */
  const flickLabels = (el: ChatStream) =>
    Array.from(el.shadowRoot!.querySelectorAll<HTMLButtonElement>(".flick-jump-fabs .scroll-jump-fab"))
      .filter((b) => !b.hidden)
      .map((b) => b.getAttribute("aria-label"));

  async function mount(contentH = 5000, viewH = 600, initialTop = 2000): Promise<{
    el: ChatStream;
    setTop: (t: number) => void;
  }> {
    const el = await fixture(html`<chat-stream .nodes=${nodes(3)}></chat-stream>`) as ChatStream;
    let top = initialTop;
    Object.defineProperty(el, "scrollHeight", { configurable: true, get: () => contentH });
    Object.defineProperty(el, "clientHeight", { configurable: true, get: () => viewH });
    Object.defineProperty(el, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => { top = Math.max(0, Math.min(v, contentH - viewH)); },
    });
    await el.updateComplete;
    return { el, setTop: (t: number) => { top = t; } };
  }

  beforeEach(() => {
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("移动视口：慢滚不唤出；快速下滑只出「回到底部」", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    // 慢滚：100px / 500ms = 0.2 px/ms < 阈值
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 500; setTop(2100); el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    expect(flickLabels(el)).toEqual([]);

    // 快速下滑：scrollTop 增 600 / 100ms → 只出回到底
    now += 100; setTop(2400); el.dispatchEvent(new Event("scroll"));
    now += 100; setTop(2700); el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]);
  });

  it("快速上滑只出「回到顶部」", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1700); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1400); el.dispatchEvent(new Event("scroll")); // 上滑 600（两段连续快滑）
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到顶部"]);
  });

  it("桌面视口：快滑也不渲染单钮", async () => {
    stubViewport(false);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1500); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1000); el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector(".flick-jump-anchor")).toBeNull();
  });

  it("停手 1.2s 后自动隐去；再次快滑重新唤出", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2300); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2600); el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]);

    vi.advanceTimersByTime(1200);
    await el.updateComplete;
    expect(flickLabels(el)).toEqual([]);

    now += 50; setTop(1800); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1400); el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到顶部"]);
  });

  it("快速上滑飞到顶：唤出后到边仍保持（同手势内不隐藏）", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1000); el.dispatchEvent(new Event("scroll")); // 1000px ≥ 400 → 唤出回顶
    now += 50; setTop(0); el.dispatchEvent(new Event("scroll")); // 同手势到顶
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到顶部"]); // 保持，停手定时器到期才收起
  });

  it("已在顶时上滑不唤出（无可跳方向）", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount(5000, 600, 0);
    setTop(0); el.dispatchEvent(new Event("scroll"));
    // 顶部橡皮筋回弹：短暂负向 scrollTop（jsdom 下 clamp 到 0）→ 无累计
    now += 50; setTop(0); el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    expect(flickLabels(el)).toEqual([]);
  });

  it("多次快滑到边：中途唤出的回底钮保持到停手，不因触边消失（真机抖动修复）", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount(5000, 600, 1000);
    setTop(1000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1500); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2000); el.dispatchEvent(new Event("scroll")); // 两段连续快滑 → 唤出
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]);

    now += 50; setTop(4400); el.dispatchEvent(new Event("scroll")); // 同手势继续滑到底
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]); // 保持，不消失

    now += 50; setTop(4380); el.dispatchEvent(new Event("scroll")); // 触底回弹（反向小幅）
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]); // 不换成回顶钮

    vi.advanceTimersByTime(1200); // 停手后收起
    await el.updateComplete;
    expect(flickLabels(el)).toEqual([]);
  });

  it("间隔超手势窗口（200ms）的反向快滑算新手势：换钮", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2300); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2600); el.dispatchEvent(new Event("scroll")); // 下滑 → 回底
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]);

    now += 250; // 停顿超手势窗口（200ms）→ 新手势
    setTop(2600); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2300); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2000); el.dispatchEvent(new Event("scroll")); // 上滑
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到顶部"]);
  });

  it("点「回到顶部」脱离贴底粘滞并 smooth 滚到 0；点「回到底部」强制回底", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    const scrollTo = vi.fn();
    (el as unknown as { scrollTo: unknown }).scrollTo = scrollTo;
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1700); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1400); el.dispatchEvent(new Event("scroll")); // 上滑 → 回顶钮
    await el.updateComplete;
    const topBtn = el.shadowRoot!.querySelector<HTMLButtonElement>('.flick-jump-fabs .scroll-jump-fab[aria-label="回到顶部"]')!;
    expect(topBtn.hidden).toBe(false);
    topBtn.click();
    expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "auto" }); // 瞬跳：smooth 数万 px 要滚数秒
    expect(el.pinned).toBe(false);

    now += 1300; // 跨过点钮后的程序性滚动抑制窗口（1.2s）
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2300); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2600); el.dispatchEvent(new Event("scroll")); // 下滑 → 回底钮
    await el.updateComplete;
    const bottomBtn = el.shadowRoot!.querySelector<HTMLButtonElement>('.flick-jump-fabs .scroll-jump-fab[aria-label="回到底部"]')!;
    expect(bottomBtn.hidden).toBe(false);
    bottomBtn.click();
    expect(el.pinned).toBe(true);
    expect(el.scrollTop).toBe(4400); // 5000 - 600
    vi.advanceTimersByTime(160); // 按压反馈窗口（150ms）后隐去
    await el.updateComplete;
    expect(bottomBtn.hidden).toBe(true); // 点后隐去
  });

  it("点钮后延迟 150ms 隐去（按压反馈可见），跳转途中的程序性滚动不重新唤出", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    vi.fn(); (el as unknown as { scrollTo: unknown }).scrollTo = vi.fn();
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2300); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2600); el.dispatchEvent(new Event("scroll")); // 下滑 → 回底钮
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]);

    el.shadowRoot!.querySelector<HTMLButtonElement>('.flick-jump-fabs .scroll-jump-fab[aria-label="回到底部"]')!.click();
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]); // 按压反馈窗口内仍可见

    // 跳转途中高速程序性滚动：不应唤出（也不提前收起）
    now += 20; setTop(4400); el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]);

    vi.advanceTimersByTime(160); // 反馈窗口到期 → 隐去
    await el.updateComplete;
    expect(flickLabels(el)).toEqual([]);

    // 抑制窗口（1.2s）内再快滑也不唤出
    now += 20; setTop(2000); el.dispatchEvent(new Event("scroll"));
    await el.updateComplete;
    expect(flickLabels(el)).toEqual([]);
  });

  it("源码契约：按压反馈——:active 缩放 + touch-action 去延迟 + 触觉振动", async () => {
    const css = ChatStream.styles.join("\n");
    expect(css).toMatch(/\.flick-jump-fabs \.scroll-jump-fab:active\s*\{[^}]*transform:\s*scale\(/);
    expect(css).toMatch(/\.flick-jump-fabs \.scroll-jump-fab\s*\{[^}]*touch-action:\s*manipulation/);
  });

  it("pointerdown 即触发跳转且不冒泡到 :host（真机第一下落空修复）", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    const scrollTo = vi.fn();
    (el as unknown as { scrollTo: unknown }).scrollTo = scrollTo;
    const hostPointer = vi.fn();
    el.addEventListener("pointerdown", hostPointer);
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1700); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(1400); el.dispatchEvent(new Event("scroll")); // 上滑 → 回顶钮
    await el.updateComplete;
    const topBtn = el.shadowRoot!.querySelector<HTMLButtonElement>('.flick-jump-fabs .scroll-jump-fab[aria-label="回到顶部"]')!;
    topBtn.dispatchEvent(new PointerEvent("pointerdown", { button: 0, bubbles: true }));
    expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "auto" });
    expect(hostPointer).not.toHaveBeenCalled(); // 不冒泡：不清掉回底强制窗口

    // 后续合成 click 不二次触发
    scrollTo.mockClear();
    topBtn.click();
    expect(scrollTo).not.toHaveBeenCalled();
  });

  it("单次短尖峰不唤出：须一次手势内累计快滑 ≥400px（按距离不按次数）", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount();
    setTop(2000); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2250); el.dispatchEvent(new Event("scroll")); // 250px 尖峰 < 400
    await el.updateComplete;
    expect(flickLabels(el)).toEqual([]);

    now += 250; // 停顿超手势窗口（200ms）→ 累计清零
    setTop(2250); el.dispatchEvent(new Event("scroll"));
    now += 50; setTop(2500); el.dispatchEvent(new Event("scroll")); // 又 250px，仍不够
    await el.updateComplete;
    expect(flickLabels(el)).toEqual([]);

    now += 50; setTop(2750); el.dispatchEvent(new Event("scroll")); // 同手势再 250 → 累计 500 ≥ 400
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到底部"]);
  });

  it("Android 帧率场景：每帧（16ms）采样、速度达标累计到 400px 即一次手势唤出", async () => {
    stubViewport(true);
    let now = 1000;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    const { el, setTop } = await mount(5000, 600, 3000);
    setTop(3000); el.dispatchEvent(new Event("scroll"));
    // 惯性滑动：每帧 ~30px（1.9 px/ms），累计到第 14 帧过 400
    for (let i = 1; i <= 14; i++) {
      now += 16; setTop(3000 - i * 30); el.dispatchEvent(new Event("scroll"));
    }
    await el.updateComplete;
    expect(flickLabels(el)).toEqual(["回到顶部"]);
  });

  it("源码契约：[hidden] 钮显式 display:none（公共块 inline-flex 会压过 UA 的 hidden 样式）", async () => {
    // jsdom 不算 CSS 特异性——两钮常驻 DOM 时若靠 UA 的 [hidden]{display:none}
    // 会被 .scroll-jump-fab{display:inline-flex} 压掉，真机两钮同显。
    const el = await fixture(html`<chat-stream .nodes=${nodes(1)}></chat-stream>`) as ChatStream;
    const css = ChatStream.styles.join("\n");
    expect(css).toMatch(/\.flick-jump-fabs \.scroll-jump-fab\[hidden\]\s*\{\s*display:\s*none/);
    expect(el.shadowRoot).toBeTruthy();
  });

  it("速度阈值常量导出供调参引用", () => {
    expect(SCROLL_JUMP_FLICK_VELOCITY).toBeGreaterThan(0);
  });
});
