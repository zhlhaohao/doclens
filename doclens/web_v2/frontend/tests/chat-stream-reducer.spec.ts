import { describe, it, expect } from "vitest";
import {
  applyInterjectEvent,
  applyFallbackEvent,
  applyUserSeqEvent,
  applyCacheMissEvent,
} from "../src/utils/chat-stream-reducer";
import type { ChatMessage } from "../src/state/types";

const base = (): ChatMessage[] => [
  { role: "user", content: "问题" },
  { role: "assistant", content: "", tool_steps: [] },
];

describe("chat-stream-reducer sideband events", () => {
  it("interject_ack 追加 running 卡，interject_report 回填并标记 done", () => {
    const a = applyInterjectEvent(base(), { type: "interject_ack", tool_use_id: "ij1", question: "补充条件" } as never);
    expect(a.ack).toBe(true);
    expect(a.messages[1].tool_steps?.[0]).toMatchObject({ name: "user_interject", status: "running" });
    const b = applyInterjectEvent(a.messages, { type: "interject_report", tool_use_id: "ij1", text: "好的" } as never);
    expect(b.ack).toBe(false);
    expect(b.messages[1].tool_steps?.[0]).toMatchObject({ output: "好的", status: "done" });
    expect(a.messages[1].tool_steps?.[0].status).toBe("running"); // 不可变
  });

  it("fallback searching 建卡，switched/failed 回填并给出 lastSwitch", () => {
    const s = applyFallbackEvent(base(), { type: "fallback", phase: "searching", from_model: "A", reason: "quota" } as never);
    expect(s.messages[1].tool_steps).toHaveLength(1);
    const ok = applyFallbackEvent(s.messages, { type: "fallback", phase: "switched", from_model: "A", to_model: "B", detail: "done" } as never);
    expect(ok.switched).toBe(true);
    expect(ok.lastSwitch?.fallback).toBeTruthy();
    expect(ok.messages[1].tool_steps?.[0].status).toBe("done");
  });

  it("user_seq 绑定最后一条无 seq 的 user 消息；cache_miss 挂到末条 assistant", () => {
    const m: ChatMessage[] = [
      { role: "user", content: "q1", seq: 5 },
      { role: "user", content: "q2" },
      { role: "assistant", content: "ans" },
    ];
    const u = applyUserSeqEvent(m, 9);
    expect(u[0].seq).toBe(5);
    expect(u[1].seq).toBe(9);
    const c = applyCacheMissEvent(u, { type: "cache_miss", hit_ratio: 0.5, cache_read: 10, total_input: 20, baseline_input: 20, reason: "new_tools" } as never);
    expect(c[2].cacheMiss).toMatchObject({ hit_ratio: 0.5, reason: "new_tools" });
  });
});
