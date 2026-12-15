import { describe, it, expect, vi, beforeEach } from "vitest";
import { ChatHistoryController } from "../src/utils/chat-history-controller";
import { resetStore } from "./test-utils";
import { store } from "../src/state/store";

const listSessionsMock = vi.fn();
const starSessionMock = vi.fn();
const clearSessionsMock = vi.fn();

vi.mock("../src/api/sessions", () => ({
  listSessions: (...a: unknown[]) => listSessionsMock(...a),
  starSession: (...a: unknown[]) => starSessionMock(...a),
  clearSessions: (...a: unknown[]) => clearSessionsMock(...a),
}));

function makeController(over: Record<string, unknown> = {}) {
  const host = {
    requestUpdate: () => {},
    addController: () => {},
    renderRoot: null as ParentNode | null,
  } as never as import("lit").ReactiveControllerHost & { renderRoot: ParentNode | null };
  const toasts: Array<{ message: string }> = [];
  const c = new ChatHistoryController(host, {
    toast: (message: string) => { toasts.push({ message }); },
    storageKey: "cortex.test.starPin",
    currentSessionId: () => null,
    syncCurrentSessionStar: () => {},
    ...over,
  } as never);
  return { c, toasts, host };
}

describe("ChatHistoryController（AP-1 会话历史域外迁）", () => {
  beforeEach(() => {
    resetStore(store);
    vi.clearAllMocks();
    localStorage.clear();
    listSessionsMock.mockResolvedValue({
      sessions: [
        { id: "a", title: "A", updated_at: "2026-01-01", starred: true },
        { id: "b", title: "B", updated_at: "2026-01-02", starred: false },
      ],
    });
  });

  it("load：拉第 N 页并按服务端 offset/limit 请求", async () => {
    const { c } = makeController();
    await c.load(3);
    expect(listSessionsMock).toHaveBeenCalledWith({ type: "chat", limit: 200, offset: 400 });
    expect(c.page).toBe(3);
  });

  it("load：星标置顶关闭时按时间混排（后端返回 starred DESC）", async () => {
    const { c } = makeController();
    await c.load(1);
    // 默认置顶 → 保持服务端顺序
    expect(c.sessions.map((s) => s.id)).toEqual(["a", "b"]);
    await c.setStarPin(false);
    // 关闭置顶 → 按 updated_at 降序混排
    expect(c.sessions.map((s) => s.id)).toEqual(["b", "a"]);
  });

  it("setStarPin：持久化到 localStorage", async () => {
    const { c } = makeController();
    await c.setStarPin(false);
    expect(localStorage.getItem("cortex.test.starPin")).toBe("0");
    await c.setStarPin(true);
    expect(localStorage.getItem("cortex.test.starPin")).toBe("1");
  });

  it("toggleStar：乐观翻转，失败回滚并 toast", async () => {
    starSessionMock.mockRejectedValueOnce(new Error("boom"));
    const { c, toasts } = makeController();
    await c.load(1);
    await c.toggleStar("b", true);
    expect(c.sessions.find((s) => s.id === "b")?.starred).toBe(false); // 回滚
    expect(toasts[0].message).toContain("加星失败");
  });

  it("toggleStar：成功则同步当前会话星标态", async () => {
    const synced: Array<[string, boolean]> = [];
    const { c } = makeController({
      syncCurrentSessionStar: (id: string, starred: boolean) => synced.push([id, starred]),
    });
    await c.load(1);
    await c.toggleStar("b", true);
    expect(synced).toEqual([["b", true]]);
    expect(c.sessions.find((s) => s.id === "b")?.starred).toBe(true);
  });

  it("clear：加星会话本地保留并 toast 报告", async () => {
    clearSessionsMock.mockResolvedValue({ deleted_count: 5, skipped_starred: 1 });
    const { c, toasts } = makeController();
    await c.load(1);
    await c.clear();
    expect(c.sessions.map((s) => s.id)).toEqual(["a"]); // 加星保留
    expect(toasts[0].message).toContain("已清空 5 条");
    expect(c.clearing).toBe(false);
  });

  it("hasMore：满页时有下一页", async () => {
    listSessionsMock.mockResolvedValue({
      sessions: Array.from({ length: 200 }, (_, i) => ({
        id: `s${i}`, title: "t", updated_at: "2026-01-01", starred: false,
      })),
    });
    const { c } = makeController();
    await c.load(1);
    expect(c.hasMore).toBe(true);
  });

  it("load：响应体异常（缺 sessions 字段）时兜底空列表，不崩溃", async () => {
    // 回归（AP-11）：代理错误页 / 后端字段缺失 → sessions 为 undefined，
    // 原实现直接赋值会让「历史列表长度」读取抛 TypeError，整个对话页白屏
    listSessionsMock.mockResolvedValueOnce({} as never);
    const { c } = makeController();
    await c.load(1);
    expect(c.sessions).toEqual([]);
    expect(c.hasMore).toBe(false);
  });

  it("load：响应体为 null 时同样兜底", async () => {
    listSessionsMock.mockResolvedValueOnce(null as never);
    const { c } = makeController();
    await c.load(1);
    expect(c.sessions).toEqual([]);
  });
});

describe("ChatHistoryController 搜索态（ADR-0062）", () => {
  beforeEach(() => {
    resetStore(store);
    vi.clearAllMocks();
    localStorage.clear();
    listSessionsMock.mockResolvedValue({ sessions: [], matched: 3 });
    clearSessionsMock.mockResolvedValue({ ok: true, deleted_count: 0, skipped_starred: 0 });
  });

  it("默认范围 = text，且从 localStorage 恢复偏好", () => {
    expect(makeController().c.searchScope).toBe("text");
    localStorage.setItem("cortex.history.searchScope", "all");
    expect(makeController().c.searchScope).toBe("all");
  });

  it("startSearch：trim 后为空 → 不进入搜索态、不请求", async () => {
    const { c } = makeController();
    await c.startSearch("   ", "all");
    expect(c.search).toBeNull();
    expect(listSessionsMock).not.toHaveBeenCalled();
  });

  it("startSearch：带 q/scope 请求第 1 页，持久化范围，记录 matched", async () => {
    const { c } = makeController();
    await c.startSearch("  pytest ", "all");
    expect(listSessionsMock).toHaveBeenCalledWith({
      type: "chat", limit: 200, offset: 0, q: "pytest", scope: "all",
    });
    expect(c.search).toEqual({ q: "pytest", scope: "all" });
    expect(c.matched).toBe(3);
    expect(c.page).toBe(1);
    expect(localStorage.getItem("cortex.history.searchScope")).toBe("all");
  });

  it("搜索态下 load（翻页/返回刷新）自动带 q；matched 缺失时回落本页长度", async () => {
    const { c } = makeController();
    await c.startSearch("kw", "text");
    listSessionsMock.mockResolvedValueOnce({ sessions: [{ id: "x" }, { id: "y" }] });
    await c.load(2);
    expect(listSessionsMock).toHaveBeenLastCalledWith({
      type: "chat", limit: 200, offset: 200, q: "kw", scope: "text",
    });
    expect(c.matched).toBe(2);
  });

  it("exitSearch：清空搜索态并回第 1 页完整列表（不带 q）", async () => {
    const { c } = makeController();
    await c.startSearch("kw", "text");
    await c.exitSearch();
    expect(c.search).toBeNull();
    expect(c.matched).toBeNull();
    expect(listSessionsMock).toHaveBeenLastCalledWith({ type: "chat", limit: 200, offset: 0 });
  });

  it("搜索态 clear：DELETE 带 q/scope，且清空后保留搜索态重新查询", async () => {
    const { c } = makeController();
    await c.startSearch("kw", "all");
    listSessionsMock.mockClear();
    await c.clear();
    expect(clearSessionsMock).toHaveBeenCalledWith("chat", { q: "kw", scope: "all" });
    expect(c.search).toEqual({ q: "kw", scope: "all" });
    expect(listSessionsMock).toHaveBeenCalledWith({
      type: "chat", limit: 200, offset: 0, q: "kw", scope: "all",
    });
  });

  it("非搜索态 clear：DELETE 不带搜索参数（原行为）", async () => {
    const { c } = makeController();
    await c.clear();
    expect(clearSessionsMock).toHaveBeenCalledWith("chat", undefined);
  });

  it("sessionFilter：默认两类都显示；setSessionFilter 持久化且可读回", async () => {
    const { c } = makeController();
    expect(c.sessionFilter).toEqual({ normal: true, orchestration: true });
    await c.setSessionFilter({ normal: false, orchestration: true });
    expect(localStorage.getItem("cortex.history.sessionFilter")).toBe(
      JSON.stringify({ normal: false, orchestration: true }),
    );
    // 新建 controller 从 localStorage 读回
    const { c: c2 } = makeController();
    expect(c2.sessionFilter).toEqual({ normal: false, orchestration: true });
    // 损坏存储值回落默认
    localStorage.setItem("cortex.history.sessionFilter", "{bad json");
    const { c: c3 } = makeController();
    expect(c3.sessionFilter).toEqual({ normal: true, orchestration: true });
  });
});
