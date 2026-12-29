/** 派活卡轮询、双向锚点跳转与员工顶栏（自 chat-view.ts 外迁，ADR-0068/0070）。 */
import { html, type ReactiveController, type ReactiveControllerHost } from "lit";
import { store, actions } from "../state/store";
import type { Session } from "../state/types";
import { assignmentCardsOf } from "../utils/assignment-cards";
import { fetchSessionDetail } from "../api/sessions";
import { getAssignment, stopAssignment } from "../api/employees";

export interface ChatAssignmentOptions {
  loadSession: (s: Session) => Promise<void>;
  pushToast: (msg: string, level: "success" | "error" | "info", duration: number) => void;
}

export class ChatAssignmentController implements ReactiveController {
  pollTimer?: number;
  stopping: ReadonlySet<string> = new Set();
  origin: { sessionId: string; title: string | null; requestId: string } | null = null;
  private _runningSig = "";

  constructor(
    private host: ReactiveControllerHost,
    private opts: ChatAssignmentOptions,
  ) {
    host.addController(this);
  }

  hostConnected() {}
  hostDisconnected() { this.stopPoll(); }

  private _assignmentInfos() {
    return store.getState().chat.messages.flatMap((m) => assignmentCardsOf(m.tool_steps));
  }

  private static _stepAssignmentId(s: { name: string; output?: string }): string | null {
    const info = assignmentCardsOf([s as never])[0];
    return info ? info.assignment_id : null;
  }

  /** 消息变化后调用：进行中派活 id 集合变化才启停轮询（防每 token 重算）。 */
  syncPoll(): void {
    const ids = this._assignmentInfos().filter((i) => !i.outcome).map((i) => i.assignment_id);
    const sig = ids.join(",");
    if (sig === this._runningSig) return;
    this._runningSig = sig;
    if (ids.length) this.startPoll();
    else this.stopPoll();
  }

  startPoll(): void {
    if (this.pollTimer !== undefined) return;
    this.pollTimer = window.setInterval(() => { void this.poll(); }, 5000);
  }

  stopPoll(): void {
    if (this.pollTimer !== undefined) {
      window.clearInterval(this.pollTimer);
      this.pollTimer = undefined;
    }
  }

  async poll(): Promise<void> {
    const running = this._assignmentInfos().filter((i) => !i.outcome);
    if (!running.length) {
      this.stopPoll();
      return;
    }
    for (const info of running) {
      try {
        const latest = await getAssignment(info.assignment_id);
        this.patchStep(info.assignment_id, latest as unknown as Record<string, unknown>);
      } catch {
        // 404 或网络抖动：下周期重试
      }
    }
  }

  patchStep(assignmentId: string, latest: Record<string, unknown>): void {
    let touched = false;
    const messages = store.getState().chat.messages.map((m) => {
      if (!m.tool_steps) return m;
      let changed = false;
      const steps = m.tool_steps.map((s) => {
        if (s.name !== "dispatch_employee") return s;
        if (ChatAssignmentController._stepAssignmentId(s) !== assignmentId) return s;
        let prev: Record<string, unknown> = {};
        try { prev = JSON.parse(s.output ?? "{}") as Record<string, unknown>; } catch { /* keep */ }
        changed = true;
        return { ...s, output: JSON.stringify({ ...prev, ...latest }) };
      });
      if (!changed) return m;
      touched = true;
      return { ...m, tool_steps: steps };
    });
    if (touched) actions.setChatState({ messages });
  }

  onOpen = async (e: CustomEvent<{ assignmentId: string }>): Promise<void> => {
    try {
      const body = await fetchSessionDetail(e.detail.assignmentId, { metaOnly: true });
      await this.opts.loadSession({
        id: body.id, type: "chat", title: body.title, preview: body.preview,
        updated_at: body.updated_at, message_count: body.message_count,
        mode: body.mode as Session["mode"], starred: body.starred,
      });
    } catch {
      this.opts.pushToast("派活会话不存在或已删除", "error", 4000);
    }
  };

  onStop = async (e: CustomEvent<{ assignmentId: string }>): Promise<void> => {
    const id = e.detail.assignmentId;
    if (this.stopping.has(id)) return;
    this.stopping = new Set(this.stopping).add(id);
    this.host.requestUpdate();
    try {
      await stopAssignment(id);
      this.opts.pushToast("已请求停止派活", "info", 2500);
      const latest = await getAssignment(id).catch(() => null);
      if (latest) this.patchStep(id, latest as unknown as Record<string, unknown>);
    } catch (err) {
      this.opts.pushToast(`停止失败：${(err as Error)?.message || err}`, "error", 4000);
    } finally {
      const next = new Set(this.stopping);
      next.delete(id);
      this.stopping = next;
      this.host.requestUpdate();
    }
  };

  openOriginSession = async (): Promise<void> => {
    const origin = this.origin;
    if (!origin || origin.title === null) return;
    try {
      const body = await fetchSessionDetail(origin.sessionId, { metaOnly: true });
      await this.opts.loadSession({
        id: body.id, type: "chat", title: body.title, preview: body.preview,
        updated_at: body.updated_at, message_count: body.message_count,
        mode: body.mode as Session["mode"], starred: body.starred,
      });
    } catch {
      this.opts.pushToast("来源主会话不存在或已删除", "error", 4000);
    }
  };

  renderEmployeeBar(session: Session): unknown {
    const a = session.assignment;
    const outcome = a?.outcome ?? null;
    const label =
      !outcome ? "派活进行中 · 完成前不能发消息，可点停止"
        : outcome === "passed" && a?.unconditional ? `免检通过 · 评审 ${a?.score ?? "—"} 分（未设门槛，请自行判断是否接收）`
          : outcome === "passed" ? `已达标 · ${a?.score ?? ""} 分`
          : outcome === "exhausted" ? `轮数耗尽 · 最终 ${a?.score ?? "—"} 分，未达标`
            : outcome === "review_failed" ? "评审失败，已终止"
              : outcome === "stopped" ? "已停止" : "已中断（进程重启时仍在进行）";
    const origin = this.origin;
    return html`<div class="employee-bar" role="status">
      ${origin
        ? html`<button class="origin-link" type="button"
                ?disabled=${origin.title === null}
                title=${origin.title === null ? "来源主会话已删除" : `返回主会话：${origin.title}`}
                @click=${() => void this.openOriginSession()}>
            <doclens-icon name="corner-up-left"></doclens-icon>
            <span class="origin-title">${origin.title ?? "来源已删除"}</span>
            ${origin.requestId ? html`<span class="origin-rid">› ${origin.requestId}</span>` : null}
          </button><span class="origin-sep">·</span>`
        : null}
      <doclens-icon name="user-round"></doclens-icon>
      <span>${label}</span>
    </div>`;
  }
}
