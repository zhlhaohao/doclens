/** 对话流式事件与 usage/compaction 聚合纯 reducer（自 chat-view.ts 外迁，AP-1）。
 *
 * 全部为纯函数：不改入参，返回新 messages 或新聚合状态；SSE 实时流与
 * chat-send-controller 共用。chat-view.ts re-export 以保持原导入路径。
 */
import type { ChatMessage, ToolStep } from "../state/types";
import type { ChatStreamEvent } from "../api/chat";
import { presetNameOf } from "../components/chat-tool-trace";

/** 流事件归属判定（导出供单测）：本次流只许写回发起它的会话。 */
export function streamOwnedBy(
  chat: { state: string; currentSession: { id: string } | null },
  sessionId: string,
): boolean {
  return chat.state === "focus" && chat.currentSession?.id === sessionId;
}

/** 将一个流式事件不可变地应用到 messages，返回新数组；非 assistant 末条则原样返回。 */
export function applyStreamEvent(messages: ChatMessage[], ev: ChatStreamEvent): ChatMessage[] {
  if (messages.length === 0) return messages;
  const last = messages[messages.length - 1];
  if (last.role !== "assistant") return messages;
  const head = messages.slice(0, -1);

  if (ev.type === "token") {
    return [...head, { ...last, content: last.content + ev.text }];
  }
  if (ev.type === "thinking") {
    return [...head, { ...last, thinking: (last.thinking ?? "") + ev.delta }];
  }
  if (ev.type === "progress") {
    if (last.content !== "") return messages;
    return [...head, { ...last, progress: {
      tokens: ev.tokens, elapsed_sec: ev.elapsed_sec, phase: ev.phase,
      round_tokens: ev.round_tokens, round_elapsed_sec: ev.round_elapsed_sec,
      model: ev.model, model_label: ev.model_label, thinking_depth: ev.thinking_depth,
    } }];
  }
  if (ev.type === "tool_call") {
    const step: ToolStep = { tool_use_id: ev.tool_use_id, name: ev.name, input: ev.input, status: "running" };
    return [...head, { ...last, tool_steps: [...(last.tool_steps ?? []), step] }];
  }
  if (ev.type === "tool_result") {
    const tool_steps = (last.tool_steps ?? []).map((s) =>
      s.tool_use_id === ev.tool_use_id
        ? { ...s, output: ev.output, is_error: ev.is_error, duration_ms: ev.duration_ms,
            status: (ev.is_error ? "error" : "done") as ToolStep["status"] }
        : s
    );
    return [...head, { ...last, tool_steps }];
  }
  if (ev.type === "references") {
    return [...head, { ...last, references: ev.items }];
  }
  return messages;
}

/** 流式中断（连接断开 / 异常）时调用：把残留 running 步骤标记为 error。 */
export function finalizeInterruptedMessages(messages: ChatMessage[]): ChatMessage[] {
  const hasRunning = messages.some(
    (m) => m.role === "assistant" && (m.tool_steps ?? []).some((s) => s.status === "running"),
  );
  if (!hasRunning) return messages;
  return messages.map((m) => {
    if (m.role !== "assistant" || !m.tool_steps) return m;
    return {
      ...m,
      tool_steps: m.tool_steps.map((s) =>
        s.status === "running"
          ? { ...s, status: "error" as const, is_error: true, output: s.output ?? "（已中断）" }
          : s,
      ),
    };
  });
}

/** 插话事件（ADR-0048）：ack 追加 running 插话卡；report 回填 output。返回 messages 与是否 ack。 */
export function applyInterjectEvent(
  messages: ChatMessage[],
  ev: Extract<ChatStreamEvent, { type: "interject_ack" | "interject_report" }>,
): { messages: ChatMessage[]; ack: boolean } {
  const last = messages[messages.length - 1];
  if (last?.role !== "assistant") return { messages, ack: ev.type === "interject_ack" };
  if (ev.type === "interject_ack") {
    const step: ToolStep = {
      tool_use_id: ev.tool_use_id, name: "user_interject",
      input: { question: ev.question }, status: "running",
    };
    return {
      messages: [...messages.slice(0, -1), { ...last, tool_steps: [...(last.tool_steps ?? []), step] }],
      ack: true,
    };
  }
  const tool_steps = (last.tool_steps ?? []).map((s) =>
    s.tool_use_id === ev.tool_use_id ? { ...s, output: ev.text, status: "done" as const } : s,
  );
  return { messages: [...messages.slice(0, -1), { ...last, tool_steps }], ack: false };
}

/** 兜底模型切换卡（ADR-0061）：返回新 messages、是否 switched、切换记录 lastSwitch。 */
export function applyFallbackEvent(
  messages: ChatMessage[],
  ev: Extract<ChatStreamEvent, { type: "fallback" }>,
): {
  messages: ChatMessage[];
  switched: boolean;
  lastSwitch: { base: string; fallback: string } | null;
} {
  const last = messages[messages.length - 1];
  const SW = "model_switch";
  if (ev.phase === "searching") {
    if (last?.role !== "assistant") return { messages, switched: false, lastSwitch: null };
    const step: ToolStep = {
      tool_use_id: `model_switch_live_${Date.now()}`, name: SW,
      input: { from: ev.from_model, to: null, reason: ev.reason },
      status: "running",
    };
    return {
      messages: [...messages.slice(0, -1), { ...last, tool_steps: [...(last.tool_steps ?? []), step] }],
      switched: false, lastSwitch: null,
    };
  }
  if (last?.role !== "assistant") {
    return {
      messages, switched: ev.phase === "switched",
      lastSwitch: ev.phase === "switched"
        ? { base: presetNameOf(ev.from_model), fallback: presetNameOf(ev.to_model) }
        : { base: presetNameOf(ev.from_model), fallback: "" },
    };
  }
  const steps = last.tool_steps ?? [];
  let idx = -1;
  for (let i = steps.length - 1; i >= 0; i--) {
    if (steps[i].name === SW && steps[i].status === "running") { idx = i; break; }
  }
  const filled: ToolStep = {
    tool_use_id: idx >= 0 ? steps[idx].tool_use_id : `model_switch_${Date.now()}`,
    name: SW,
    input: { from: ev.from_model, to: ev.to_model, reason: ev.reason, report: ev.report },
    output: ev.detail,
    status: ev.phase === "failed" ? "error" : "done",
  };
  const tool_steps = idx >= 0 ? steps.map((s, i) => (i === idx ? filled : s)) : [...steps, filled];
  const lastSwitch = ev.phase === "switched"
    ? { base: presetNameOf(ev.from_model), fallback: presetNameOf(ev.to_model) }
    : { base: presetNameOf(ev.from_model), fallback: "" };
  return {
    messages: [...messages.slice(0, -1), { ...last, tool_steps }],
    switched: ev.phase === "switched",
    lastSwitch,
  };
}

/** 回退锚点即时绑定（ADR-0027）：把 seq 写到从末尾数第一条无 seq 的 user 消息。 */
export function applyUserSeqEvent(messages: ChatMessage[], seq: number): ChatMessage[] {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role === "user" && m.seq === undefined) {
      return [...messages.slice(0, i), { ...m, seq }, ...messages.slice(i + 1)];
    }
  }
  return messages;
}

/** 前缀缓存失效标记（仅当轮 SSE）：挂到本轮 AI 气泡上。 */
export function applyCacheMissEvent(
  messages: ChatMessage[],
  ev: Extract<ChatStreamEvent, { type: "cache_miss" }>,
): ChatMessage[] {
  const last = messages[messages.length - 1];
  if (last?.role !== "assistant") return messages;
  return [...messages.slice(0, -1), { ...last, cacheMiss: {
    hit_ratio: ev.hit_ratio,
    cache_read: ev.cache_read,
    total_input: ev.total_input,
    baseline_input: ev.baseline_input,
    reason: ev.reason,
  } }];
}

/** 会话 usage 状态：占用口径（最近一次调用）+ 命中率口径（全会话累计）。 */
export interface SessionUsageState {
  /** 最近一次调用的总输入 = input + cache_read + cache_creation（上下文峰值占用） */
  used: number;
  contextWindow: number;
  /** 全会话累计 cache_read tokens（命中率分子） */
  cacheReadTotal: number;
  /** 全会话累计总输入 tokens（命中率分母） */
  inputTotal: number;
  /** 最近一次调用的总输入（input + cache_read + cache_creation） */
  lastUsed: number;
  /** 最近一次调用的 cache_read tokens（单次命中率分子） */
  lastRead: number;
  /** 全会话 LLM 调用次数 */
  calls: number;
  /** 最后一条 usage 条目的 seq（压缩晚于此值 → 占用显示压缩后估算） */
  lastSeq: number;
}

interface UsageSample {
  input: number;
  read: number;
  creation: number;
  contextWindow: number;
  seq: number;
}

export function applyUsageEvent(
  prev: SessionUsageState | null,
  sample: UsageSample,
): SessionUsageState {
  const used = sample.input + sample.read + sample.creation;
  return prev === null
    ? {
        used,
        contextWindow: sample.contextWindow,
        cacheReadTotal: sample.read,
        inputTotal: used,
        lastUsed: used,
        lastRead: sample.read,
        calls: 1,
        lastSeq: sample.seq,
      }
    : {
        ...prev,
        used,
        cacheReadTotal: prev.cacheReadTotal + sample.read,
        inputTotal: prev.inputTotal + used,
        lastUsed: used,
        lastRead: sample.read,
        calls: prev.calls + 1,
        lastSeq: Math.max(prev.lastSeq, sample.seq),
      };
}

export function aggregateUsage(
  items: Array<{ kind: string; payload: string; seq?: number }>,
): SessionUsageState | null {
  let state: SessionUsageState | null = null;
  for (const item of items) {
    if (item.kind !== "usage") continue;
    let p: Record<string, unknown>;
    try {
      p = JSON.parse(item.payload) as Record<string, unknown>;
    } catch {
      continue;
    }
    state = applyUsageEvent(state, {
      input: Number(p.input_tokens ?? 0),
      read: Number(p.cache_read_input_tokens ?? 0),
      creation: Number(p.cache_creation_input_tokens ?? 0),
      contextWindow: Number(p.context_window ?? 0),
      seq: Number(item.seq ?? -1),
    });
  }
  return state;
}

export function applyLiveWindow(
  usage: SessionUsageState | null,
  liveWindow: number,
): SessionUsageState | null {
  if (usage === null || !(liveWindow > 0)) return usage;
  return { ...usage, contextWindow: liveWindow };
}

export interface SessionCompactionState {
  count: number;
  lastAt: string | null;
  lastPreTokens: number;
  lastPostTokens: number;
  lastSeq: number;
}

export function aggregateCompaction(
  items: Array<{ kind: string; payload: string; created_at?: string | null; seq?: number }>,
): SessionCompactionState | null {
  let count = 0;
  let lastAt: string | null = null;
  let lastPreTokens = 0;
  let lastPostTokens = 0;
  let lastSeq = -1;
  for (const item of items) {
    if (item.kind !== "compacted") continue;
    count += 1;
    try {
      const p = JSON.parse(item.payload) as Record<string, unknown>;
      lastPreTokens = Number(p.pre_tokens ?? 0);
      lastPostTokens = Number(p.post_tokens ?? 0);
    } catch {
      // 坏 JSON 仍计数，元数据沿用上一条
    }
    lastAt = item.created_at ?? lastAt;
    lastSeq = Math.max(lastSeq, Number(item.seq ?? -1));
  }
  if (count === 0) return null;
  return { count, lastAt, lastPreTokens, lastPostTokens, lastSeq };
}
