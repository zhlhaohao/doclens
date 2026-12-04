import { request } from "./client";
import type { Session } from "../state/types";

/** 会话模式：search 用 "keyword" | "grep"；chat 技能会话用 "skill"（提取式引文策展） */
export type SessionMode = "keyword" | "grep" | "skill";

export interface CreateSessionResponse extends Pick<Session, "id" | "type" | "title" | "preview" | "mode"> {}

export async function createSession(req: { type: "search" | "chat"; title: string; preview?: string; mode?: SessionMode }): Promise<CreateSessionResponse> {
  return request<CreateSessionResponse>("/api/sessions", { method: "POST", json: req });
}

/** 按 (type, title, mode) 原子地查找或新建会话；用于 search 历史去重。 */
export async function findOrCreateSession(req: { type: "search" | "chat"; title: string; preview?: string; mode?: SessionMode }): Promise<CreateSessionResponse> {
  return request<CreateSessionResponse>("/api/sessions/find-or-create", { method: "POST", json: req });
}

/** 会话搜索范围（ADR-0062）：text = 对话正文（用户提问 + AI 回答正文）；
 *  all = 正文 + 工具往返（tool call / tool result）。 */
export type SessionSearchScope = "text" | "all";

export interface ListSessionsParams {
  type?: "search" | "chat";
  limit?: number;
  offset?: number;
  /** 关键字（整串子串、不区分大小写）；缺省不过滤。 */
  q?: string;
  /** 搜索范围，缺省 text。 */
  scope?: SessionSearchScope;
}

export interface ListSessionsResponse {
  sessions: Session[];
  returned: number;
  /** 搜索时的命中会话总数；非搜索为 null/undefined。 */
  matched?: number | null;
}

export async function listSessions(params: ListSessionsParams): Promise<ListSessionsResponse> {
  const sp = new URLSearchParams();
  if (params.type) sp.set("type", params.type);
  if (params.limit) sp.set("limit", String(params.limit));
  if (params.offset) sp.set("offset", String(params.offset));
  if (params.q) sp.set("q", params.q);
  if (params.scope) sp.set("scope", params.scope);
  return request<ListSessionsResponse>(`/api/sessions?${sp}`, { method: "GET" });
}

/** 会话条目（kind/payload/seq/created_at）——buildChatTimeline/aggregate* 消费 */
export interface SessionItemDTO {
  kind: string;
  payload: string;
  seq?: number;
  created_at?: string | null;
}

/** 会话详情：元数据（generating/context_window）+ 条目列表。 */
export interface SessionDetail {
  id: string;
  type: "search" | "chat";
  title: string;
  preview: string;
  updated_at: string;
  message_count: number;
  mode?: string | null;
  starred?: boolean;
  /** 断开续跑恢复态（ADR-0028）：后端仍在生成 */
  generating: boolean;
  /** 实时上下文窗口（与压缩决策同源）；0 = 未装配，前端回落 usage 快照 */
  context_window?: number;
  /** 派活归属（ADR-0068）：员工条面包屑「来自：主会话标题 › request_id」。
   *  非派活会话三字段均缺省；来源已删除 → origin_title = null。 */
  origin_session_id?: string | null;
  origin_request_id?: string | null;
  origin_title?: string | null;
  items: SessionItemDTO[];
}

/** 拉取会话详情。metaOnly=true 只回元数据（items 置空）——轮询 generating
 *  等场景省全量条目传输（长会话 items 可达几百 KB）。 */
export async function fetchSessionDetail(
  sessionId: string,
  opts: { metaOnly?: boolean } = {},
): Promise<SessionDetail> {
  const qs = opts.metaOnly ? "?meta_only=true" : "";
  return request<SessionDetail>(`/api/sessions/${sessionId}${qs}`, { method: "GET" });
}

/** 生成中的实时 tool trace 快照（断开续跑事件真空补齐，2026-10-27）：
 *  重进/切回生成中会话时拉取，重建思考 pane 里断开期间已发生的步骤。 */
export interface TraceStepDTO {
  tool_use_id: string;
  name: string;
  input: Record<string, unknown>;
  output?: string;
  is_error?: boolean;
  duration_ms?: number;
  status?: "running";
}

export async function fetchChatTrace(
  sessionId: string,
): Promise<{ generating: boolean; steps: TraceStepDTO[]; thinking?: string }> {
  return request(`/api/chat/trace?session_id=${encodeURIComponent(sessionId)}`, { method: "GET" });
}

/** 手动压缩会话历史（ADR-0026）：LLM 摘要落库 compacted 条目。
 *  compacted_text = 压缩产物可读转录（copy 按钮拷贝供人审核，2026-10-10）。 */
export async function compactSession(
  sessionId: string,
): Promise<{ ok: boolean; id: string; pre_tokens: number; post_tokens: number; compacted_text?: string }> {
  return request(`/api/sessions/${sessionId}/compact`, { method: "POST" });
}

/** 人工改名（2026-09-17）：后端 trim + 1000 字符截断，不刷新 updated_at。 */
export async function renameSession(sessionId: string, title: string): Promise<{ ok: boolean; id: string; title: string }> {
  return request(`/api/sessions/${sessionId}/title`, { method: "PATCH", json: { title } });
}

/** 加星/取消加星（2026-09-17）：置顶 + 删除保护；不刷新 updated_at。 */
export async function starSession(sessionId: string, starred: boolean): Promise<{ ok: boolean; id: string; starred: boolean }> {
  return request(`/api/sessions/${sessionId}/star`, { method: "PATCH", json: { starred } });
}

export async function deleteSession(sessionId: string): Promise<void> {
  await request(`/api/sessions/${sessionId}`, { method: "DELETE" });
}

/** 孪生复制（2026-10-10）：原会话保留，新会话继承全部条目继续干活。 */
export async function duplicateSession(
  sessionId: string,
): Promise<CreateSessionResponse> {
  return request<CreateSessionResponse>(`/api/sessions/${sessionId}/duplicate`, {
    method: "POST",
  });
}

/** 回退文件三态清单（ADR-0027，GET rewind/preview 的 files 字段）。 */
export interface RewindFilesPlan {
  /** 将被恢复（覆盖现内容）的文件 */
  restored: string[];
  /** 将被删除（回退点时不存在）的文件 */
  deleted: string[];
  /** 无法处置的文件（无备份 / 环形淘汰 / 扫描漏检） */
  skipped: Array<{ path: string; reason: string }>;
  /** 恢复/删除尝试失败的文件（服务端逐文件容错） */
  failed: Array<{ path: string; error: string }>;
}

/** 回退预览（只读）：确认框的文件清单数据源。 */
export async function fetchRewindPreview(
  sessionId: string,
  pointSeq: number,
): Promise<RewindFilesPlan> {
  const body = await request<{ files: RewindFilesPlan }>(
    `/api/sessions/${sessionId}/rewind/preview?point_seq=${pointSeq}`,
    { method: "GET" },
  );
  return body.files;
}

/** 执行回退：文件恢复（可选）→ 落 rewound 边界 → 重算 message_count。 */
export async function rewindSession(
  sessionId: string,
  pointSeq: number,
  restoreFiles: boolean,
): Promise<{ files: RewindFilesPlan; message_count: number }> {
  return request(`/api/sessions/${sessionId}/rewind`, {
    method: "POST",
    json: { point_seq: pointSeq, restore_files: restoreFiles },
  });
}

/** 删除一处对话对（2026-10-29）：该 user 消息起、到下一处 user 消息前的
 *  整轮（含工具轨迹与 AI 回复）。锚点须为本轮 user 消息的 seq。 */
export async function deleteTurn(
  sessionId: string,
  pointSeq: number,
): Promise<{ deleted_items: number; message_count: number }> {
  return request(`/api/sessions/${sessionId}/turns/${pointSeq}`, {
    method: "DELETE",
  });
}

export async function clearSessions(
  type?: "search" | "chat",
  search?: { q: string; scope: SessionSearchScope },
): Promise<{ ok: boolean; deleted_count: number; skipped_starred: number }> {
  const sp = new URLSearchParams();
  if (type) sp.set("type", type);
  // 搜索态清空（ADR-0062）：只删命中的非星标会话
  if (search) {
    sp.set("q", search.q);
    sp.set("scope", search.scope);
  }
  return request(`/api/sessions?${sp}`, { method: "DELETE" });
}

/** 导出会话端点（WebView 内 jsbridge 原生下载直接 GET 它）。
 *  uptoSeq 非空 = 截断导出（只导该 user 消息及之前的内容，2026-10-29）。 */
export function sessionExportUrl(sessionId: string, uptoSeq?: number): string {
  const qs = uptoSeq === undefined ? "" : `?upto_seq=${uptoSeq}`;
  return `/api/sessions/${sessionId}/export${qs}`;
}

/** 导出文件名（与后端 Content-Disposition 同构：标题 slug + UTC 日期）。
 *  WebView 内原生下载无法先读响应头，由 H5 直接给 fileName；截断导出
 *  追加 `-upto` 标记，避免与同标题的全量导出文件同名覆盖。 */
export function sessionExportFileName(title: string, upto = false): string {
  const slug = Array.from(title)
    .map((c) => (/[\p{L}\p{N}-]/u.test(c) ? c : "-"))
    .join("");
  const cleaned = slug.split("-").filter(Boolean).join("-") || "session";
  const date = new Date().toISOString().slice(0, 10).replace(/-/g, "");
  return `${cleaned}-${date}${upto ? "-upto" : ""}.json`;
}

/** 导出会话（ADR-0038）：全保真 JSON，attachment 下载（浏览器存为文件）。
 *  用原生 fetch 拿 blob——request() 只解析 JSON 响应。
 *  uptoSeq 非空 = 截断导出（导出到此为止，2026-10-29）。 */
export async function exportSession(sessionId: string, uptoSeq?: number): Promise<void> {
  const res = await fetch(sessionExportUrl(sessionId, uptoSeq));
  if (!res.ok) {
    let detail = `导出失败（${res.status}）`;
    try {
      const body = await res.json();
      if (body?.detail) detail = body.detail;
    } catch { /* 非 JSON 错误体，用默认文案 */ }
    throw new Error(detail);
  }
  // 从 Content-Disposition 解析文件名（filename*=UTF-8''<percent-encoded>）
  const cd = res.headers.get("Content-Disposition") ?? "";
  const m = cd.match(/filename\*=UTF-8''([^;]+)/i);
  const filename = m ? decodeURIComponent(m[1]) : "session-export.json";
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** 导入会话（ADR-0038）：单文件单会话；同 id 跳过（skipped=1）。
 *
 *  `asCopy`（2026-10-29）：同 id 已存在时不跳过，后端导为新 id 副本
 *  （标题带「（导入副本）」，starred 不继承）。用于「同一份文件再导一份」。
 */
export async function importSession(
  data: unknown,
  opts?: { asCopy?: boolean },
): Promise<{ ok: boolean; imported: number; skipped: number }> {
  const qs = opts?.asCopy ? "?as_copy=true" : "";
  return request(`/api/sessions/import${qs}`, { method: "POST", json: data });
}

/** WebView 内导入的 multipart 直传端点（pickAndUploadFiles 的 uploadUrl）。
 *  原生上传后只透传 path/bytes_written/overwritten（upload_bridge.md §2.2），
 *  服务端借此用 `path` 回报 imported / skipped。
 *  `asCopy` = 重复导入改导副本（原生端重新选文件后走同一端点）。 */
export function sessionImportUploadUrl(asCopy = false): string {
  const qs = asCopy ? "?as_copy=true" : "";
  return `${window.location.origin}/api/sessions/import/upload${qs}`;
}

// ---- 会话库备份/恢复（ADR-0047）----

export interface SessionBackupInfo {
  file: string;
  size_bytes: number;
  created_at: string;
  session_count: number | null;
}

export interface CorruptFileInfo {
  file: string;
  size_bytes: number;
  created_at: string;
}

export interface SessionBackupsResponse {
  ok: boolean;
  backups: SessionBackupInfo[];
  corrupt_files: CorruptFileInfo[];
  current_session_count: number | null;
}

/** 备份清单 + 损坏库残留（控制面板「会话备份」对话框数据源）。 */
export async function listSessionBackups(): Promise<SessionBackupsResponse> {
  return request("/api/sessions/backups", { method: "GET" });
}

/** 人工恢复：用指定备份整体替换 sessions.db；生成中 409。 */
export async function restoreSessionBackup(
  file: string,
): Promise<{ ok: boolean; restored_from: string; corrupt_renamed: string | null; backup_created_at: string }> {
  return request(`/api/sessions/backups/${encodeURIComponent(file)}/restore`, { method: "POST" });
}
