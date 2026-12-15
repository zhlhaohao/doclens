/**
 * archive-extract-dialog — 压缩包解压确认框（ADR-0137）。
 *
 * 覆盖：scan 拉数字 → 确认框展示（文件数 / 大小 / 跳过分类 / 落点 / 删包复选框默认不勾）
 *      → 解压 → done 事件带 targetDir；
 *      scan 被拒 → 只给确定（无解压按钮）；extract 失败 → 显示服务端 detail。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import "../src/components/archive-extract-dialog";

function jsonRes(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status, headers: { "Content-Type": "application/json" },
  });
}

const SCAN_OK = {
  path: "notes/资料.zip", kind: "zip", file_count: 3, total_bytes: 2048,
  skipped_illegal: 1, skipped_symlink: 0, target_dir: "notes/资料",
};
const EXTRACT_OK = {
  path: "notes/资料.zip", target_dir: "notes/资料", extracted: 3,
  skipped_illegal: 1, skipped_symlink: 0, bytes_written: 2048,
  deleted_archive: false, reindex_triggered: true,
};

function mount(): any {
  const el = document.createElement("archive-extract-dialog") as any;
  el.path = "notes/资料.zip";
  el.name = "资料.zip";
  document.body.appendChild(el);
  return el;
}

async function flush(el: any, ms = 20) {
  await el.updateComplete;
  await new Promise((r) => setTimeout(r, ms));
  await el.updateComplete;
}

describe("archive-extract-dialog", () => {
  let originalFetch: typeof fetch;
  beforeEach(() => { originalFetch = global.fetch; });
  afterEach(() => { global.fetch = originalFetch; vi.restoreAllMocks(); });

  it("scan 成功 → 确认框展示数字与落点，删包默认不勾", async () => {
    const calls: string[] = [];
    global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      if (String(url).endsWith("/archive/scan")) return jsonRes(SCAN_OK);
      return jsonRes({});
    }) as unknown as typeof fetch;
    const el = mount();
    await flush(el);
    const text = el.shadowRoot.textContent as string;
    expect(text).toContain("解压 资料.zip");
    expect(text).toContain("3 个文件");
    expect(text).toContain("2 KB");
    expect(text).toContain("跳过 1 个");
    expect(text).toContain("notes/资料/");
    const cb = el.shadowRoot.querySelector("input[type=checkbox]") as HTMLInputElement;
    expect(cb.checked).toBe(false);
    const btn = el.shadowRoot.querySelector("button.primary") as HTMLButtonElement;
    expect(btn.textContent.trim()).toBe("解压");
    document.body.removeChild(el);
  });

  it("点解压 → extract 带 expected_target + delete_archive=false → done 事件", async () => {
    const bodies: unknown[] = [];
    global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).endsWith("/archive/scan")) return jsonRes(SCAN_OK);
      if (String(url).endsWith("/files/extract")) {
        bodies.push(JSON.parse(String(init?.body)));
        return jsonRes(EXTRACT_OK);
      }
      return jsonRes({});
    }) as unknown as typeof fetch;
    const el = mount();
    await flush(el);
    const spy = vi.fn();
    el.addEventListener("done", (e: Event) => spy((e as CustomEvent).detail));
    el.shadowRoot.querySelector("button.primary").click();
    await flush(el);
    expect(bodies).toEqual([{
      path: "notes/资料.zip", expected_target: "notes/资料", delete_archive: false,
    }]);
    expect(spy).toHaveBeenCalledWith({ targetDir: "notes/资料", extracted: 3, deletedArchive: false });
    document.body.removeChild(el);
  });

  it("勾选删包 → extract 带 delete_archive=true", async () => {
    const bodies: unknown[] = [];
    global.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).endsWith("/archive/scan")) return jsonRes(SCAN_OK);
      if (String(url).endsWith("/files/extract")) {
        bodies.push(JSON.parse(String(init?.body)));
        return jsonRes({ ...EXTRACT_OK, deleted_archive: true });
      }
      return jsonRes({});
    }) as unknown as typeof fetch;
    const el = mount();
    await flush(el);
    el.shadowRoot.querySelector("input[type=checkbox]").click();
    await el.updateComplete;
    el.shadowRoot.querySelector("button.primary").click();
    await flush(el);
    expect((bodies[0] as any).delete_archive).toBe(true);
    document.body.removeChild(el);
  });

  it("scan 被拒（超限）→ 无解压按钮，只给确定 + 压缩包已保留", async () => {
    global.fetch = vi.fn(async (url: string) => {
      if (String(url).endsWith("/archive/scan")) {
        return jsonRes({ code: "ARCHIVE_TOO_LARGE", detail: "解压后体积 300MB 超过上限 200MB" }, 413);
      }
      return jsonRes({});
    }) as unknown as typeof fetch;
    const el = mount();
    await flush(el);
    const text = el.shadowRoot.textContent as string;
    expect(text).toContain("无法解压");
    expect(text).toContain("压缩包已保留");
    expect(el.shadowRoot.querySelector("button.primary")).toBeNull();
    const spy = vi.fn();
    el.addEventListener("cancel", () => spy());
    el.shadowRoot.querySelector("button.plain").click();
    expect(spy).toHaveBeenCalledTimes(1);
    document.body.removeChild(el);
  });

  it("extract 失败（TARGET_CHANGED）→ 显示服务端 detail，给关闭", async () => {
    global.fetch = vi.fn(async (url: string) => {
      if (String(url).endsWith("/archive/scan")) return jsonRes(SCAN_OK);
      if (String(url).endsWith("/files/extract")) {
        return jsonRes({ code: "TARGET_CHANGED", detail: "落点目录已变化，请重新预解压" }, 409);
      }
      return jsonRes({});
    }) as unknown as typeof fetch;
    const el = mount();
    await flush(el);
    el.shadowRoot.querySelector("button.primary").click();
    await flush(el);
    const text = el.shadowRoot.textContent as string;
    expect(text).toContain("落点目录已变化");
    expect(text).toContain("关闭");
    document.body.removeChild(el);
  });

  it("取消 → cancel 事件，不调 extract", async () => {
    const extractCalled = vi.fn();
    global.fetch = vi.fn(async (url: string) => {
      if (String(url).endsWith("/archive/scan")) return jsonRes(SCAN_OK);
      if (String(url).endsWith("/files/extract")) { extractCalled(); return jsonRes(EXTRACT_OK); }
      return jsonRes({});
    }) as unknown as typeof fetch;
    const el = mount();
    await flush(el);
    const spy = vi.fn();
    el.addEventListener("cancel", () => spy());
    el.shadowRoot.querySelector("button.plain").click();
    expect(spy).toHaveBeenCalledTimes(1);
    expect(extractCalled).not.toHaveBeenCalled();
    document.body.removeChild(el);
  });
});

describe("isArchiveName / ARCHIVE_EXT_RE", () => {
  it("识别 zip / tar 族，拒绝 rar / 7z / 裸 gz", async () => {
    const { isArchiveName } = await import("../src/api/files");
    expect(isArchiveName("a.zip")).toBe(true);
    expect(isArchiveName("a.TAR.GZ")).toBe(true);
    expect(isArchiveName("a.tgz")).toBe(true);
    expect(isArchiveName("a.tar.bz2")).toBe(true);
    expect(isArchiveName("a.tar.xz")).toBe(true);
    expect(isArchiveName("a.rar")).toBe(false);
    expect(isArchiveName("a.7z")).toBe(false);
    expect(isArchiveName("a.gz")).toBe(false);
    expect(isArchiveName("zip")).toBe(false);
  });
});
