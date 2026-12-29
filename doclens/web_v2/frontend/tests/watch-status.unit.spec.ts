import { describe, expect, it } from "vitest";
import { watchStatusLabel } from "../src/utils/watch-status";
import type { WatcherStatus } from "../src/state/types";

const base: WatcherStatus = {
  running: true,
  reindexing: false,
  changed_count: 0,
  last_reindex_at: null,
  last_doc_count: 42,
  last_success: true,
};

describe("watchStatusLabel 对话期监控暂停", () => {
  it("暂停中且无待更新变化显示对话暂停", () => {
    const r = watchStatusLabel({ ...base, paused: true });
    expect(r.cls).toBe("warn");
    expect(r.label).toContain("对话暂停");
  });

  it("暂停中有变化时附带待更新计数", () => {
    const r = watchStatusLabel({ ...base, paused: true, changed_count: 3 });
    expect(r.label).toContain("3");
    expect(r.label).toContain("暂停");
  });

  it("reindexing 优先于 paused，未运行优先于 paused", () => {
    expect(watchStatusLabel({ ...base, paused: true, reindexing: true }).label).toContain("更新中");
    expect(watchStatusLabel({ ...base, paused: true, running: false }).label).toContain("监控关");
  });

  it("未暂停时保持原口径", () => {
    expect(watchStatusLabel(base).label).toContain("监控");
    expect(watchStatusLabel({ ...base, changed_count: 2 }).label).toContain("待更新 2");
  });
});
