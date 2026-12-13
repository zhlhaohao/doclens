/** 数字员工 API 客户端（ADR-0070/0063）。 */
import { request } from "./client";

export interface Employee {
  id: string;
  name: string;
  description: string;
  /** 工作模式（ADR-0071）：先做后评 | 先评后做（预检 → 修复 → 复审） */
  work_mode: "work_first" | "review_first";
  /** 审查范围（review_first 必填）：既有对象所在目录，相对知识库工作目录 */
  review_scope: string | null;
  /** 可写整个知识库（ADR-0134）：写入边界取知识库根而非产物目录，与工作模式解耦 */
  workdir_write: boolean;
  /** 免检通过（ADR-0134）：评审照跑但分数不决定去留，提交即达标、不返工 */
  unconditional_pass: boolean;
  /** 启用开关：停用后不可派活、不进派活清单（进行中的不受影响） */
  enabled: boolean;
  prompt: string;
  tools_allow: string[];
  tools_deny: string[];
  skills_allow: string[];
  review_skill: string;
  model_preset_id: string;
  review_model_presets: string[];
  thinking_depth: "auto" | "off" | "low" | "medium" | "high";
  artifact_root: string;
  template_path: string | null;
  review_criteria: string;
  score_threshold: number;
  max_iterations: number;
  token_budget: number;
  max_tool_rounds: number;
  review_tool_rounds: number;
  created_at: string;
  updated_at: string;
  /** 派生：模型预设已不存在（不可派活） */
  model_missing: boolean;
  review_model_missing: boolean;
  skills_missing: string[];
}

export type EmployeeInput = Omit<Employee, "id" | "created_at" | "updated_at" | "model_missing" | "review_model_missing" | "skills_missing" | "enabled">;

export interface ToolCatalogItem {
  name: string;
  group: "builtin" | "kb" | "mcp";
  server: string | null;
  writable: boolean;
  forbidden: boolean;
}

export interface SkillCatalogItem {
  name: string;
  description: string;
}

export interface RunInfo {
  session_id: string;
  started_at: string;
  iteration: number;
}

export async function listEmployees(): Promise<Employee[]> {
  const r = await request<{ employees: Employee[] }>("/api/employees");
  return r.employees;
}

export async function getEmployee(id: string): Promise<Employee> {
  return request<Employee>(`/api/employees/${encodeURIComponent(id)}`);
}

export async function createEmployee(input: EmployeeInput): Promise<Employee> {
  return request<Employee>("/api/employees", { method: "POST", json: input });
}

export async function updateEmployee(id: string, patch: Partial<EmployeeInput>): Promise<Employee> {
  return request<Employee>(`/api/employees/${encodeURIComponent(id)}`, { method: "PUT", json: patch });
}

/** 删除；有进行中派活时后端 409，抛出的 Error.message 为后端 detail。 */
export async function deleteEmployee(id: string): Promise<void> {
  await request<{ ok: true }>(`/api/employees/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** 启用/停用——前端唯一的员工写入口（增删改只在后端 CRUD 路由，UI 不暴露）。 */
export async function setEmployeeEnabled(id: string, enabled: boolean): Promise<Employee> {
  return request<Employee>(`/api/employees/${encodeURIComponent(id)}/enabled`, {
    method: "POST",
    json: { enabled },
  });
}

export async function getToolCatalog(): Promise<ToolCatalogItem[]> {
  const r = await request<{ tools: ToolCatalogItem[] }>("/api/employees/tools");
  return r.tools;
}

export async function getSkillCatalog(): Promise<SkillCatalogItem[]> {
  const r = await request<{ skills: SkillCatalogItem[] }>("/api/employees/skills");
  return r.skills;
}

export async function getRunning(id: string): Promise<RunInfo | null> {
  const res = await fetch(`/api/employees/${encodeURIComponent(id)}/running`, { credentials: "same-origin" });
  if (res.status === 204) return null;
  if (!res.ok) throw new Error(`查询进行中派活失败（${res.status}）`);
  return (await res.json()) as RunInfo;
}

/** 会话里留档的派活事件（自定义 kind 条目；由 sessions detail 透出）。 */
export interface ReviewEvent {
  iteration: number;
  kind: "review" | "no_artifact" | "failed";
  /** 评审阶段（ADR-0071）：预检 | 评审/复审 */
  phase?: "review" | "pre_review";
  score: number | null;
  threshold: number;
  passed: boolean;
  issues: string[];
  suggestions: string[];
  summary: string;
  checks: { name: string; value: string; pass: boolean }[];
  error: string;
  /** 宿主度量（ADR-0072）：null = 本次未度量（任务无明示要求 / 先评后做） */
  measures?: MeasuresEvent | null;
  /** 封顶前的模型原分（ADR-0072）；null = 未封顶 */
  raw_score?: number | null;
}

/** 任务明示要求的度量结果（ADR-0072）。requirements 为解析出的要求；四组度量按需出现。 */
export interface MeasuresEvent {
  requirements: { kind: "length" | "sections" | "sources" | "figures"; tier: "strict" | "flex" | "vague" | "generic"; min: number | null; max: number | null; unit: string; label: string; quote: string }[];
  length: { cjk: number; words: number; files: ({ path: string; cjk: number; words: number } | { path: string; skipped: string })[] } | null;
  sections: { levels: Record<string, number>; top_content_count: number; total_without_title: number; headings: [number, string, boolean][] } | null;
  sources: { arxiv: number; web: number; total: number; items: { kind: "arxiv" | "web"; ref: string }[] } | null;
  /** 图表（ADR-0072 扩展）：产物目录内图片文件 + 正文另引用；items 为去重后的图片相对路径 */
  figures: { files: number; embedded: number; total: number; embedded_in_artifact?: number; items: { path: string; embedded: boolean; in_artifact?: boolean }[]; error?: string } | null;
  /** 明确要求里未达标项的标签（非空 → 已封顶） */
  unmet: string[];
  error?: string;
}

export type AssignmentOutcome = "passed" | "exhausted" | "review_failed" | "stopped" | "interrupted" | "budget_exhausted";

export interface AssignmentStartEvent {
  employee_id: string;
  employee_name: string;
  artifact_dir: string;
  threshold: number;
  max_iterations: number;
  task: string;
  work_mode?: "work_first" | "review_first";
  review_scope?: string;
  /** ADR-0134：本次派活的验收标准 / 员工是否免检通过 / 是否全库可写 */
  acceptance_criteria?: string;
  unconditional_pass?: boolean;
  workdir_write?: boolean;
}

export interface AssignmentEndEvent {
  outcome: AssignmentOutcome;
  score: number | null;
  iterations: number;
  employee_id: string | null;
  tokens_spent?: number;
  token_budget?: number;
  /** ADR-0134：免检通过——passed 不代表分数过阈值；带评审要点供结局卡如实转述 */
  unconditional?: boolean;
  unconditional_pass?: boolean;
  review_issues?: string[];
  review_summary?: string;
}

/** 派活状态投影（ADR-0068 派活卡轮询用）：get_assignment 服务语义。 */
export interface AssignmentState {
  assignment_id: string;
  session_id: string;
  employee_id: string | null;
  employee_name: string;
  status: "running" | "completed" | "stopped" | "failed";
  outcome: AssignmentOutcome | null;
  qualified: boolean;
  score: number | null;
  iteration: number;
  request_id: string | null;
  origin_scope: string | null;
  artifact_dir: string;
  delivery_summary: string;
  deliverables: { path: string; purpose?: string }[];
  modified_files: string[];
  delivery_verified: boolean;
  delivery_declared: boolean;
  tokens_spent: number;
  token_budget: number;
  unqualified_delivery: boolean;
  /** ADR-0134 */
  workdir_write?: boolean;
  unconditional_pass?: boolean;
  acceptance_criteria?: string;
  unconditional?: boolean;
  review_issues?: string[];
  review_summary?: string;
}

/** 查询派活状态（主会话派活卡轮询）。404 抛出（派活会话已删除），调用方停止轮询。 */
export async function getAssignment(assignmentId: string): Promise<AssignmentState> {
  return request<AssignmentState>(`/api/assignments/${encodeURIComponent(assignmentId)}`);
}

/** 停止派活（主会话派活卡 / 级联停止同一入口）。已结束幂等返回 stopped=false。 */
export async function stopAssignment(assignmentId: string): Promise<{ stopped: boolean }> {
  return request<{ stopped: boolean }>(`/api/assignments/${encodeURIComponent(assignmentId)}/stop`, {
    method: "POST",
  });
}
