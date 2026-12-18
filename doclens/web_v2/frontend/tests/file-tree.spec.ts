import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { fixture } from "@open-wc/testing";
import "../src/components/file-tree";
import { resetStore, setDesktopViewport } from "./test-utils";
import { store, actions } from "../src/state/store";

/**
 * file-tree 头部刷新按钮（整树刷新）：
 *   ① 清空全部目录缓存后按展开态重新拉取根与各级展开目录 + 当前目录
 *   ② 展开态 / 当前目录不动
 *   ③ 刷新进行中按钮 disabled，防重复请求
 */

function jsonRes(body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status: 200, headers: { "Content-Type": "application/json" },
  });
}

const dirEntry = (name: string) => ({
  name, path: name, is_dir: true, size: 0, modified_at: "",
  indexed: false, writable: true, has_child_dirs: false,
});

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  resetStore(store);
  setDesktopViewport();
  fetchMock = vi.fn(async (url: string) => {
    const u = String(url);
    if (u.startsWith("/api/files/drives")) {
      return jsonRes({ drives: ["C:\\"], home: "C:\\Users\\test" });
    }
    if (u.startsWith("/api/files/list") || u.startsWith("/api/files?")) {
      const p = new URL(u, "http://x").searchParams.get("path") || "";
      return jsonRes({ path: p, entries: [dirEntry(`${p ? p + "/" : ""}sub`)], total: 1 });
    }
    return jsonRes({});
  });
  global.fetch = fetchMock as any;
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("file-tree refresh", () => {
  it("renders a refresh button in the header", async () => {
    const el = await fixture<HTMLElement>(`<file-tree></file-tree>`);
    await el.updateComplete;
    const btn = el.shadowRoot!.querySelector<HTMLButtonElement>(".header .refresh-btn");
    expect(btn).toBeTruthy();
    expect(btn!.getAttribute("title")).toBe("刷新文件树");
  });

  it("re-fetches expanded dirs and current dir while keeping expansion state", async () => {
    const el = await fixture<HTMLElement>(`<file-tree></file-tree>`);
    await new Promise(r => setTimeout(r, 0));
    await el.updateComplete;
    expect(store.getState().files.treeCache[""]).toHaveLength(1);

    // 展开一个子目录 + 选为当前目录
    actions.expandDir("sub");
    actions.selectDir("sub");
    await el.updateComplete;

    fetchMock.mockClear();
    const btn = el.shadowRoot!.querySelector<HTMLButtonElement>(".refresh-btn")!;
    btn.click();
    await el.updateComplete;
    await new Promise(r => setTimeout(r, 0));

    const s = store.getState().files;
    expect(s.expandedPaths).toEqual(["", "sub"]);
    expect(s.currentDir).toBe("sub");
    expect(Object.keys(s.treeCache).sort()).toEqual(["", "sub"]);
    // 根 + sub 各重拉一次
    expect(fetchMock.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("disables the button while a refresh is in flight", async () => {
    const el = await fixture<HTMLElement>(`<file-tree></file-tree>`);
    await new Promise(r => setTimeout(r, 0));
    await el.updateComplete;

    let release!: () => void;
    const gate = new Promise<void>(r => { release = r; });
    fetchMock.mockImplementation(async () => { await gate; return jsonRes({ path: "", entries: [], total: 0 }); });

    const btn = el.shadowRoot!.querySelector<HTMLButtonElement>(".refresh-btn")!;
    btn.click();
    await el.updateComplete;
    expect(btn.disabled).toBe(true);
    expect(btn.classList.contains("busy")).toBe(true);

    release();
    await new Promise(r => setTimeout(r, 0));
    await el.updateComplete;
    expect(btn.disabled).toBe(false);
  });
});
