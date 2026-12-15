/** 自动化编排 API 客户端（ADR-0138）。 */
import { request } from "./client";

export type ScheduleKind = "once" | "daily" | "weekly" | "hourly" | "interval";

export interface AutomationTask {
  id: string;
  name: string;
  instruction: string;
  schedule_kind: ScheduleKind;
  schedule: Record<string, unknown>;
  next_run_at: string | null;
  last_run_at: string | null;
  enabled: boolean;
  expired: boolean;
  created_at: string;
  updated_at: string;
}

export interface AutomationTaskInput {
  name: string;
  instruction: string;
  schedule_kind: ScheduleKind;
  schedule: Record<string, unknown>;
  enabled?: boolean;
}

export type AutomationRunStatus =
  | "queued"
  | "running"
  | "completed"
  | "failed"
  | "stopped"
  | "interrupted"
  | "canceled";

export interface AutomationRun {
  id: string;
  task_id: string | null;
  origin: "schedule" | "mail" | string;
  title: string;
  instruction: string;
  mail_message_id: string | null;
  mail_subject: string | null;
  status: AutomationRunStatus;
  session_id: string | null;
  outcome: string;
  error: string;
  notice_created: string;
  notice_finished: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface AutomationSettings {
  max_concurrent: number;
  mail_poll_enabled: boolean;
  mail_poll_interval_seconds: number;
  mail_poll_keywords: string;
  mail_poll_days: number;
}

export interface AutomationOverview {
  tasks: AutomationTask[];
  running: AutomationRun[];
  queued: AutomationRun[];
  recent: AutomationRun[];
  settings: AutomationSettings;
  imap_configured: boolean;
}

export async function getOverview(): Promise<AutomationOverview> {
  return request<AutomationOverview>("/api/automation");
}

export async function createTask(input: AutomationTaskInput): Promise<AutomationTask> {
  return request<AutomationTask>("/api/automation/tasks", { method: "POST", json: input });
}

export async function updateTask(
  id: string,
  patch: Partial<AutomationTaskInput>,
): Promise<AutomationTask> {
  return request<AutomationTask>(`/api/automation/tasks/${encodeURIComponent(id)}`, {
    method: "PUT",
    json: patch,
  });
}

export async function deleteTask(id: string): Promise<void> {
  await request<{ ok: true }>(`/api/automation/tasks/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

export async function updateSettings(
  patch: Partial<AutomationSettings>,
): Promise<AutomationSettings> {
  return request<AutomationSettings>("/api/automation/settings", { method: "PUT", json: patch });
}

export async function stopRun(id: string): Promise<{ stopped: boolean; run: AutomationRun }> {
  return request<{ stopped: boolean; run: AutomationRun }>(
    `/api/automation/runs/${encodeURIComponent(id)}/stop`,
    { method: "POST" },
  );
}
