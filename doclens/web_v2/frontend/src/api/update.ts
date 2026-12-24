// Update API client（ADR-0139 应用自更新）——/api/update/{check,apply,prepare,result}
// 一个路由域一个客户端（ADR-0122）。check 的「查不到 PyPI」不是 HTTP 错误
// （后端落 error 字段 200 返回），apply 的 409/503 是业务错误需前端呈现。

export interface UpdateCheck {
  current: string;
  latest: string | null;
  /** dev = 已装版本是预发布；stable = 正式版。由后端按已装版本判定，前端不猜 */
  channel: "dev" | "stable";
  has_update: boolean;
  /** PyPI 不可达 / 解析失败时的错误摘要（has_update=false 且 error 非空 ≠ 已是最新） */
  error?: string | null;
}

export interface UpdateApplyAccepted {
  ok: true;
  accepted: true;
  agent_pid: number;
  target: string;
  log_path: string;
  hint?: string;
}

export type UpdateResultStatus = "none" | "pending" | "ok" | "failed" | "stale";

export interface UpdateResult {
  status: UpdateResultStatus;
  target?: string;
  from_version?: string;
  channel?: string;
  started_at?: number;
  finished_at?: number;
  /** ok: 实际装上的版本（supervisor/容器场景追加「未自动拉起」提示）；failed: pip 输出尾部 */
  message?: string;
  log_path?: string;
  instances?: { pid: number; port: number; workdir: string }[];
  /** self = 已自动拉起 | supervisor = systemd 接管 | container = 不拉起 */
  relaunch?: "self" | "supervisor" | "container" | "";
}

export class UpdateApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    msg: string,
  ) {
    super(msg);
  }
}

async function _json<T>(resp: Response): Promise<T> {
  const body = (await resp.json().catch(() => null)) as
    | (T & { error?: { code?: string; message?: string }; detail?: string })
    | null;
  if (!resp.ok) {
    const code = body?.error?.code ?? `HTTP_${resp.status}`;
    const msg = body?.error?.message ?? body?.detail ?? `update HTTP ${resp.status}`;
    throw new UpdateApiError(resp.status, code, msg);
  }
  return body as T;
}

export async function checkUpdate(): Promise<UpdateCheck> {
  const resp = await fetch("/api/update/check", {
    method: "GET",
    cache: "no-store",
    // PyPI 慢响应时后端 6s 超时后才回；前端多留余量
    signal: AbortSignal.timeout(15_000),
  });
  return _json<UpdateCheck>(resp);
}

export async function applyUpdate(target: string): Promise<UpdateApplyAccepted> {
  const resp = await fetch("/api/update/apply", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target }),
  });
  return _json<UpdateApplyAccepted>(resp);
}

export async function getUpdateResult(): Promise<UpdateResult> {
  const resp = await fetch("/api/update/result", { method: "GET", cache: "no-store" });
  return _json<UpdateResult>(resp);
}
