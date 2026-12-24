/** 后台静默检查新版本（ADR-0139 自更新的「提醒」侧）。
 *
 * 用户不点「检查更新」也该知道有新版本——但不能骚扰：
 * - 每 24h 最多查一次（localStorage 记上次检查时间，跨重启生效）
 * - 启动后延迟 60s 再查（不与首屏索引抢带宽）
 * - 同一目标版本只「亮」一次：用户打开过关于弹窗即视为已知，不再亮
 * - 任何失败静默（网络不通 / 开发态 404 / 升级中）——下次到期再查
 * - 提示形态：头像角标小圆点 + 用户菜单「关于」项文案（不弹 toast、不出模态）
 *
 * 纯逻辑与存储集中在此（零 DOM），app-bar 只消费 startUpdateNotifier() 的回调。 */

import { checkUpdate, UpdateApiError } from "../api/update";
import { loadPendingUpdate } from "./update-pending";

const KEY_LAST = "cortex.update.lastCheck";
const KEY_SEEN = "cortex.update.seenVersion";

/** 24h 查一次；测试可改 */
export let CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000;
/** 启动后延迟查 */
export const CHECK_DELAY_MS = 60 * 1000;

export interface UpdateNotifierState {
  latest: string;
  channel: "dev" | "stable";
  current: string;
}

export type OnUpdate = (info: UpdateNotifierState) => void;

function readLastCheck(): number {
  try {
    const v = Number(localStorage.getItem(KEY_LAST));
    return Number.isFinite(v) ? v : 0;
  } catch {
    return 0;
  }
}

export function dueForCheck(now = Date.now()): boolean {
  const last = readLastCheck();
  return last <= 0 || now - last >= CHECK_INTERVAL_MS;   // 从未查过（0）= 到期
}

function markChecked(now = Date.now()): void {
  try {
    localStorage.setItem(KEY_LAST, String(now));
  } catch {
    /* ignore */
  }
}

export function seenVersion(): string {
  try {
    return localStorage.getItem(KEY_SEEN) ?? "";
  } catch {
    return "";
  }
}

/** 用户打开关于弹窗看到目标版本 → 调用：该版本不再亮角标 */
export function markSeen(version: string): void {
  try {
    localStorage.setItem(KEY_SEEN, version);
  } catch {
    /* ignore */
  }
}

/** 测试用：重置存储与间隔 */
export function _resetUpdateNotifierForTest(intervalMs?: number): void {
  if (intervalMs !== undefined) CHECK_INTERVAL_MS = intervalMs;
  try {
    localStorage.removeItem(KEY_LAST);
    localStorage.removeItem(KEY_SEEN);
  } catch {
    /* ignore */
  }
}

/** 静默检查一次：有新版本且未看过 → 回调。任何失败/不满足条件 → 不回调、不抛。 */
export async function checkQuietly(
  dev: boolean,
  onUpdate: OnUpdate,
  now = Date.now(),
): Promise<boolean> {
  if (dev) return false;
  if (loadPendingUpdate()) return false; // 升级中不打扰
  if (!dueForCheck(now)) return false;
  markChecked(now);
  let info;
  try {
    info = await checkUpdate();
  } catch (e) {
    // 404（开发态/容器）或网络失败：静默
    if (e instanceof UpdateApiError && e.status === 404) return false;
    return false;
  }
  if (!info.has_update || !info.latest) return false;
  if (seenVersion() === info.latest) return false;
  onUpdate({ latest: info.latest, channel: info.channel, current: info.current });
  return true;
}

/** 接线：延迟 CHECK_DELAY_MS 后静默检查；返回取消函数（组件卸载用）。 */
export function startUpdateNotifier(
  dev: boolean,
  onUpdate: OnUpdate,
  delayMs = CHECK_DELAY_MS,
): () => void {
  const t = window.setTimeout(() => void checkQuietly(dev, onUpdate), delayMs);
  return () => window.clearTimeout(t);
}
