import { describe, it, expect, vi, afterEach } from "vitest";
import { fixture, html, elementUpdated } from "@open-wc/testing";

import "../src/components/about-dialog";
import type { AboutDialog } from "../src/components/about-dialog";

/** jsdom 无 performance resource 表 / fetch 需 mock。__BUILD_INFO__ 由
 *  vite config 的 test.define 注入（与 build 同源）。 */
function stubResources(names: string[]) {
  const orig = performance.getEntriesByType.bind(performance);
  vi.spyOn(performance, "getEntriesByType").mockImplementation((type: string) =>
    type === "resource"
      ? (names.map((n) => ({ name: `http://127.0.0.1:7860/assets/${n}` })) as never)
      : (orig(type) as never),
  );
}

describe("<about-dialog>", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("closed 时不渲染内容", async () => {
    const el = await fixture<AboutDialog>(html`<about-dialog></about-dialog>`);
    await elementUpdated(el);
    expect(el.shadowRoot?.querySelector("dialog")).toBeNull();
  });

  it("open 时显示前端构建信息与当前 bundle 文件名", async () => {
    stubResources(["index.AbCd1234.js", "index.ZxYv9876.css"]);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ ok: true, version: "1.1.35", dev: true, started_at: "2026-08-28T01:45:38+00:00" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    const text = el.shadowRoot?.textContent ?? "";
    // __BUILD_INFO__ 注入自 vite config（git hash · 时间）
    expect(text).toContain(__BUILD_INFO__);
    // bundle 提取：只匹配 .js 的入口（css 不算）
    expect(text).toContain("index.AbCd1234.js");
    vi.unstubAllGlobals();
  });

  it("后端 /api/health 正常：显示 version + 代码状态（启动晚于修改 = 已加载最新）", async () => {
    stubResources(["index.AbCd1234.js"]);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({
        version: "1.1.35",
        planify_version: "1.2.47.dev15",
        treesearch_version: "1.2.24.dev1",
        dev: true,
        started_at: "2026-08-28T01:45:38+00:00",
        code_mtime: "2026-08-28T01:44:41+00:00",
      }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    const text = el.shadowRoot?.textContent ?? "";
    expect(fetchMock).toHaveBeenCalledWith("/api/health", { cache: "no-store" });
    expect(text).toContain("1.1.35");
    // planify / treesearchlib 版本行（后端 health 新增字段）
    expect(text).toContain("planify 版本");
    expect(text).toContain("1.2.47.dev15");
    expect(text).toContain("treesearchlib 版本");
    expect(text).toContain("1.2.24.dev1");
    expect(text).toContain("已加载最新");
    // UTC 01:44:41 → 北京时区 09:44:41
    expect(text).toContain("代码 2026-08-28 09:44:41");
    vi.unstubAllGlobals();
  });

  it("代码修改晚于启动：显示未重启警告", async () => {
    stubResources(["index.AbCd1234.js"]);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({
        version: "1.1.35",
        dev: true,
        started_at: "2026-08-28T01:00:00+00:00",
        code_mtime: "2026-08-28T01:44:41+00:00", // 晚于启动 44 分钟
      }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    expect(el.shadowRoot?.textContent).toContain("有改动未重启");
    vi.unstubAllGlobals();
  });

  it("后端不可达：显示错误兜底", async () => {
    stubResources(["index.AbCd1234.js"]);
    const fetchMock = vi.fn().mockRejectedValue(new Error("network"));
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    expect(el.shadowRoot?.textContent).toContain("后端不可达");
    vi.unstubAllGlobals();
  });

  it("Esc / 关闭按钮派发 close 事件", async () => {
    stubResources(["index.AbCd1234.js"]);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ version: "1.1.35", started_at: "t" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    const events: CustomEvent[] = [];
    el.addEventListener("close", (e) => events.push(e as CustomEvent));
    (el.shadowRoot?.querySelector(".close-btn") as HTMLButtonElement).click();
    await elementUpdated(el);
    expect(events).toHaveLength(1);
    vi.unstubAllGlobals();
  });

  it("无 bundle 资源时显示未知", async () => {
    stubResources([]);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ version: "1.1.35", dev: true, started_at: "t" }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    expect(el.shadowRoot?.textContent).toContain("未知");
    vi.unstubAllGlobals();
  });

  it("发行版（dev=false）：显示三个包版本号，裁剪全部调试信息", async () => {
    stubResources(["index.AbCd1234.js"]);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({
        version: "1.1.35",
        planify_version: "1.2.47",
        treesearch_version: "1.2.24",
        dev: false,
      }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    const text = el.shadowRoot?.textContent ?? "";
    expect(text).toContain("1.1.35");
    expect(text).toContain("planify 版本");
    expect(text).toContain("1.2.47");
    expect(text).toContain("treesearchlib 版本");
    expect(text).toContain("1.2.24");
    expect(text).not.toContain(__BUILD_INFO__);
    expect(text).not.toContain("index.AbCd1234.js");
    expect(text).not.toContain("代码状态");
    vi.unstubAllGlobals();
  });

  it("旧后端无 planify_version / treesearch_version：不渲染对应行", async () => {
    stubResources(["index.AbCd1234.js"]);
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve({ version: "1.1.35", dev: false }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    const text = el.shadowRoot?.textContent ?? "";
    expect(text).toContain("doclens 版本");
    expect(text).not.toContain("planify 版本");
    expect(text).not.toContain("treesearchlib 版本");
    vi.unstubAllGlobals();
  });

  it("点击测速：显示 5 次时延采样、4 MiB 上下行及 Mbps 结果", async () => {
    stubResources([]);
    let now = 0;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    vi.spyOn(AbortSignal, "timeout").mockReturnValue(new AbortController().signal);
    vi.spyOn(crypto, "getRandomValues").mockImplementation(<T extends ArrayBufferView>(array: T): T => array);
    const fetchMock = vi.fn().mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === "/api/health") {
        return { ok: true, json: async () => ({ version: "1.1.35", dev: false }) };
      }
      if (url === "/api/network/ping") {
        now += 12.5;
        return { ok: true, json: async () => ({}) };
      }
      if (url.startsWith("/api/network/download")) {
        expect(url).toContain("bytes=4194304");
        expect(init?.headers).toEqual({ "Accept-Encoding": "identity" });
        now += 1000;
        return { ok: true, arrayBuffer: async () => new Uint8Array(4 * 1024 * 1024).buffer };
      }
      if (url === "/api/network/upload") {
        expect(init?.method).toBe("POST");
        expect((init?.body as Blob).size).toBe(4 * 1024 * 1024);
        now += 2000;
        return { ok: true, json: async () => ({ received_bytes: 4 * 1024 * 1024 }) };
      }
      throw new Error(`unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    const button = el.shadowRoot?.querySelector(".network-test button") as HTMLButtonElement;
    button.click();
    await elementUpdated(el);
    expect(button.disabled).toBe(true);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(fetchMock.mock.calls.filter(([url]) => url === "/api/network/ping")).toHaveLength(5);
    expect(el.shadowRoot?.querySelector(".network-test .error")).toBeNull();
    const metrics = el.shadowRoot?.querySelectorAll(".metrics > span") ?? [];
    const text = el.shadowRoot?.querySelector(".network-test")?.textContent ?? "";
    expect(text).toContain("16.8 Mbps"); // 4 MiB / 2s
    expect(text).not.toContain("数据量");
    expect(text).not.toContain("MiB × 2");
    expect(text).not.toContain("时延");
    expect(text).not.toContain("下载");
    expect(text).not.toContain("上传");
    expect(Array.from(metrics).map((item) => item.textContent?.trim())).toEqual([
      "12.5 ms",
      "33.6 Mbps",
      "16.8 Mbps",
    ]);
    expect(Array.from(metrics).map((item) => item.querySelector("doclens-icon")?.getAttribute("name"))).toEqual([
      "timer",
      "download",
      "upload",
    ]);
    expect(text).toContain("重新测速");
  });

  it("测速失败：显示后端错误并允许重试", async () => {
    stubResources([]);
    vi.spyOn(AbortSignal, "timeout").mockReturnValue(new AbortController().signal);
    const fetchMock = vi.fn().mockImplementation(async (url: string) => {
      if (url === "/api/health") {
        return { ok: true, json: async () => ({ version: "1.1.35", dev: false }) };
      }
      return {
        ok: false,
        status: 503,
        statusText: "Service Unavailable",
        json: async () => ({ detail: "服务暂不可用" }),
      };
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await elementUpdated(el);
    (el.shadowRoot?.querySelector(".network-test button") as HTMLButtonElement).click();
    await vi.waitFor(() => expect(el.shadowRoot?.textContent).toContain("测速失败"));
    const button = el.shadowRoot?.querySelector(".network-test button") as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    expect(button.textContent).toContain("重新测速");
  });

  it("测速期间冻结 health 快照并暂停轮询，结束后恢复", async () => {
    stubResources([]);
    vi.useFakeTimers();
    let now = 0;
    vi.spyOn(performance, "now").mockImplementation(() => now);
    vi.spyOn(AbortSignal, "timeout").mockReturnValue(new AbortController().signal);
    vi.spyOn(crypto, "getRandomValues").mockImplementation(<T extends ArrayBufferView>(array: T): T => array);
    let completeDownload!: () => void;
    const downloadReady = new Promise<void>((resolve) => { completeDownload = resolve; });
    let tick = 0;
    const fetchMock = vi.fn().mockImplementation(async (url: string) => {
      if (url === "/api/health") {
        tick += 1;
        return {
          ok: true,
          json: async () => ({
            version: "1.1.35", dev: false,
            runtime: { uptime_sec: tick, rss_mb: 100, threads: 1, objects: 1, errors: 0, gc_collections: 0 },
          }),
        };
      }
      if (url === "/api/network/ping") return { ok: true, json: async () => ({}) };
      if (url.startsWith("/api/network/download")) {
        await downloadReady;
        await new Promise((resolve) => setTimeout(resolve, 0));
        now += 1000;
        return { ok: true, arrayBuffer: async () => new Uint8Array(4 * 1024 * 1024).buffer };
      }
      if (url === "/api/network/upload") {
        now += 2000;
        return { ok: true, json: async () => ({ received_bytes: 4 * 1024 * 1024 }) };
      }
      throw new Error(`unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await vi.advanceTimersByTimeAsync(0);
    expect(el.shadowRoot?.textContent).toContain("00:00:01");
    (el.shadowRoot?.querySelector(".network-test button") as HTMLButtonElement).click();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(fetchMock.mock.calls.filter(([url]) => url === "/api/health")).toHaveLength(1);
    expect(el.shadowRoot?.textContent).toContain("00:00:01");
    expect(el.shadowRoot?.textContent).not.toContain("获取中");
    completeDownload();
    await vi.advanceTimersByTimeAsync(0);
    await vi.waitFor(() => expect(el.shadowRoot?.textContent).toContain("16.8 Mbps"));
    expect(fetchMock.mock.calls.filter(([url]) => url === "/api/health")).toHaveLength(2);
    expect(el.shadowRoot?.textContent).toContain("00:00:02");
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchMock.mock.calls.filter(([url]) => url === "/api/health")).toHaveLength(3);
  });

  it("测速开始时忽略在途 health 响应，不清空已有信息", async () => {
    stubResources([]);
    vi.useFakeTimers();
    vi.spyOn(AbortSignal, "timeout").mockReturnValue(new AbortController().signal);
    let finishHealth!: () => void;
    let finishPing!: () => void;
    const fetchMock = vi.fn().mockImplementation(async (url: string) => {
      if (url === "/api/health") {
        await new Promise<void>((resolve) => { finishHealth = resolve; });
        return { ok: true, json: async () => ({ version: "1.1.35", dev: false }) };
      }
      if (url === "/api/network/ping") {
        await new Promise<void>((resolve) => { finishPing = resolve; });
        return { ok: false, status: 503, json: async () => ({ detail: "停止" }) };
      }
      throw new Error(`unexpected URL: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const el = await fixture<AboutDialog>(html`<about-dialog .open=${true}></about-dialog>`);
    await vi.advanceTimersByTimeAsync(0);
    finishHealth();
    await vi.advanceTimersByTimeAsync(0);
    expect(el.shadowRoot?.textContent).toContain("1.1.35");
    (el.shadowRoot?.querySelector(".network-test button") as HTMLButtonElement).click();
    await vi.advanceTimersByTimeAsync(0);
    finishPing();
    await vi.advanceTimersByTimeAsync(0);
    await vi.waitFor(() => expect(el.shadowRoot?.textContent).toContain("测速失败"));
    expect(el.shadowRoot?.textContent).toContain("1.1.35");
    expect(el.shadowRoot?.textContent).not.toContain("获取中");
  });
});
