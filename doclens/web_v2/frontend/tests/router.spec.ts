import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import {
  parseHash,
  VIEW_TO_HASH,
  HASH_TO_VIEW,
  DEFAULT_VIEW,
} from "../src/router/route-map";
import { router, focusHistory, registerLayerExit } from "../src/router/router";
import { store, actions, INITIAL_STATE } from "../src/state/store";

/** 测试夹具：每个用例前重置 router / location.hash / store 单例。 */
function resetLocationHash() {
  // jsdom 支持通过 history.replaceState 改 hash，且不会触发 hashchange
  const url = new URL(window.location.href);
  url.hash = "";
  window.history.replaceState(null, "", url);
}

beforeEach(() => {
  router._reset();
  resetLocationHash();
  store.setState({ ...INITIAL_STATE });
});

describe("route-map", () => {
  it("VIEW_TO_HASH covers all 7 views", () => {
    expect(Object.keys(VIEW_TO_HASH).sort()).toEqual(
      ["automation", "chat", "diary", "files", "login", "search", "settings"].sort(),
    );
  });

  it("HASH_TO_VIEW is the inverse of VIEW_TO_HASH", () => {
    for (const [view, hash] of Object.entries(VIEW_TO_HASH)) {
      expect(HASH_TO_VIEW[hash]).toBe(view);
    }
  });

  it("DEFAULT_VIEW is 'search'", () => {
    expect(DEFAULT_VIEW).toBe("search");
  });
});

describe("parseHash", () => {
  it("returns the matching ViewId for each known hash", () => {
    expect(parseHash("#/search")).toBe("search");
    expect(parseHash("#/chat")).toBe("chat");
    expect(parseHash("#/files")).toBe("files");
    expect(parseHash("#/settings")).toBe("settings");
    expect(parseHash("#/automation")).toBe("automation");
    expect(parseHash("#/login")).toBe("login");
    expect(parseHash("#/diary")).toBe("diary");
  });

  it("returns null for empty string", () => {
    expect(parseHash("")).toBeNull();
  });

  it("returns null for unknown hash", () => {
    expect(parseHash("#/foobar")).toBeNull();
    expect(parseHash("#/chat/abc")).toBeNull(); // 未来子路径也算未知
  });

  it("tolerates future query string after the path", () => {
    expect(parseHash("#/search?foo=bar")).toBe("search");
    expect(parseHash("#/chat?sessionId=abc")).toBe("chat");
  });
});

describe("router.current", () => {
  it("returns the view matching current hash", () => {
    window.history.replaceState(null, "", "#/files");
    expect(router.current()).toBe("files");
  });

  it("falls back to DEFAULT_VIEW when hash is empty", () => {
    expect(router.current()).toBe("search");
  });

  it("falls back to DEFAULT_VIEW when hash is invalid", () => {
    window.history.replaceState(null, "", "#/nope");
    expect(router.current()).toBe("search");
  });
});

describe("router.init", () => {
  it("sets hash to #/search via replaceState when hash is empty", () => {
    router.init();
    expect(window.location.hash).toBe("#/search");
    expect(store.getState().view).toBe("search");
  });

  it("keeps valid hash unchanged and syncs store", () => {
    window.history.replaceState(null, "", "#/chat");
    router.init();
    expect(window.location.hash).toBe("#/chat");
    expect(store.getState().view).toBe("chat");
  });

  it("rewrites invalid hash to #/search and renders search", () => {
    window.history.replaceState(null, "", "#/foobar");
    router.init();
    expect(window.location.hash).toBe("#/search");
    expect(store.getState().view).toBe("search");
  });

  it("subscribes hashchange listener only once on repeated init", () => {
    const spy = vi.spyOn(window, "addEventListener");
    router.init();
    router.init();
    router.init();
    const hashchangeCalls = spy.mock.calls.filter(
      ([type]) => type === "hashchange",
    );
    expect(hashchangeCalls.length).toBe(1);
    spy.mockRestore();
  });

  it("updates store.view when hashchange fires", async () => {
    router.init();
    expect(store.getState().view).toBe("search");
    // 模拟用户/外部修改 hash（jsdom 会异步派发 hashchange）
    window.location.hash = "#/chat";
    await vi.waitFor(() => expect(store.getState().view).toBe("chat"));
  });

  it("fallbackView：hash 为空时用作恢复视图并物化 URL", () => {
    router.init("diary");
    expect(window.location.hash).toBe("#/diary");
    expect(store.getState().view).toBe("diary");
  });

  it("URL 显式 hash 优先于 fallbackView", () => {
    window.history.replaceState(null, "", "#/chat");
    router.init("diary");
    expect(store.getState().view).toBe("chat");
  });

  it("非法 hash 也优先 fallbackView（覆盖 DEFAULT_VIEW）", () => {
    window.history.replaceState(null, "", "#/foobar");
    router.init("files");
    expect(window.location.hash).toBe("#/files");
    expect(store.getState().view).toBe("files");
  });
});

describe("router.navigate", () => {
  it("updates hash and store when navigating to a different view", async () => {
    router.init();
    expect(store.getState().view).toBe("search");

    router.navigate("chat");
    // jsdom 异步派发 hashchange
    await vi.waitFor(() => {
      expect(window.location.hash).toBe("#/chat");
      expect(store.getState().view).toBe("chat");
    });
  });

  it("is a no-op when navigating to the current view", () => {
    router.init();
    expect(window.location.hash).toBe("#/search");

    const setStateSpy = vi.spyOn(store, "setState");
    router.navigate("search");
    // hash 未变 → 浏览器不发 hashchange → store.setState 不应被 navigate 间接触发
    // （setState 可能被其他订阅者调用，这里只验证没产生 view 相关的 setState）
    const viewSetCalls = setStateSpy.mock.calls.filter(
      ([patch]) => patch && typeof patch === "object" && "view" in patch,
    );
    expect(viewSetCalls.length).toBe(0);
    expect(window.location.hash).toBe("#/search");
    setStateSpy.mockRestore();
  });

  it("resyncs store when store.view drifted from current hash", () => {
    // 回归：业务代码绕过 router 直接 setView（如技能对话旧实现），hash 停在
    // 原视图；之后点该 tab 时旧实现因 hash 未变提前 return，表现为无响应
    router.init();
    expect(window.location.hash).toBe("#/search");
    actions.setView("chat");
    expect(store.getState().view).toBe("chat");
    expect(window.location.hash).toBe("#/search");

    router.navigate("search");
    expect(store.getState().view).toBe("search");
    expect(window.location.hash).toBe("#/search");
  });

  it("supports browser back via history by leaving a trail", async () => {
    router.init();
    router.navigate("chat");
    await vi.waitFor(() => expect(store.getState().view).toBe("chat"));
    router.navigate("files");
    await vi.waitFor(() => expect(store.getState().view).toBe("files"));

    // 后退一步：应回到 chat
    window.history.back();
    await vi.waitFor(() => {
      expect(window.location.hash).toBe("#/chat");
      expect(store.getState().view).toBe("chat");
    });
  });
});

describe("router.lastMain", () => {
  it("defaults to DEFAULT_VIEW before any navigation", () => {
    expect(router.lastMain()).toBe("search");
  });

  it("tracks the last non-settings view across navigations", async () => {
    router.init();
    router.navigate("chat");
    await vi.waitFor(() => expect(store.getState().view).toBe("chat"));
    router.navigate("settings");
    await vi.waitFor(() => expect(store.getState().view).toBe("settings"));
    // 进入设置页后，返回目标仍是 chat
    expect(router.lastMain()).toBe("chat");
  });

  it("does not treat login as a main view", async () => {
    router.init();
    router.navigate("diary");
    await vi.waitFor(() => expect(store.getState().view).toBe("diary"));
    router.navigate("login");
    await vi.waitFor(() => expect(store.getState().view).toBe("login"));
    expect(router.lastMain()).toBe("diary");
  });

  it("init on a main view records it as return target", () => {
    window.history.replaceState(null, "", "#/files");
    router.init();
    expect(router.lastMain()).toBe("files");
  });
});

describe("diary view guard (ADR-0030)", () => {
  it("redirects #/diary to files when diary_enabled is false", async () => {
    window.history.replaceState(null, "", "#/diary");
    store.setState({ status: { ...INITIAL_STATE.status!, diary_enabled: false } });
    router.init();
    expect(store.getState().view).toBe("files");
    // URL 也被守卫修正（replaceState，不触发二次 hashchange）
    expect(window.location.hash).toBe(VIEW_TO_HASH["files"]);
  });

  it("keeps diary when diary_enabled is true", async () => {
    window.history.replaceState(null, "", "#/diary");
    store.setState({ status: { ...INITIAL_STATE.status!, diary_enabled: true } });
    router.init();
    expect(store.getState().view).toBe("diary");
  });

  it("keeps diary while status is unknown (late-status window)", () => {
    window.history.replaceState(null, "", "#/diary");
    router.init(); // status === null → diary_enabled undefined → 放行
    expect(store.getState().view).toBe("diary");
  });

  it("guards hashchange navigation too", async () => {
    store.setState({ status: { ...INITIAL_STATE.status!, diary_enabled: false } });
    router.init();
    window.location.hash = VIEW_TO_HASH["diary"]; // 模拟 URL 直达
    await vi.waitFor(() => expect(store.getState().view).toBe("files"));
  });
});

describe("focusHistory (会话 focus 态历史栈：返回手势回欢迎页)", () => {
  it("enter 压入带标记的历史项，URL 不变", () => {
    router.init();
    const before = window.location.hash;
    const depth = window.history.length;
    focusHistory.enter("s1");
    expect(window.location.hash).toBe(before);
    expect(window.history.state).toEqual({ cortexFocus: true, sessionId: "s1" });
    expect(window.history.length).toBe(depth + 1);
    expect(focusHistory.peek()).toBe("s1");
  });

  it("重复 enter 只 replaceState 不叠栈（会话 A→B 切换）", () => {
    router.init();
    focusHistory.enter("a");
    const depth = window.history.length;
    focusHistory.enter("b");
    expect(window.history.length).toBe(depth);
    expect(focusHistory.peek()).toBe("b");
  });

  it("leave 走 history.back()，popstate 回到非 focus 项", async () => {
    router.init();
    focusHistory.enter("s1");
    const onNotFocus = vi.fn();
    focusHistory.leave(onNotFocus);
    expect(onNotFocus).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(window.history.state).toBeNull());
    expect(focusHistory.peek()).toBeNull();
  });

  it("onPop：栈顶仍是 focus 项不触发 onExit，非 focus 项触发", () => {
    const onExit = vi.fn();
    focusHistory.onPop({ state: { cortexFocus: true, sessionId: "x" } } as PopStateEvent, onExit);
    expect(onExit).not.toHaveBeenCalled();
    focusHistory.onPop({ state: null } as PopStateEvent, onExit);
    expect(onExit).toHaveBeenCalledTimes(1);
  });
});

describe("focusHistory 与 router.navigate 的 popstate 区分（切 Tab 回 chat 不误关会话）", () => {
  it("navigate() 时栈顶有 focus 项：先 back() 弹掉再写目标 hash（pop-before-navigate）", async () => {
    router.init();
    focusHistory.enter("s1");
    const onExit = vi.fn();
    router.navigate("files");
    // back() 异步：到达后 router 的 onLayerPop 续完导航
    await vi.waitFor(() => expect(window.location.hash).toBe(VIEW_TO_HASH["files"]));
    await vi.waitFor(() => expect(store.getState().view).toBe("files"));
    // 整个过程 onExit 不应被调（是导航，不是用户返回关会话）
    expect(onExit).not.toHaveBeenCalled();
    // 栈里不再有滞留的 focus 项
    expect(focusHistory.hasTopSubPage()).toBe(false);
  });

  it("navigate() 时栈顶无子页面项：直接写 hash（原路径）", () => {
    router.init();
    const onExit = vi.fn();
    router.navigate("files");
    expect(window.location.hash).toBe(VIEW_TO_HASH["files"]);
    focusHistory.onPop({ state: null } as PopStateEvent, onExit);
    expect(onExit).not.toHaveBeenCalled();
  });

  it("用户真正按返回（未经 navigate）时 onPop 触发 onExit", () => {
    router.init();
    focusHistory.enter("s1");
    const onExit = vi.fn();
    focusHistory.onPop({ state: null } as PopStateEvent, onExit);
    expect(onExit).toHaveBeenCalledTimes(1);
  });
});

describe("focusHistory.reenterIfFocus (切走再切回 chat：focus 项回到栈顶)", () => {
  it("栈顶不是 focus 项时 push 一层（Tab 项保留在下面）；栈顶已是 focus 项则不动", async () => {
    router.init();
    focusHistory.enter("s1");
    window.history.back();
    await vi.waitFor(() => expect(focusHistory.peek()).toBeNull());
    window.history.replaceState(null, "", "#/chat"); // 栈顶 = Tab 项
    focusHistory.reenterIfFocus("s1");
    expect(focusHistory.peek()).toBe("s1");
    focusHistory.reenterIfFocus("other");
    expect(focusHistory.peek()).toBe("s1");
    window.history.back();
    await vi.waitFor(() => expect(window.history.state).toBeNull());
  });

  it("栈顶已是 focus 项时不动", () => {
    router.init();
    focusHistory.enter("s1");
    focusHistory.reenterIfFocus("other");
    expect(focusHistory.peek()).toBe("s1");
  });
});

describe("focusHistory 预览层（chat 内打开文件预览：返回手势先关预览再退会话）", () => {
  it("enterPreview 在 focus 项之上再压一层；重复 enter 只 replace", () => {
    router.init();
    focusHistory.enter("s1");
    const depth = window.history.length;
    focusHistory.enterPreview("s1");
    expect(window.history.length).toBe(depth + 1);
    expect(focusHistory.isPreviewOpen()).toBe(true);
    focusHistory.enterPreview("s1"); // PST 邮件 → 列表 等预览内切换
    expect(window.history.length).toBe(depth + 1);
  });

  it("onPop：从预览层弹到会话层 → 只触发 onPreviewClose，不触发 onExit", () => {
    const onExit = vi.fn();
    const onPreviewClose = vi.fn();
    focusHistory.onPop({ state: { cortexFocus: true, sessionId: "s", preview: true } } as PopStateEvent, onExit, onPreviewClose);
    expect(onPreviewClose).not.toHaveBeenCalled();
    focusHistory.onPop({ state: { cortexFocus: true, sessionId: "s" } } as PopStateEvent, onExit, onPreviewClose);
    expect(onPreviewClose).toHaveBeenCalledTimes(1);
    expect(onExit).not.toHaveBeenCalled();
    focusHistory.onPop({ state: null } as PopStateEvent, onExit, onPreviewClose);
    expect(onExit).toHaveBeenCalledTimes(1);
    expect(onPreviewClose).toHaveBeenCalledTimes(1);
  });

  it("leavePreview：栈顶是预览层走 back()", async () => {
    router.init();
    focusHistory.enter("s1");
    focusHistory.enterPreview("s1");
    const onNot = vi.fn();
    focusHistory.leavePreview(onNot);
    expect(onNot).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(focusHistory.isPreviewOpen()).toBe(false));
    expect(focusHistory.peek()).toBe("s1"); // 会话层仍在
  });
});

describe("focusHistory 通用子层（files 列表 → 预览：返回手势回列表）", () => {
  afterEach(() => { router._reset(); });

  it("enterLayer 压栈；同名层不叠栈；isLayer 判栈顶", async () => {
    router.init();
    const before = window.history.state;
    focusHistory.enterLayer("files-preview");
    expect(window.history.state).toEqual({ cortexLayer: true, layer: "files-preview" });
    expect(focusHistory.isLayer("files-preview")).toBe(true);
    focusHistory.enterLayer("files-preview"); // 预览内切换文件：replace 不叠栈
    expect(focusHistory.isLayer("files-preview")).toBe(true);
    // 叠栈验证改用 back()：一次 back 应回到 before（若误叠栈则仍在层里）
    window.history.back();
    await vi.waitFor(() => expect(focusHistory.isLayer("files-preview")).toBe(false));
    expect(window.history.state).toEqual(before);
  });

  it("路由 popstate：从子层弹回非子层 → registerLayerExit 处理器被调；弹回子层不调", async () => {
    router.init();
    focusHistory.enterLayer("files-preview");
    const exits: string[] = [];
    const un = registerLayerExit((l) => exits.push(l));
    try {
      window.history.back(); // 模拟返回手势
      await vi.waitFor(() => expect(exits.length).toBe(1));
      expect(window.history.state).toBeNull();
      // 再压一层后 forward 回非层项不应触发（已在非层项，再 back 无意义）
      focusHistory.enterLayer("files-preview");
      expect(focusHistory.isLayer("files-preview")).toBe(true);
    } finally { un(); }
  });

  it("navigate 切 Tab 的 popstate 不触发层退出（与 chat focus 同一守卫）", async () => {
    router.init();
    focusHistory.enterLayer("files-preview");
    const exits: number[] = [];
    const un = registerLayerExit(() => exits.push(1));
    try {
      router.navigate("chat"); // fragment 导航也会 popstate
      await vi.waitFor(() => expect(store.getState().view).toBe("chat"));
      expect(exits.length).toBe(0);
    } finally { un(); }
  });
});

describe("focusHistory.reenterLayer (切走再切回 files：预览层回到栈顶)", () => {
  it("栈顶不是层时 push 一层（Tab 项保留在下面）；栈顶已是层则不动", async () => {
    router.init();
    focusHistory.enterLayer("files-preview");
    window.history.back(); // 弹掉，模拟 pop-before-navigate 之后
    await vi.waitFor(() => expect(focusHistory.isLayer("files-preview")).toBe(false));
    window.history.replaceState(null, "", "#/files"); // 栈顶 = Tab 项
    focusHistory.reenterLayer("files-preview");
    expect(focusHistory.isLayer("files-preview")).toBe(true);
    focusHistory.reenterLayer("other-layer"); // 已是层：不动
    expect(focusHistory.isLayer("files-preview")).toBe(true);
    // back 一次应回到 Tab 项（state=null），而不是退出
    window.history.back();
    await vi.waitFor(() => expect(window.history.state).toBeNull());
  });
});
