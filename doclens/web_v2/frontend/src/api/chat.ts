import { request, streamSSE } from "./client";
import type { AskQuestionPayload } from "./ask";

/** 服务端 ping 间隔为 15s；三个心跳周期仍无任何字节即按半开连接恢复。 */
export const CHAT_STREAM_IDLE_TIMEOUT_MS = 45_000;

/** token 用量（2026-09-17）：每次 LLM 调用后发，最后一条即该轮上下文峰值占用。 */
export interface UsagePayload {
  input_tokens: number;
  output_tokens: number;
  cache_creation_input_tokens: number;
  cache_read_input_tokens: number;
  context_window: number;
}

/** 生成进度心跳（2026-12-07）；round_*（2026-12-08）为整回合累计口径，
 *  旧 runner 不携带时缺省。model / model_label（2026-12-23）= 本次调用实际
 *  model id 及其可见名（预设名）。 */
export type ProgressEvent = {
  type: "progress"; tokens: number; elapsed_sec: number; phase: "generating" | "thinking";
  round_tokens?: number; round_elapsed_sec?: number; model?: string; model_label?: string;
  thinking_depth?: string;
};

export type ChatStreamEvent =
  | { type: "token"; text: string }
  | { type: "thinking"; delta: string }
  | { type: "tool_call"; tool_use_id: string; name: string; input: Record<string, unknown> }
  | { type: "tool_result"; tool_use_id: string; name: string; output: string; is_error: boolean; duration_ms?: number }
  | { type: "ask"; request_id: string; questions: AskQuestionPayload[] }
  | { type: "references"; items: { path: string }[] }
  | { type: "toast"; level: "error" | "info" | "success"; detail: string }
  | { type: "compact"; phase: "start" | "done"; detail: string; pre_tokens?: number; post_tokens?: number }
  | { type: "usage" } & UsagePayload
  | { type: "interject_ack"; question: string; tool_use_id: string }
  | { type: "interject_report"; tool_use_id: string; text: string }
  | {
      type: "fallback"; phase: "searching" | "switched" | "failed"; detail: string;
      from_model?: string | null; to_model?: string | null; reason?: string | null;
      report: { label: string; reason: string }[];
    }
  | { type: "user_seq"; seq: number }
  | { type: "cache_miss"; hit_ratio: number; cache_read: number; total_input: number; baseline_input: number; reason: "expired" | "no_cache_field" }
  | ProgressEvent
  | { type: "done"; reason?: string }
  | { type: "error"; detail: string };

/** 解析失败不中断流，但至少留 warning——契约错误不应双向隐形 */
function parseData(eventName: string, raw: string): Record<string, unknown> | null {
  try {
    return JSON.parse(raw) as Record<string, unknown>;
  } catch (e) {
    console.warn(`[chat] SSE ${eventName} 事件 data 解析失败，跳过:`, e);
    return null;
  }
}

/** 单张对话图片（ADR-0034）：前端压缩后的 base64（不含 data: 前缀）。 */
export interface ChatImage {
  data: string;
  media_type: string;
}

export async function* chatStream(
  req: { message: string; session_id?: string; images?: ChatImage[] },
  signal?: AbortSignal,
): AsyncGenerator<ChatStreamEvent> {
  for await (const ev of streamSSE("/api/chat", req, signal, CHAT_STREAM_IDLE_TIMEOUT_MS)) {
    if (ev.event === "token") {
      const d = parseData("token", ev.data);
      if (d) yield { type: "token", text: String(d.text ?? "") };
    } else if (ev.event === "thinking") {
      // 思考流增量（2026-10-05）：被动接收的模型推理文字，ephemeral 不落库
      const d = parseData("thinking", ev.data);
      if (d) yield { type: "thinking", delta: String(d.delta ?? "") };
    } else if (ev.event === "tool_call") {
      const d = parseData("tool_call", ev.data);
      if (d) {
        yield {
          type: "tool_call",
          tool_use_id: String(d.tool_use_id ?? ""),
          name: String(d.name ?? ""),
          input: (d.input ?? {}) as Record<string, unknown>,
        };
      }
    } else if (ev.event === "tool_result") {
      const d = parseData("tool_result", ev.data);
      if (d) {
        yield {
          type: "tool_result",
          tool_use_id: String(d.tool_use_id ?? ""),
          name: String(d.name ?? ""),
          output: String(d.output ?? ""),
          is_error: !!d.is_error,
          duration_ms: d.duration_ms as number | undefined,
        };
      }
    } else if (ev.event === "ask") {
      const d = parseData("ask", ev.data);
      if (d) {
        // questions 为结构化数组直传（后端已校验），免二次 JSON.parse
        yield {
          type: "ask",
          request_id: String(d.request_id ?? ""),
          questions: (d.questions ?? []) as AskQuestionPayload[],
        };
      }
    } else if (ev.event === "references") {
      const d = parseData("references", ev.data);
      if (d) yield { type: "references", items: (d.items ?? []) as { path: string }[] };
    } else if (ev.event === "toast") {
      const d = parseData("toast", ev.data);
      if (d) {
        yield {
          type: "toast",
          level: (d.level ?? "error") as "error" | "info" | "success",
          detail: String(d.detail ?? ""),
        };
      }
    } else if (ev.event === "compact") {
      // 回合末自动压缩进度（ADR-0056）：前端弹不可关闭模态进度框
      const d = parseData("compact", ev.data);
      if (d) {
        yield {
          type: "compact",
          phase: (d.phase === "done" ? "done" : "start"),
          detail: String(d.detail ?? ""),
          pre_tokens: d.pre_tokens as number | undefined,
          post_tokens: d.post_tokens as number | undefined,
        };
      }
    } else if (ev.event === "usage") {
      const d = parseData("usage", ev.data);
      if (d) {
        yield {
          type: "usage",
          input_tokens: Number(d.input_tokens ?? 0),
          output_tokens: Number(d.output_tokens ?? 0),
          cache_creation_input_tokens: Number(d.cache_creation_input_tokens ?? 0),
          cache_read_input_tokens: Number(d.cache_read_input_tokens ?? 0),
          context_window: Number(d.context_window ?? 0),
        };
      }
    } else if (ev.event === "interject_ack") {
      // 插话送达确认（ADR-0048）：检查点消费，前端建插话卡（含用户原话）
      const d = parseData("interject_ack", ev.data);
      if (d) {
        yield {
          type: "interject_ack",
          question: String(d.question ?? ""),
          tool_use_id: String(d.tool_use_id ?? ""),
        };
      }
    } else if (ev.event === "interject_report") {
      // 插话汇报全文（ADR-0048）：一次性推送（非逐 token）
      const d = parseData("interject_report", ev.data);
      if (d) {
        yield {
          type: "interject_report",
          tool_use_id: String(d.tool_use_id ?? ""),
          text: String(d.text ?? ""),
        };
      }
    } else if (ev.event === "fallback") {
      // 兜底模型切换进度（ADR-0061）：searching（进时间线进行中）/
      // switched（已切换）/ failed（全部不可用，附各候选被拒原因）
      const d = parseData("fallback", ev.data);
      if (d) {
        const phase = d.phase === "switched" || d.phase === "failed" ? d.phase : "searching";
        const report = Array.isArray(d.report)
          ? d.report.map((r) => ({
              label: String((r as Record<string, unknown>)?.label ?? ""),
              reason: String((r as Record<string, unknown>)?.reason ?? ""),
            }))
          : [];
        yield {
          type: "fallback",
          phase,
          detail: String(d.detail ?? ""),
          from_model: (d.from_model as string | null | undefined) ?? null,
          to_model: (d.to_model as string | null | undefined) ?? null,
          reason: (d.reason as string | null | undefined) ?? null,
          report,
        };
      }
    } else if (ev.event === "user_seq") {
      // 回退锚点即时绑定（ADR-0027 补口）：本轮 message_user 落库 seq
      const d = parseData("user_seq", ev.data);
      if (d && typeof d.seq === "number") {
        yield { type: "user_seq", seq: d.seq };
      }
    } else if (ev.event === "cache_miss") {
      // 前缀缓存失效标记（仅当轮 SSE，不落库——刷新/切会话后消失）
      const d = parseData("cache_miss", ev.data);
      if (d) {
        yield {
          type: "cache_miss",
          hit_ratio: Number(d.hit_ratio ?? 0),
          cache_read: Number(d.cache_read ?? 0),
          total_input: Number(d.total_input ?? 0),
          baseline_input: Number(d.baseline_input ?? 0),
          reason: d.reason === "no_cache_field" ? "no_cache_field" : "expired",
        };
      }
    } else if (ev.event === "progress") {
      // 生成进度心跳（2026-12-07）：长生成期间给占位气泡存活信号
      const d = parseData("progress", ev.data);
      if (d) {
        // 整回合累计口径（2026-12-08）：有则透传，无则不出键（旧 runner / 子代理）
        const p: ProgressEvent = {
          type: "progress",
          tokens: Number(d.tokens ?? 0),
          elapsed_sec: Number(d.elapsed_sec ?? 0),
          phase: d.phase === "thinking" ? "thinking" : "generating",
        };
        if (d.round_tokens !== undefined && d.round_tokens !== null) p.round_tokens = Number(d.round_tokens);
        if (d.round_elapsed_sec !== undefined && d.round_elapsed_sec !== null) p.round_elapsed_sec = Number(d.round_elapsed_sec);
        // 实际调用模型（2026-12-23）：兜底切换后与激活预设不同，有则透传
        if (typeof d.model === "string" && d.model) p.model = d.model;
        if (typeof d.model_label === "string" && d.model_label) p.model_label = d.model_label;
        if (typeof d.thinking_depth === "string" && d.thinking_depth) p.thinking_depth = d.thinking_depth;
        yield p;
      }
    } else if (ev.event === "done") {
      // reason 仅对话式提问（ADR-0033）终止时携带（waiting_user）；
      // 正常完成的终端 done data 为空
      const d = parseData("done", ev.data);
      yield { type: "done", reason: d?.reason as string | undefined };
    } else if (ev.event === "error") {
      const d = parseData("error", ev.data);
      yield { type: "error", detail: String(d?.detail ?? "未知错误") };
    } else {
      console.warn(`[chat] 未知 SSE 事件类型，跳过: ${ev.event}`);
    }
  }
}

/** 请求中断指定 session 的 AI 生成（fire-and-forget；失败静默，不阻塞前端收尾）。
 *  5s 超时兜底（ADR-0035）：后端 stop 端点等收尾（≤2s）才返回，极端情况下
 *  请求可能挂起——不设超时会把 _stop() 的 abort 卡住，UI 停在流式态。 */
export async function stopChat(sessionId: string): Promise<void> {
  try {
    await request<{ ok: boolean }>("/api/chat/stop", {
      method: "POST",
      json: { session_id: sessionId },
      signal: AbortSignal.timeout(5000),
    });
  } catch {
    /* 停止是尽力而为：网络/鉴权失败不影响前端把对话收尾 */
  }
}

/** 插话结果：ok = 已写入槽位；pending = 槽位已占用（单槽位不排队）；
 *  not_running = 会话不在生成中（竞态兜底）。 */
export type InterjectResult = "ok" | "pending" | "not_running" | "error";

/** 生成中途插话（ADR-0048）：写入会话级单槽位，agent 在下一个循环顶检查点
 *  消费（suppress_tools 纯文字汇报 → 循环继续，回合不结束）。 */
export async function interject(sessionId: string, text: string): Promise<InterjectResult> {
  try {
    await request<{ ok: boolean }>("/api/chat/interject", {
      method: "POST",
      json: { session_id: sessionId, text },
      signal: AbortSignal.timeout(5000),
    });
    return "ok";
  } catch (e) {
    const code = (e as { code?: string }).code;
    if (code === "INTERJECT_PENDING") return "pending";
    if (code === "SESSION_NOT_RUNNING") return "not_running";
    return "error";
  }
}
