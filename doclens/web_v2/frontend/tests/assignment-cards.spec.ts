/** 派活归属（ADR-0068）前端单元测试：
 * - assignment-cards：编排工具步骤 → 派活卡聚合（dispatch 起手、
 *   get/wait/stop 按 assignment_id 回填、错误输出与坏 JSON 容错、任务摘要）；
 * - traceStepsOf：编排工具不进通用思考过程；
 * - chat-history-controller：有归属且未加星的派活会话折叠为主会话子行，
 *   加星 / 父会话不在本页 / 无归属时维持平铺。
 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import {
  assignmentCardsOf, assignmentStatusOf, taskSummary, isAssignmentTool,
} from "../src/utils/assignment-cards";
import { traceStepsOf } from "../src/components/chat-tool-trace";
import type { ToolStep } from "../src/state/types";

function step(name: string, input: Record<string, unknown>, output?: unknown): ToolStep {
  return {
    tool_use_id: `${name}-1`, name, input,
    output: output === undefined ? undefined : typeof output === "string" ? output : JSON.stringify(output),
    status: "done",
  };
}

const dispatchOut = {
  assignment_id: "a1", session_id: "a1", employee_id: "e1", employee_name: "研究员",
  artifact_dir: "员工产物/a1", status: "running", outcome: null,
  qualified: false, request_id: "research-1", origin_scope: "session:main",
};

describe("assignment-cards · 聚合", () => {
  it("dispatch 起手：员工名 / 任务摘要 / request_id / 进行中", () => {
    const cards = assignmentCardsOf([
      step("dispatch_employee", { employee_id: "e1", task: "# 调研\n对比 5G 与 6G", request_id: "research-1" }, dispatchOut),
    ]);
    expect(cards.length).toBe(1);
    expect(cards[0].employee_name).toBe("研究员");
    expect(cards[0].request_id).toBe("research-1");
    expect(cards[0].assignment_id).toBe("a1");
    expect(taskSummary(cards[0].task)).toBe("调研");
    expect(assignmentStatusOf(cards[0]).text).toBe("进行中");
  });

  it("wait_assignment 按 assignment_id 回填结局（跨步骤聚合）", () => {
    const cards = assignmentCardsOf([
      step("dispatch_employee", { task: "写报告", request_id: "r1" }, dispatchOut),
      step("wait_assignment", { assignment_id: "a1", timeout_seconds: 30 }, {
        ...dispatchOut, status: "completed", outcome: "passed", score: 95,
      }),
    ]);
    expect(cards.length).toBe(1); // 同一 assignment_id 只出一张卡
    expect(assignmentStatusOf(cards[0]).text).toBe("✓ 95");
    expect(assignmentStatusOf(cards[0]).cls).toBe("passed");
  });

  it("多次派活 → 多卡保序；wait 只更新自己的卡", () => {
    const out2 = { ...dispatchOut, assignment_id: "a2", session_id: "a2", employee_name: "程序员" };
    const cards = assignmentCardsOf([
      step("dispatch_employee", { task: "调研", request_id: "r1" }, dispatchOut),
      step("dispatch_employee", { task: "实现", request_id: "i1" }, out2),
      step("get_assignment", { assignment_id: "a1" }, { ...dispatchOut, outcome: "passed", score: 90 }),
    ]);
    expect(cards.map((c) => c.assignment_id)).toEqual(["a1", "a2"]);
    expect(cards[0].outcome).toBe("passed");
    expect(cards[1].outcome).toBeNull(); // 不受影响
  });

  it("错误输出 / 坏 JSON / 无 id：不出卡", () => {
    expect(assignmentCardsOf([
      step("dispatch_employee", { task: "x" }, '{"error":{"code":"EMPLOYEE_BUSY"}}'),
    ])).toEqual([]);
    expect(assignmentCardsOf([step("get_assignment", {}, "not-json")])).toEqual([]);
    expect(assignmentCardsOf([step("get_assignment", {}, { status: "running" })])).toEqual([]);
    expect(assignmentCardsOf(undefined)).toEqual([]);
  });

  it("stop_assignment 的 stopped=true 合并为「停止中…」（尚无结局）", () => {
    const cards = assignmentCardsOf([
      step("dispatch_employee", { task: "x", request_id: "r" }, dispatchOut),
      step("stop_assignment", { assignment_id: "a1" }, { stopped: true, assignment_id: "a1" }),
    ]);
    expect(assignmentStatusOf(cards[0]).text).toBe("停止中…");
  });

  it("非编排工具不识别", () => {
    expect(isAssignmentTool("bash")).toBe(false);
    expect(isAssignmentTool("list_employees")).toBe(false); // 选人不是派活
    expect(isAssignmentTool("dispatch_employee")).toBe(true);
    expect(isAssignmentTool("wait_assignment")).toBe(true);
  });

  it("结局文案：exhausted / budget / failed / stopped / interrupted", () => {
    const base = assignmentCardsOf([
      step("dispatch_employee", { task: "x", request_id: "r" }, dispatchOut),
    ])[0];
    expect(assignmentStatusOf({ ...base, outcome: "exhausted", score: 70 }).text).toBe("未达标 70");
    expect(assignmentStatusOf({ ...base, outcome: "budget_exhausted" }).text).toBe("预算耗尽");
    expect(assignmentStatusOf({ ...base, outcome: "review_failed" }).cls).toBe("failed");
    expect(assignmentStatusOf({ ...base, outcome: "stopped" }).text).toBe("已停止");
    expect(assignmentStatusOf({ ...base, outcome: "interrupted" }).text).toBe("已中断");
  });

  it("任务摘要：空任务 / 长任务截断", () => {
    expect(taskSummary(null)).toBe("");
    expect(taskSummary("\n\n  \n实际首行")).toBe("实际首行");
    expect(taskSummary("x".repeat(200)).length).toBe(121); // 120 + …
  });
});

describe("traceStepsOf · 编排工具剔除", () => {
  it("编排四工具不进通用思考过程，其余保留", () => {
    const steps = [
      step("dispatch_employee", {}, dispatchOut),
      step("bash", { command: "ls" }, "ok"),
      step("wait_assignment", {}, dispatchOut),
      step("get_assignment", {}, dispatchOut),
      step("stop_assignment", {}, { stopped: true }),
      step("ask_user_question", {}, ""),
      step("check_background", {}, ""),
    ];
    expect(traceStepsOf(steps).map((s) => s.name)).toEqual(["bash"]);
  });
});

// ---- 历史列表折叠 ----
import { ChatHistoryController } from "../src/utils/chat-history-controller";
import { resetStore } from "./test-utils";
import { store } from "../src/state/store";

const listSessionsMock = vi.fn();
vi.mock("../src/api/sessions", () => ({
  listSessions: (...a: unknown[]) => listSessionsMock(...a),
  starSession: vi.fn(),
  clearSessions: vi.fn(),
}));

function makeController() {
  const host = { requestUpdate: () => {}, addController: () => {}, renderRoot: null } as never;
  return new ChatHistoryController(host, {
    toast: () => {}, storageKey: "cortex.test.starPin.0068",
    currentSessionId: () => null, syncCurrentSessionStar: () => {},
  } as never);
}

function sessionRow(id: string, over: Record<string, unknown> = {}) {
  return {
    id, type: "chat", title: id, preview: "", updated_at: "2026-01-01",
    message_count: 0, starred: false, ...over,
  };
}

describe("ChatHistoryController · 派活归属折叠（ADR-0068）", () => {
  beforeEach(() => {
    resetStore(store);
    vi.clearAllMocks();
    localStorage.clear();
  });

  it("有归属的派活会话收进主会话子行，不再平铺", async () => {
    listSessionsMock.mockResolvedValue({
      sessions: [
        sessionRow("main", {
          assignments: [{ id: "a1", title: "派活：调研", outcome: "passed", score: 95, iterations: 2 }],
        }),
        sessionRow("a1", { mode: "employee", origin_session_id: "main", assignment: { outcome: "passed", score: 95, iterations: 2 } }),
      ],
    });
    const c = makeController();
    await c.load(1);
    expect(c.sessions.map((s) => s.id)).toEqual(["main"]);
    expect(c.sessions[0].assignments?.length).toBe(1);
  });

  it("加星派活会话维持平铺（逃生门）", async () => {
    listSessionsMock.mockResolvedValue({
      sessions: [
        sessionRow("main", { assignments: [] }),
        sessionRow("a1", { mode: "employee", origin_session_id: "main", starred: true }),
      ],
    });
    const c = makeController();
    await c.load(1);
    expect(c.sessions.map((s) => s.id)).toEqual(["main", "a1"]);
  });

  it("父会话不在本页：派活会话维持平铺（不丢记录）", async () => {
    listSessionsMock.mockResolvedValue({
      sessions: [sessionRow("a1", { mode: "employee", origin_session_id: "main" })],
    });
    const c = makeController();
    await c.load(1);
    expect(c.sessions.map((s) => s.id)).toEqual(["a1"]);
  });

  it("无归属（HTTP/MCP 直派）：平铺", async () => {
    listSessionsMock.mockResolvedValue({
      sessions: [sessionRow("a1", { mode: "employee" })],
    });
    const c = makeController();
    await c.load(1);
    expect(c.sessions.map((s) => s.id)).toEqual(["a1"]);
  });
});
