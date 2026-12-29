/** 会话 items → 渲染时间线的纯函数集（ADR-0027：回退即事实）。

 * mapSessionItemsToMessages：items → 活消息（store.messages 口径）；
 * buildChatTimeline：items → 活消息 + 回退折叠条（dividers）+ 评审卡（reviews）；
 * mergeTimeline：折叠条与（流式中的）消息数组合成渲染节点序列。
 *
 * 死段语义与后端 project_live_items 一一对应：每条 rewound 边界的死段 =
 * 闭区间 [point_seq, boundary_seq]，多条边界取并集；锚点消息本身也在死段
 * （内容已回填输入框，折叠条展开时仍可查看）。
 */
import type { ChatMessage } from "../state/types";
import type { ToolStep, Reference } from "../state/types";
import type { ReviewEvent } from "../api/employees";
import type { AssignmentResultData } from "../components/assignment-result";

/** 单条回退折叠条（展示层消费；纯查看，无恢复入口）。 */
export interface RewindDivider {
  /** 锚点 message_user 的 seq（回填输入框的那条） */
  pointSeq: number;
  /** rewound 边界条目自身的 seq（时间线插入位置） */
  boundarySeq: number;
  /** 该边界折叠的消息（映射后的 ChatMessage，含锚点） */
  dead: ChatMessage[];
}

/** chat-stream 的渲染节点：活消息 / 折叠条 / 评审卡 / 结局卡。 */
export type TimelineNode =
  | { type: "message"; message: ChatMessage }
  | ({ type: "rewind-divider" } & RewindDivider)
  | ({ type: "review" } & ReviewNode)
  | ({ type: "assignment-result" } & AssignmentResultNode);

/** 派活结局卡（数字员工）：assignment_end 条目 → 会话末尾的「结束了 / 产物在哪」。
 *  合并 assignment_start（员工名、产物目录，取首条——prepare_dispatch 与 _loop 各落一条）
 *  与 delivery（最后一次申报）。进行中（无 end）不产生节点。 */
export interface AssignmentResultNode {
  seq: number;
  data: AssignmentResultData;
}

/** 评审卡（数字员工，ADR-0070）：一次评审的人读呈现。
 *  review = 后端 ``review`` 条目 payload；rework = 其后的返工指令原文
 *  （``<rework-order>`` 用户消息，折叠在卡内，不单独渲染为气泡）。
 *  评审指令（``<review-order>``）不摘出：它是工作回合与评审回合之间的
 *  user 消息，按原位渲染，两条 AI 消息之间才看得出「是谁发起了评审」。 */
export interface ReviewNode {
  seq: number;
  review: ReviewEvent;
  rework: ChatMessage | null;
  /** 预检指令原文（先评后做，折叠进预检卡） */
  preOrder?: ChatMessage | null;
  /** 修复指令原文（先评后做，折叠进预检卡） */
  fixOrder?: ChatMessage | null;
}

export const REWORK_ORDER_TAG = "rework-order";
export const REVIEW_ORDER_TAG = "review-order";
export const PRE_REVIEW_ORDER_TAG = "pre-review-order";
export const FIX_ORDER_TAG = "fix-order";
export const ASSIGNMENT_TAG = "assignment";

interface RawItem {
  kind: string;
  payload: string;
  seq?: number;
  created_at?: string | null;
}

/** 用户消息是否为返工指令（评审意见代发，形态是 user 消息但不是真人说的）。 */
export function isReworkOrder(content: string): boolean {
  return content.startsWith(`<${REWORK_ORDER_TAG}`);
}
/** 用户消息是否为评审指令（宿主代发，驱动评审回合；按原位渲染为气泡）。 */
export function isReviewOrder(content: string): boolean {
  return content.startsWith(`<${REVIEW_ORDER_TAG}`);
}
/** 用户消息是否为预检指令（先评后做，ADR-0071；折叠进预检卡，不渲染气泡）。 */
export function isPreReviewOrder(content: string): boolean {
  return content.startsWith(`<${PRE_REVIEW_ORDER_TAG}`);
}
/** 用户消息是否为修复指令（先评后做；折叠进预检卡，不渲染气泡）。 */
export function isFixOrder(content: string): boolean {
  return content.startsWith(`<${FIX_ORDER_TAG}`);
}
/** 用户消息是否为派活说明（首条：系统段 + 一句话任务）。 */
export function isAssignmentBrief(content: string): boolean {
  return content.startsWith(`<${ASSIGNMENT_TAG}`);
}

/** 单条 item → ChatMessage（message_user 带锚点 seq）；非消息条目返回 null。 */
function mapItem(it: RawItem): ChatMessage | null {
  // kind 前置过滤：raw_messages/compacted/usage/rewound 等（payload 可达
  // 整轮消息序列或压缩摘要）解析后即弃——不为其付 JSON.parse 成本
  if (it.kind !== "message_user" && it.kind !== "message_ai") return null;
  let payload: any;
  try {
    payload = JSON.parse(it.payload);
  } catch {
    return null;
  }
  if (it.kind === "message_user") {
    const msg: ChatMessage = { role: "user", content: payload.content ?? "" };
    // 对话图片（ADR-0034）：payload 平级 images 数组原样透传（无图消息无字段）
    if (Array.isArray(payload.images) && payload.images.length > 0) {
      msg.images = payload.images;
    }
    if (typeof it.seq === "number") msg.seq = it.seq;
    // 条目时刻透传（后端权威）：hover 操作行显示消息时间；缺失（理论不存在）静默不渲染
    if (typeof it.created_at === "string" && it.created_at) msg.created_at = it.created_at;
    return msg;
  }
  if (it.kind === "message_ai") {
    const tool_steps: ToolStep[] = (payload.tool_calls ?? []).map((tc: any) => ({
      tool_use_id: tc.tool_use_id ?? "",
      name: tc.name ?? "",
      input: tc.input ?? {},
      output: tc.output,
      is_error: tc.is_error,
      duration_ms: tc.duration_ms,
      status: tc.is_error ? ("error" as const) : ("done" as const),
    }));
    const references: Reference[] = (payload.references ?? [])
      .map((r: any) => ({ path: String(r?.path ?? "") }))
      .filter((r: Reference) => r.path.length > 0);
    const msg: ChatMessage = { role: "assistant", content: payload.content ?? "" };
    if (typeof payload.thinking === "string" && payload.thinking.trim()) {
      msg.thinking = payload.thinking;
    }
    if (tool_steps.length) msg.tool_steps = tool_steps;
    if (references.length) msg.references = references;
    // assistant 也带 seq：折叠数统计（含 AI 回答）与 mergeTimeline 插入定位都依赖
    if (typeof it.seq === "number") msg.seq = it.seq;
    if (typeof it.created_at === "string" && it.created_at) msg.created_at = it.created_at;
    return msg;
  }
  return null;
}

/** 把后端 session_items 映射为 ChatMessage[]（活消息）；tool_calls →
 *  tool_steps，老数据向后兼容。user 消息携带 seq（回退锚点定位）。 */
export function mapSessionItemsToMessages(items: RawItem[]): ChatMessage[] {
  return buildChatTimeline(items).messages;
}

/** items → { messages: 活消息, dividers: 回退折叠条 }。

 * 死段内条目全部折叠（含 compacted/usage 等非消息条目——它们本就不渲染，
 * 自然消失）；每条边界的折叠桶 = 其区间内消息中**未被更早边界认领**的部分
 * （区间可重叠，归属最早边界，避免同一条消息出现在两个折叠条里）。
 */
export function buildChatTimeline(items: RawItem[]): {
  messages: ChatMessage[];
  dividers: RewindDivider[];
  reviews: ReviewNode[];
  result: AssignmentResultNode | null;
} {
  // 边界区间（按 boundary seq 升序，与 items 顺序一致）
  const intervals: Array<{ point: number; boundary: number }> = [];
  for (const it of items) {
    if (it.kind !== "rewound" || typeof it.seq !== "number") continue;
    try {
      const p = JSON.parse(it.payload);
      if (typeof p?.point_seq === "number") {
        intervals.push({ point: p.point_seq, boundary: it.seq });
      }
    } catch {
      // 坏 payload 边界忽略（与后端容错一致）
    }
  }
  const dead = (seq: number): number => {
    for (let i = 0; i < intervals.length; i++) {
      if (intervals[i].point <= seq && seq <= intervals[i].boundary) return i;
    }
    return -1;
  };

  const buckets: ChatMessage[][] = intervals.map(() => []);
  const messages: ChatMessage[] = [];
  // 评审卡（数字员工）：review 条目 → ReviewNode；其后首条返工指令
  // （<rework-order> user 消息）并入该卡的 rework 字段，不再作为独立气泡
  const reviews: ReviewNode[] = [];
  // 派活结局卡（ADR-0070）：start（员工名/产物目录，取首条）+ delivery（末次申报）
  // + end（结局/分数/token）三条事件合成一个节点；无 end → 进行中，不产生。
  let start: any = null;
  let delivery: AssignmentResultData["delivery"] = null;
  let end: AssignmentResultNode | null = null;
  // 先评后做（ADR-0071）：预检指令在预检卡之前落库（brief → 预检指令 → 预检回合
  // → 预检 review 事件），故先暂存，等预检卡出现时挂上；修复指令在预检卡之后，直接挂。
  let pendingPreOrder: ChatMessage | null = null;
  for (const it of items) {
    if (it.kind === "assignment_start" && !start) {
      start = parsePayload(it);
      continue;
    }
    if (it.kind === "delivery") {
      const p = parsePayload(it);
      if (p && typeof p === "object") delivery = p as AssignmentResultData["delivery"];
      continue;
    }
    if (it.kind === "assignment_end") {
      const p = parsePayload(it);
      if (p && typeof p === "object" && typeof it.seq === "number") {
        end = {
          seq: it.seq,
          data: {
            end: p as AssignmentResultData["end"],
            employeeName: String(start?.employee_name ?? ""),
            artifactDir: String(start?.artifact_dir ?? ""),
            delivery,
          },
        };
      }
      continue;
    }
    if (it.kind === "review" && typeof it.seq === "number") {
      try {
        const p = JSON.parse(it.payload);
        if (p && typeof p === "object" && "kind" in p) {
          const node: ReviewNode = { seq: it.seq, review: p as ReviewEvent, rework: null };
          if (node.review.phase === "pre_review" && pendingPreOrder) {
            node.preOrder = pendingPreOrder;
            pendingPreOrder = null;
          }
          reviews.push(node);
        }
      } catch {
        /* 坏 payload 忽略 */
      }
      continue;
    }
    const msg = mapItem(it);
    if (msg === null) continue;
    const owner = typeof it.seq === "number" ? dead(it.seq) : -1;
    if (owner >= 0) {
      buckets[owner].push(msg);
      continue;
    }
    // 预检指令：暂存（不渲染气泡），等预检卡挂上
    if (msg.role === "user" && isPreReviewOrder(msg.content)) {
      pendingPreOrder = msg;
      continue;
    }
    // 修复指令：挂最近的预检卡（不渲染气泡）
    if (msg.role === "user" && isFixOrder(msg.content)) {
      for (let i = reviews.length - 1; i >= 0; i--) {
        if (reviews[i].review.phase === "pre_review" && !reviews[i].fixOrder) {
          reviews[i].fixOrder = msg;
          break;
        }
      }
      continue;
    }
    const lastReview = reviews.length ? reviews[reviews.length - 1] : null;
    if (
      lastReview && lastReview.rework === null && msg.role === "user" &&
      isReworkOrder(msg.content)
    ) {
      lastReview.rework = msg;
      continue;
    }
    messages.push(msg);
  }
  const dividers: RewindDivider[] = intervals.map((iv, i) => ({
    pointSeq: iv.point,
    boundarySeq: iv.boundary,
    dead: buckets[i],
  }));
  return { messages, dividers, reviews, result: end };
}

function parsePayload(it: RawItem): any {
  try {
    return JSON.parse(it.payload);
  } catch {
    return null;
  }
}

/** 折叠条 × 评审卡 × 消息数组 → 渲染节点序列：折叠条/评审卡插在首条
 *  seq 更大的消息之前；无 seq 的消息（流式中的新消息）排在所有节点之后。
 *  同 seq 时折叠条先于评审卡（回退边界优先）。 */
export function mergeTimeline(
  dividers: RewindDivider[],
  messages: ChatMessage[],
  reviews: ReviewNode[] = [],
  result: AssignmentResultNode | null = null,
): TimelineNode[] {
  if (dividers.length === 0 && reviews.length === 0 && !result) {
    return messages.map((message) => ({ type: "message", message }));
  }
  const nodes: TimelineNode[] = [];
  const markers: Array<{ seq: number; node: TimelineNode }> = [
    ...dividers.map((d) => ({ seq: d.boundarySeq, node: { type: "rewind-divider", ...d } as TimelineNode })),
    ...reviews.map((r) => ({ seq: r.seq, node: { type: "review", ...r } as TimelineNode })),
    ...(result ? [{ seq: result.seq, node: { type: "assignment-result", ...result } as TimelineNode }] : []),
  ].sort((a, b) => a.seq - b.seq || (a.node.type === "rewind-divider" ? -1 : 1));
  let di = 0;
  for (const message of messages) {
    // 先吐出所有位于本消息之前的节点（marker.seq < 消息 seq）
    while (
      di < markers.length &&
      (message.seq === undefined || markers[di].seq < message.seq)
    ) {
      nodes.push(markers[di].node);
      di++;
    }
    nodes.push({ type: "message", message });
  }
  while (di < markers.length) {
    nodes.push(markers[di].node);
    di++;
  }
  return nodes;
}
