/** 升级中的跨重启标记（localStorage）——ADR-0139。
 *
 * 点击「升级」后**本页面自己也会被更新器杀掉**，所以进度不能靠本进程 API
 * 推；唯一能跨过重启的是浏览器 localStorage + 后端状态文件：
 * - 发起前写 pending_update{target, startedAt}（必须在页面被杀前落盘）
 * - 新实例起来后页面重载 → app.ts 读标记 → 对账 /api/update/result
 *   → 提示结果 → 清标记。
 *
 * 纯存储层（零依赖，不 import store），与 session-memory 同模式。 */

const KEY = "cortex.update.pending";

export interface PendingUpdate {
  target: string;
  startedAt: number;
}

/** 15 分钟内没等到终态视为 agent 失踪（与后端 update/result 的 stale 阈值一致） */
export const PENDING_UPDATE_MAX_AGE_MS = 15 * 60 * 1000;

export function loadPendingUpdate(): PendingUpdate | null {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? "null") as unknown;
    if (
      typeof raw === "object" &&
      raw !== null &&
      typeof (raw as PendingUpdate).target === "string" &&
      typeof (raw as PendingUpdate).startedAt === "number"
    ) {
      return raw as PendingUpdate;
    }
  } catch {
    /* 损坏即无 */
  }
  return null;
}

export function savePendingUpdate(target: string): void {
  try {
    localStorage.setItem(KEY, JSON.stringify({ target, startedAt: Date.now() }));
  } catch {
    /* 隐私模式/配额：拿不到存储也只能继续，重启后靠后端状态文件兜底 */
  }
}

export function clearPendingUpdate(): void {
  try {
    localStorage.removeItem(KEY);
  } catch {
    /* ignore */
  }
}
