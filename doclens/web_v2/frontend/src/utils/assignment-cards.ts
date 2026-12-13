/** 派活卡（ADR-0068）：主会话里 dispatch_employee 工具步骤 → 归属锚点。
 *
 * 编排五工具（dispatch_employee / get_assignment / wait_assignment /
 * stop_assignment）不再进通用 tool-trace：它们的 JSON 入参出参不是给人看的，
 * 用户要看的是「派了谁、做什么、结果如何」。这里把同一条 AI 消息里的相关
 * tool_steps 聚合为一张卡片：
 * - dispatch 提供员工名 / 任务摘要 / request_id / assignment_id；
 * - 后续 get_assignment / wait_assignment / stop_assignment 的 tool_result
 *   按 assignment_id 回填最新状态（历史回放零额外请求）；
 * - 卡片点击跳转派活会话，进行中可停止。
 */

import type { ToolStep } from "../state/types";

export const DISPATCH_TOOL = "dispatch_employee";
export const ASSIGNMENT_TOOLS = new Set([
  DISPATCH_TOOL, "get_assignment", "wait_assignment", "stop_assignment",
]);

export interface AssignmentInfo {
  assignment_id: string;
  employee_id: string | null;
  employee_name: string | null;
  status: string | null;
  outcome: string | null;
  score: number | null;
  request_id: string | null;
  artifact_dir: string | null;
  task: string | null;
  stopped: boolean | null;
  /** ADR-0134：免检通过——passed 不代表分数过阈值 */
  unconditional: boolean | null;
  acceptance_criteria: string | null;
}

/** 派活工具步骤（给 chat-message / chat-stream 过滤 trace 用）。 */
export function isAssignmentTool(name: string): boolean {
  return ASSIGNMENT_TOOLS.has(name);
}

export function parseAssignmentOutput(output: string | undefined): Record<string, unknown> | null {
  if (!output) return null;
  try {
    const v = JSON.parse(output);
    return v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

function merge(target: AssignmentInfo, src: Record<string, unknown>): void {
  const sid = src.assignment_id ?? src.session_id;
  if (typeof sid === "string" && sid) target.assignment_id = sid;
  for (const key of ["employee_id", "employee_name", "status", "outcome", "request_id", "artifact_dir"] as const) {
    const v = src[key];
    if (typeof v === "string") (target as unknown as Record<string, unknown>)[key] = v;
  }
  if (typeof src.score === "number") target.score = src.score;
  if (typeof src.stopped === "boolean") target.stopped = src.stopped;
  if (typeof src.unconditional === "boolean") target.unconditional = src.unconditional;
  if (typeof src.acceptance_criteria === "string" && src.acceptance_criteria) {
    target.acceptance_criteria = src.acceptance_criteria;
  }
}

/** 一条 AI 消息的全部 tool_steps → 派活卡列表（按 assignment_id 聚合，保序）。 */
export function assignmentCardsOf(steps: ToolStep[] | undefined): AssignmentInfo[] {
  const byId = new Map<string, AssignmentInfo>();
  const order: string[] = [];
  for (const s of steps ?? []) {
    if (!isAssignmentTool(s.name)) continue;
    const out = parseAssignmentOutput(s.output);
    if (!out) continue;
    const id = typeof out.assignment_id === "string" && out.assignment_id
      ? out.assignment_id
      : typeof out.session_id === "string" ? out.session_id : "";
    if (!id) continue;
    let info = byId.get(id);
    if (!info) {
      info = {
        assignment_id: id, employee_id: null, employee_name: null,
        status: null, outcome: null, score: null, request_id: null,
        artifact_dir: null, task: null, stopped: null,
        unconditional: null, acceptance_criteria: null,
      };
      byId.set(id, info);
      order.push(id);
    }
    merge(info, out);
    if (s.name === DISPATCH_TOOL) {
      const task = s.input?.task;
      if (typeof task === "string") info.task = task;
      const rid = s.input?.request_id;
      if (typeof rid === "string" && rid) info.request_id = rid;
      const ac = s.input?.acceptance_criteria;
      if (typeof ac === "string" && ac) info.acceptance_criteria = ac;
    }
  }
  return order.map((id) => byId.get(id)!);
}

/** 状态徽标（文案 / 样式类）。进行中 = 尚无 outcome 且未标记停止。 */
export function assignmentStatusOf(info: AssignmentInfo): { text: string; cls: string } {
  const outcome = info.outcome;
  if (!outcome) {
    if (info.stopped) return { text: "停止中…", cls: "warn" };
    return { text: "进行中", cls: "running" };
  }
  if (outcome === "passed") {
    // 免检通过（ADR-0134）：不用 ✓，分数只是参考
    if (info.unconditional) return { text: `免检通过 · ${info.score ?? ""} 分`.trim(), cls: "uncond" };
    return { text: `✓ ${info.score ?? ""}`.trim(), cls: "passed" };
  }
  if (outcome === "exhausted") return { text: `未达标 ${info.score ?? ""}`.trim(), cls: "warn" };
  if (outcome === "budget_exhausted") return { text: "预算耗尽", cls: "warn" };
  if (outcome === "review_failed") return { text: "评审失败", cls: "failed" };
  if (outcome === "stopped") return { text: "已停止", cls: "warn" };
  return { text: "已中断", cls: "warn" };
}

/** 任务摘要：取首行（去掉 markdown 标题符号），限 120 字。 */
export function taskSummary(task: string | null): string {
  if (!task) return "";
  const first = task.split("\n").map((l) => l.trim()).find((l) => l.length > 0) ?? "";
  const clean = first.replace(/^#+\s*/, "");
  return clean.length > 120 ? `${clean.slice(0, 120)}…` : clean;
}
