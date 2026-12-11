/** 数字员工（ADR-0070 / ADR-0133）前端纯函数：chat-timeline —— review 条目 → 评审卡节点；
 * 返工指令并入卡内不单独成气泡，评审指令按原位渲染；与回退折叠条同 seq 时的排序。
 *
 * 前端直派入口（选员工 → POST dispatch）已随 ADR-0133 移除：派活只经主会话编排技能。
 */
import { describe, it, expect } from "vitest";
import { buildChatTimeline, mergeTimeline, isReworkOrder, isAssignmentBrief } from "../src/views/chat-timeline";

function item(kind: string, payload: unknown, seq: number) {
  return { kind, payload: JSON.stringify(payload), seq };
}

describe("chat-timeline · 数字员工评审卡", () => {
  it("review 条目 → reviews；其后首条返工指令并入卡，不再出现在 messages", () => {
    const items = [
      item("message_user", { content: "<assignment>\n产物目录：/k/a\n</assignment>\n\n写报告" }, 0),
      item("message_ai", { content: "完成", tool_calls: [] }, 1),
      item("review", { iteration: 1, kind: "review", score: 75, threshold: 90, passed: false, issues: ["缺来源"] }, 2),
      item("message_user", { content: '<rework-order score="75" threshold="90">\n评审意见\n</rework-order>' }, 3),
      item("message_ai", { content: "已补充", tool_calls: [] }, 4),
      item("review", { iteration: 2, kind: "review", score: 93, threshold: 90, passed: true, issues: [] }, 5),
      item("message_ai", { content: " unrelated", tool_calls: [] }, 6),
    ];
    const t = buildChatTimeline(items);
    expect(t.reviews.length).toBe(2);
    expect(t.reviews[0].rework?.content).toContain("rework-order");
    expect(t.reviews[1].rework).toBeNull();          // 达标后无返工
    expect(t.messages.map((m) => m.content)).toEqual([
      "<assignment>\n产物目录：/k/a\n</assignment>\n\n写报告", "完成", "已补充", " unrelated",
    ]);
    const nodes = mergeTimeline(t.dividers, t.messages, t.reviews);
    expect(nodes.map((n) => n.type)).toEqual(["message", "message", "review", "message", "review", "message"]);
  });

  it("评审指令（<review-order>）按原位渲染为 user 气泡，不被摘出", () => {
    const order1 = '<review-order skill="r">\n请评审\n</review-order>';
    const order2 = '<review-order skill="r">\n再评一次\n</review-order>';
    const items = [
      item("message_user", { content: "<assignment>\n写报告</assignment>" }, 0),
      item("message_ai", { content: "完成", tool_calls: [] }, 1),
      item("message_user", { content: order1 }, 2),
      item("message_ai", { content: "评审中", tool_calls: [] }, 3),
      item("review", { iteration: 1, kind: "review", score: 75, threshold: 90, passed: false, issues: [] }, 4),
      item("message_user", { content: '<rework-order score="75" threshold="90">\n返工\n</rework-order>' }, 5),
      item("message_ai", { content: "已补充", tool_calls: [] }, 6),
      item("message_user", { content: order2 }, 7),
      item("review", { iteration: 2, kind: "review", score: 93, threshold: 90, passed: true, issues: [] }, 8),
    ];
    const t = buildChatTimeline(items);
    // 两条评审指令夹在工作回合与评审回合之间，原位保留
    expect(t.messages.map((m) => m.role + ":" + m.content.slice(0, 16))).toEqual([
      "user:<assignment>\n写报告", "assistant:完成", "user:" + order1.slice(0, 16), "assistant:评审中",
      "assistant:已补充", "user:" + order2.slice(0, 16),
    ]);
    // 返工指令仍并入卡；评审卡不持有评审指令
    expect(t.reviews[0].rework?.content).toContain("rework-order");
    expect(t.reviews[1].rework).toBeNull();
    expect("order" in t.reviews[0]).toBe(false);
    const nodes = mergeTimeline(t.dividers, t.messages, t.reviews);
    expect(nodes.map((n) => n.type)).toEqual([
      "message", "message", "message", "message", "review", "message", "message", "review",
    ]);
  });

  it("无产物预检条目也成卡（score=null）", () => {
    const t = buildChatTimeline([
      item("message_user", { content: "x" }, 0),
      item("review", { iteration: 1, kind: "no_artifact", score: null, threshold: 90, passed: false, issues: [] }, 1),
    ]);
    expect(t.reviews[0].review.kind).toBe("no_artifact");
    expect(t.reviews[0].review.score).toBeNull();
  });

  it("普通 user 消息不会被误并入评审卡", () => {
    const t = buildChatTimeline([
      item("review", { iteration: 1, kind: "review", score: 70, threshold: 90, passed: false, issues: [] }, 0),
      item("message_user", { content: "这是用户自己说的话" }, 1),
    ]);
    expect(t.reviews[0].rework).toBeNull();
    expect(t.messages.length).toBe(1);
  });

  it("评审卡与回退折叠条同 seq：折叠条在前", () => {
    const nodes = mergeTimeline(
      [{ pointSeq: 0, boundarySeq: 2, dead: [] }],
      [{ role: "user", content: "a", seq: 0 }],
      [{ seq: 2, review: { iteration: 1, kind: "review", score: 1, threshold: 90, passed: false, issues: [],
        suggestions: [], summary: "", checks: [], error: "" }, rework: null }],
    );
    expect(nodes.map((n) => n.type)).toEqual(["message", "rewind-divider", "review"]);
  });

  it("标签识别", () => {
    expect(isReworkOrder('<rework-order score="1" threshold="90">x</rework-order>')).toBe(true);
    expect(isReworkOrder("rework-order")).toBe(false);
    expect(isAssignmentBrief("<assignment>\n…")).toBe(true);
  });
});
