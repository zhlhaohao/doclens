import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { fixture, html, elementUpdated } from "@open-wc/testing";

import "../src/components/app-bar";
import type { AppBar } from "../src/components/app-bar";
import {
  checkQuietly,
  markSeen,
  seenVersion,
  dueForCheck,
  _resetUpdateNotifierForTest,
} from "../src/utils/update-notifier";
import { savePendingUpdate, clearPendingUpdate } from "../src/utils/update-pending";

function stubFetch(routes: Record<string, unknown | (() => unknown)>) {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      calls.push(url);
      const key = Object.keys(routes).find((k) => url.startsWith(k));
      if (!key) {
        const e = new Error(`no stub ${url}`) as Error & { status?: number };
        e.status = 500;
        throw e;
      }
      const v = routes[key];
      const body = typeof v === "function" ? v() : v;
      if (body instanceof Error) throw body;
      const ok = !(body && typeof body === "object" && "__status" in body);
      const status = ok ? 200 : (body as { __status: number }).__status;
      return { ok, status, json: async () => (ok ? body : { code: "X", message: "x" }) } as unknown as Response;
    }),
  );
  return calls;
}

describe("update-notifier（静默提醒，24h 一次，同一版本只亮一次）", () => {
  beforeEach(() => {
    localStorage.clear();
    _resetUpdateNotifierForTest();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("到期且有新版本 → 回调一次；24h 内不再查", async () => {
    const calls = stubFetch({
      "/api/update/check": { current: "1.0", latest: "1.1", channel: "stable", has_update: true },
    });
    const onUpdate = vi.fn();
    const t0 = 1_000_000;
    expect(await checkQuietly(false, onUpdate, t0)).toBe(true);
    expect(onUpdate).toHaveBeenCalledTimes(1);
    expect(onUpdate.mock.calls[0][0].latest).toBe("1.1");
    // 立刻再查：未到期，不发请求
    expect(await checkQuietly(false, onUpdate, t0 + 60_000)).toBe(false);
    expect(calls).toHaveLength(1);
    // 25h 后到期 → 再查
    expect(await checkQuietly(false, onUpdate, t0 + 25 * 3600_000)).toBe(true);
    expect(calls).toHaveLength(2);
  });

  it("开发态 / 升级中 不查、不回调", async () => {
    const calls = stubFetch({ "/api/update/check": { has_update: true, latest: "1.1", channel: "stable", current: "1.0" } });
    const onUpdate = vi.fn();
    expect(await checkQuietly(true, onUpdate)).toBe(false);
    savePendingUpdate("1.1");
    expect(await checkQuietly(false, onUpdate)).toBe(false);
    expect(onUpdate).not.toHaveBeenCalled();
    expect(calls).toHaveLength(0);
    clearPendingUpdate();
  });

  it("同一目标版本：回调一次 → markSeen 后不再亮", async () => {
    stubFetch({ "/api/update/check": { current: "1.0", latest: "1.1", channel: "dev", has_update: true } });
    const onUpdate = vi.fn();
    await checkQuietly(false, onUpdate, 1);
    expect(onUpdate).toHaveBeenCalledTimes(1);
    markSeen("1.1");
    expect(seenVersion()).toBe("1.1");
    // 第二天再查：还是 1.1 → 已看过，不亮
    expect(await checkQuietly(false, onUpdate, 1 + 25 * 3600_000)).toBe(false);
    expect(onUpdate).toHaveBeenCalledTimes(1);
  });

  it("已是最新 / 网络失败 / 404：静默不抛不回调", async () => {
    let mode: "latest" | "net" | "404" = "latest";
    stubFetch({
      "/api/update/check": () => {
        if (mode === "net") throw new Error("ECONNREFUSED");
        if (mode === "404") return { __status: 404 };
        return { current: "1.0", latest: "1.0", channel: "stable", has_update: false };
      },
    });
    const onUpdate = vi.fn();
    for (const m of ["latest", "net", "404"] as const) {
      mode = m;
      expect(await checkQuietly(false, onUpdate, 1 + ["latest", "net", "404"].indexOf(m) * 25 * 3600_000)).toBe(false);
    }
    expect(onUpdate).not.toHaveBeenCalled();
  });

  it("dueForCheck：从未查过 → due", () => {
    expect(dueForCheck(0)).toBe(true);
  });
});

describe("<app-bar> 新版本角标", () => {
  beforeEach(() => {
    localStorage.clear();
    _resetUpdateNotifierForTest();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  /** 把启动延迟（60s）缩成 0：只拦 ≥ 10s 的 setTimeout，Lit/轮询的短计时器不受影响 */
  function instantNotifierDelay() {
    const orig = window.setTimeout.bind(window);
    vi.spyOn(window, "setTimeout").mockImplementation(((fn: () => void, ms?: number, ...rest: unknown[]) =>
      orig(fn, ms !== undefined && ms >= 10_000 ? 0 : ms, ...rest)) as typeof window.setTimeout);
  }

  it("静默检查命中 → 头像角标 + 菜单项文案；点「关于」后角标消失", async () => {
    instantNotifierDelay();
    stubFetch({
      "/api/health": { ok: true, dev: false },
      "/api/status": { ok: true },
      "/api/update/check": { current: "1.0", latest: "1.1", channel: "stable", has_update: true },
      "/api/auth/status": { required: false, authenticated: true },
    });
    const el = await fixture<AppBar>(html`<app-bar></app-bar>`);
    await vi.waitFor(() => expect(el.shadowRoot!.querySelector('[data-testid="update-dot"]')).toBeTruthy());
    const avatar = el.shadowRoot!.querySelector(".avatar-btn")!;
    expect(avatar.getAttribute("title")).toContain("有新版本 1.1");
    expect(el.shadowRoot!.querySelector('[data-testid="about-item"]')!.textContent).toContain("有新版本 1.1");

    (el.shadowRoot!.querySelector('[data-testid="about-item"]') as HTMLElement).click();
    await elementUpdated(el);
    expect(el.shadowRoot!.querySelector('[data-testid="update-dot"]')).toBeNull();
  });

  it("开发态：不查、无角标", async () => {
    instantNotifierDelay();
    const calls = stubFetch({
      "/api/health": { ok: true, dev: true },
      "/api/status": { ok: true },
    });
    const el = await fixture<AppBar>(html`<app-bar></app-bar>`);
    await vi.waitFor(() => expect(calls).toContain("/api/health"));
    await new Promise((r) => setTimeout(r, 50));
    expect(calls.some((c) => c.includes("/api/update/check"))).toBe(false);
    expect(el.shadowRoot!.querySelector('[data-testid="update-dot"]')).toBeNull();
  });
});
