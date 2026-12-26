import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { fixture, html, elementUpdated } from "@open-wc/testing";

import "../src/components/about-dialog";
import "../src/components/update-overlay";
import type { AboutDialog } from "../src/components/about-dialog";
import type { UpdateOverlay } from "../src/components/update-overlay";
import {
  loadPendingUpdate,
  savePendingUpdate,
  clearPendingUpdate,
} from "../src/utils/update-pending";

/** about-dialog 的内容渲染在嵌套 <c-dialog> 的 shadowRoot 里，textContent 要穿透。 */
function deepText(root: ShadowRoot | null): string {
  if (!root) return "";
  // <style> 里带注释（含「检查更新」字样），textContent 必须剔除样式节点
  let t = "";
  const walk = (node: Node) => {
    node.childNodes.forEach((c) => {
      if (c.nodeName === "STYLE" || c.nodeName === "SCRIPT") return;
      t += c.nodeType === Node.TEXT_NODE ? c.textContent : "";
      if (c instanceof HTMLElement && c.shadowRoot) walk(c.shadowRoot);
      walk(c);
    });
  };
  walk(root);
  return t;
}
function deepButtons(root: ShadowRoot | null): HTMLButtonElement[] {
  if (!root) return [];
  let b = [...root.querySelectorAll("button")] as HTMLButtonElement[];
  root.querySelectorAll("*").forEach((n) => {
    if (n.shadowRoot) b = b.concat(deepButtons(n.shadowRoot));
  });
  return b;
}

const HEALTH = {
  ok: true,
  version: "1.2.126.dev30",
  planify_version: "1.2.47.dev18",
  treesearch_version: "1.2.24.dev3",
  dev: false,
  runtime: { uptime_sec: 1, rss_mb: 1, threads: 1, objects: 1, errors: 0, gc_collections: 0 },
};

/** fetch 路由桩：按 URL 分派，记录调用顺序。 */
function stubFetch(routes: Record<string, unknown | (() => unknown)>) {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      const key = Object.keys(routes).find((k) => url.startsWith(k));
      if (!key) throw new Error(`no stub for ${url}`);
      const v = routes[key];
      const body = typeof v === "function" ? v() : v;
      if (body instanceof Error) throw body;
      return { ok: true, status: 200, json: async () => body } as Response;
    }),
  );
  return calls;
}

describe("about-dialog 检查更新（ADR-0139）", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("dev=true 不渲染检查更新入口", async () => {
    stubFetch({ "/api/health": { ...HEALTH, dev: true } });
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    expect(deepText(el.shadowRoot)).not.toContain("检查更新");
  });

  it("dev 版 → 显示目标版本 + 渠道，确认后 apply 并派发 update-started", async () => {
    const calls = stubFetch({
      "/api/health": HEALTH,
      "/api/update/check": {
        current: "1.2.126.dev30", latest: "1.2.126.dev31", channel: "dev",
        has_update: true, error: null,
      },
      "/api/update/apply": { ok: true, accepted: true, agent_pid: 42, target: "1.2.126.dev31", log_path: "x.log" },
    });
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    const btn = deepButtons(el.shadowRoot).find((b) => b.textContent?.includes("检查更新"))!;
    btn.click();
    await vi.waitFor(() => expect(deepText(el.shadowRoot)).toContain("1.2.126.dev31"));
    expect(calls.some((c) => c.includes("/api/update/check"))).toBe(true);

    const started = vi.fn();
    window.addEventListener("cortex:update-started", started);
    const upgrade = deepButtons(el.shadowRoot).find((b) => b.textContent === "升级")!;
    upgrade.click();
    await elementUpdated(el);
    const confirm = deepButtons(el.shadowRoot).find((b) => b.textContent === "开始升级")!;
    expect(confirm, "二次确认按钮必须存在").toBeTruthy();
    confirm.click();
    await vi.waitFor(() => expect(calls.some((c) => c.includes("/api/update/apply"))).toBe(true));
    await elementUpdated(el); await elementUpdated(el);
    expect(loadPendingUpdate()?.target).toBe("1.2.126.dev31");
    expect(started).toHaveBeenCalledTimes(1);
    expect((started.mock.calls[0][0] as CustomEvent).detail.target).toBe("1.2.126.dev31");
  });

  it("已是最新：不显示升级按钮，也不写渠道/说明文字", async () => {
    stubFetch({
      "/api/health": HEALTH,
      "/api/update/check": { current: "1.2.126.dev30", latest: "1.2.126.dev30", channel: "dev", has_update: false },
    });
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    deepButtons(el.shadowRoot).find((b) => b.textContent?.includes("检查更新"))!.click();
    await vi.waitFor(() => expect(deepText(el.shadowRoot)).toContain("已是最新"));
    expect(deepText(el.shadowRoot)).not.toContain("渠道");
    expect(deepText(el.shadowRoot)).not.toContain("在线更新");
    expect(deepButtons(el.shadowRoot).some((b) => b.textContent === "升级")).toBe(false);
  });

  it("关闭再打开：更新状态重置，按钮回到「检查更新」", async () => {
    stubFetch({
      "/api/health": HEALTH,
      "/api/update/check": { current: "1.2.126.dev34", latest: "1.2.126.dev34", channel: "dev", has_update: false },
    });
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    deepButtons(el.shadowRoot).find((b) => b.textContent?.includes("检查更新"))!.click();
    await vi.waitFor(() => expect(deepText(el.shadowRoot)).toContain("已是最新"));
    // 不关弹窗也能再查
    expect(deepButtons(el.shadowRoot).some((b) => b.textContent === "重新检查")).toBe(true);

    el.open = false;
    await elementUpdated(el);
    el.open = true;
    await elementUpdated(el);
    await vi.waitFor(() =>
      expect(deepButtons(el.shadowRoot).some((b) => b.textContent?.includes("检查更新"))).toBe(true),
    );
    expect(deepText(el.shadowRoot)).not.toContain("已是最新");
  });

  it("PyPI 不可达：显示检查失败而非「已是最新」", async () => {
    stubFetch({
      "/api/health": HEALTH,
      "/api/update/check": { current: "1.2.125", latest: null, channel: "stable", has_update: false, error: "timeout" },
    });
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    deepButtons(el.shadowRoot).find((b) => b.textContent?.includes("检查更新"))!.click();
    await vi.waitFor(() => expect(deepText(el.shadowRoot)).toContain("检查失败"));
    expect(deepText(el.shadowRoot)).not.toContain("已是最新");
  });
});

describe("update-pending 标记", () => {
  beforeEach(() => localStorage.clear());

  it("写 / 读 / 清往返；损坏返回 null", () => {
    expect(loadPendingUpdate()).toBeNull();
    savePendingUpdate("1.2.127");
    expect(loadPendingUpdate()?.target).toBe("1.2.127");
    localStorage.setItem("cortex.update.pending", "{bad");
    expect(loadPendingUpdate()).toBeNull();
    savePendingUpdate("x");
    clearPendingUpdate();
    expect(loadPendingUpdate()).toBeNull();
  });
});

describe("update-overlay 阶段推进", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("旧端口已死 + 新实例跳端口 → 扫到并跳转（Linux 无窗口场景）", async () => {
    vi.useFakeTimers();
    // 当前端口 8000 已死；新实例在 8001（发行版端口冲突递增）
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      if (url.includes(":8001/")) {
        return { ok: true, json: async () => ({ version: "1.2.127" }) } as Response;
      }
      throw new Error("ECONNREFUSED");
    }));
    const hrefSet = vi.fn();
    Object.defineProperty(window, "location", {
      value: { ...window.location, port: "8000", hostname: "127.0.0.1", href: "" },
      configurable: true,
      writable: true,
    });
    Object.defineProperty(window.location, "href", { set: hrefSet, configurable: true });
    const el = await fixture<UpdateOverlay>(html`<update-overlay .target=${"1.2.127"}></update-overlay>`);
    await elementUpdated(el);
    // 死 >10s 后触发 _findMovedInstance
    await vi.advanceTimersByTimeAsync(15_000);
    await Promise.resolve();
    await vi.waitFor(() => expect(hrefSet).toHaveBeenCalledWith("http://127.0.0.1:8001/"));
    vi.useRealTimers();
  });

  it("旧实例存活→stopping；断连→installing；新版本→restarted 并 reload", async () => {
    // 全量 fake（含 Date）：overlay 用 Date.now() 判「连续失败 >2.5s」，时钟必须跟着 interval 走
    vi.useFakeTimers();
    let phase: "old" | "dead" | "new" = "old";
    stubFetch({
      "/api/health": () => {
        if (phase === "dead") throw new Error("ECONNREFUSED");
        return { version: phase === "new" ? "1.2.127" : "1.2.126" };
      },
    });
    const reload = vi.fn();
    Object.defineProperty(window, "location", { value: { ...window.location, reload }, configurable: true });
    // SW 卸载 + caches 清除要被断言：升级窗口里新实例短暂不可达时，SW 的 HTML 回退
    // 会复活整套旧前端（2026-12-26 dev48 真机）——reload 前必须先拆缓存
    const unregistered: string[] = [];
    const deleted: string[] = [];
    const getRegs = vi.fn(async () => [{ unregister: async () => { unregistered.push("sw"); return true; } }]);
    const cachesKeys = vi.fn(async () => ["doclens-static-old", "other-app-cache", "doclens-static-v5"]);
    const cachesDelete = vi.fn(async (k: string) => { deleted.push(k); return true; });
    Object.defineProperty(navigator, "serviceWorker", { value: { getRegistrations: getRegs }, configurable: true });
    Object.defineProperty(globalThis, "caches", { value: { keys: cachesKeys, delete: cachesDelete }, configurable: true });
    const el = await fixture<UpdateOverlay>(html`<update-overlay .target=${"1.2.127"}></update-overlay>`);
    await elementUpdated(el);
    expect(deepText(el.shadowRoot)).toContain("正在停止服务");

    phase = "dead";
    // 第一次失败只记时间戳，第二次轮询（+3s）才判「连续失败」→ installing；
    // advance 两个周期 + 让 microtask 跑完（waitFor 的 setTimeout 也被 fake，不能用）
    await vi.advanceTimersByTimeAsync(6500);
    await vi.advanceTimersByTimeAsync(0);
    await Promise.resolve();
    await elementUpdated(el);
    expect(deepText(el.shadowRoot)).toContain("正在安装");

    phase = "new";
    await vi.advanceTimersByTimeAsync(3500);
    await Promise.resolve();
    await elementUpdated(el);
    expect(deepText(el.shadowRoot)).toContain("重启完成");
    await vi.advanceTimersByTimeAsync(1000);
    await vi.waitFor(() => expect(reload).toHaveBeenCalled());
    expect(unregistered).toEqual(["sw"]);
    expect(deleted.sort()).toEqual(["doclens-static-old", "doclens-static-v5"]);
    vi.useRealTimers();
  });
});
