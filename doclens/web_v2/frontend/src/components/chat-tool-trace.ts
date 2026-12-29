import { LitElement, html, css, nothing } from "lit";
import { customElement, property, state } from "lit/decorators.js";
import type { TemplateResult } from "lit";
import type { ToolStep } from "../state/types";
import { isAssignmentTool } from "../utils/assignment-cards";
import { copyText, createCopiedFlash } from "../utils/clipboard";
import { dialogHeadStyles } from "../styles/dialog-frame";
import "./spinner";
import "./c-dialog";
import "./icon";

const TOOL_ICON: Record<string, string> = {
  search: "search",
  read_document: "file",
  grep: "search",
  kb_grep: "search",
};

const TOOL_ACTION: Record<string, string> = {
  search: "正在搜索",
  read_document: "正在读取",
  grep: "正在检索",
  kb_grep: "正在检索",
};

/** MCP 工具显示名：mcp__<server>__<tool> → server / tool。 */
function mcpDisplayName(name: string): string | null {
  if (!name.startsWith("mcp__")) return null;
  const rest = name.slice(5);
  const sep = rest.indexOf("__");
  if (sep <= 0) return null;
  return `${rest.slice(0, sep)} / ${rest.slice(sep + 2)}`;
}

/** load_skill 回显摘要：技能 body 动辄上百行，思考过程只需知道加载了哪个技能。
 *  技能名优先取入参 name，兜底解析 output 的 <skill name="..."> 头；
 *  空输出 / 错误不适用（保持原样回显）；全文见「复制全文」与技能管理页。 */
export function skillResultSummary(s: ToolStep): string | null {
  if (s.name !== "load_skill") return null;
  const out = s.output ?? "";
  if (!out || out.startsWith("Error:")) return null;
  const inputName = s.input?.name;
  const name =
    typeof inputName === "string" && inputName.trim()
      ? inputName.trim()
      : out.match(/<skill name="([^"]+)">/)?.[1] ?? "";
  const lines = out.split("\n").length;
  return name ? `已加载技能 "${name}"（${lines} 行）` : `已加载技能内容（${lines} 行）`;
}

export interface DiffRow {
  type: "ctx" | "del" | "add";
  line: string;
}

/** 多行参数值的展示截断（与 output 区 / read_file 回显一致：5 行预览）。
 *  write_file 的 content 等大参数不再整段铺开，展开交互同 output。 */
export function argPreview(text: string, maxLines = 5): { visible: string; totalLines: number } {
  const lines = text.split("\n");
  return {
    visible: lines.length > maxLines ? lines.slice(0, maxLines).join("\n") : text,
    totalLines: lines.length,
  };
}

/** 展示时置顶的路径类参数——模型传参顺序不保证（write_file 常见 content 在
 *  path 之前），文件名先于内容才符合阅读逻辑。 */
const ARG_FIRST_KEYS = ["path", "file_path"];

export function orderedArgEntries(input: Record<string, unknown>): [string, unknown][] {
  const first = ARG_FIRST_KEYS.filter((k) => k in input);
  const rest = Object.entries(input).filter(([k]) => !ARG_FIRST_KEYS.includes(k));
  return [...first.map((k) => [k, input[k]] as [string, unknown]), ...rest];
}

/** 成功输出与已展示内容重复时结果区不渲染；错误输出与带替换处数的
 *  「Edited <path>（替换 N 处）」（diff 只示一处，处数有信息量）照常显示。 */
export function isRedundantOutput(s: ToolStep): boolean {
  const out = s.output ?? "";
  if (out === "" || out.startsWith("Error:")) return false;
  // write_file："Wrote N bytes to <path>" 与 path/content 重复
  if (s.name === "write_file") return true;
  // edit_file："Edited <path>" 与 diff 头的 path 重复
  if (s.name === "edit_file" && typeof s.input?.path === "string") {
    return out === `Edited ${s.input.path}`;
  }
  return false;
}

/** shell 类工具（bash / powershell）成功输出默认收起——命令行输出噪音多，
 *  点击「展开输出」才查看；错误输出不收起（失败原因需直接可见）。 */
export const SHELL_TOOLS = new Set(["bash", "powershell"]);

export function isShellOutputCollapsed(s: ToolStep, showFull: boolean): boolean {
  return SHELL_TOOLS.has(s.name) && s.status !== "error" && !showFull;
}

/** DP 表规模上限：超过则退化为「全删 + 全增」（保真不省略，不做配对） */
const MAX_DIFF_CELLS = 1_000_000;

/** 行级 LCS diff（edit_file 回显用，对齐 Claude Code CLI 观感）：
 *  两边共有的行配对为 ctx 上下文，old 独有为 del，new 独有为 add。 */
export function lineDiff(oldText: string, newText: string): DiffRow[] {
  const a = oldText.split("\n");
  const b = newText.split("\n");
  if (a.length * b.length > MAX_DIFF_CELLS) {
    return [
      ...a.map((line) => ({ type: "del" as const, line })),
      ...b.map((line) => ({ type: "add" as const, line })),
    ];
  }
  // 经典 LCS 长度表（自底向上），再自顶向下回溯出配对
  const n = a.length;
  const m = b.length;
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const rows: DiffRow[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) {
      rows.push({ type: "ctx", line: a[i] });
      i++;
      j++;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      rows.push({ type: "del", line: a[i] });
      i++;
    } else {
      rows.push({ type: "add", line: b[j] });
      j++;
    }
  }
  while (i < n) {
    rows.push({ type: "del", line: a[i] });
    i++;
  }
  while (j < m) {
    rows.push({ type: "add", line: b[j] });
    j++;
  }
  return rows;
}

/** 进入「思考过程」折叠块的步骤：剔除 ask_user_question（渲染为问答卡片）、
 *  check_background（后台轮询无信息量）与编排工具（ADR-0068 渲染为派活卡）。
 *  chat-message 据此决定是否渲染块，chat-stream 据此统计会话内 trace 存在性
 *  （三钮组中间钮的可用性 + 全展开判定）。
 *  user_interject（插话合成条目，ADR-0048）不剔除——插话卡就在时间线内。 */
export function traceStepsOf(steps: ToolStep[] | undefined): ToolStep[] {
  return (steps ?? []).filter(
    (s) => s.name !== "ask_user_question" && s.name !== "check_background" && !isAssignmentTool(s.name),
  );
}

/** 插话合成条目名（ADR-0048）：前端识别渲染插话卡，不按普通工具步骤。 */
export const USER_INTERJECT_NAME = "user_interject";

export function isInterjectStep(s: ToolStep): boolean {
  return s.name === USER_INTERJECT_NAME;
}

/** 兜底模型切换合成条目名（ADR-0061）：前端识别渲染切换卡（from→to /
 *  全部失败 + 候选被拒清单），随回合落库，回看历史可见。 */
export const MODEL_SWITCH_NAME = "model_switch";

export function isModelSwitchStep(s: ToolStep): boolean {
  return s.name === MODEL_SWITCH_NAME;
}

/** 切换卡 input.from/to 的预设名（resolver 标签形态「预设名 · 模型id」；
 *  无分隔符时原样返回）。供下一条消息发送前的「激活预设是否已变」比对。 */
export function presetNameOf(label: string | null | undefined): string {
  const s = (label ?? "").trim();
  const i = s.indexOf(" · ");
  return (i > 0 ? s.slice(0, i) : s).trim();
}

/** 从回合的 tool_steps 里取最后一次兜底切换（{base, fallback} 预设名）；
 *  无切换返回 null。_loadSession 回看时据此恢复「上一回合切过」状态。 */
export function lastModelSwitch(steps: ToolStep[] | undefined): { base: string; fallback: string } | null {
  for (let i = (steps ?? []).length - 1; i >= 0; i--) {
    const s = steps![i];
    if (!isModelSwitchStep(s)) continue;
    const input = (s.input ?? {}) as { from?: string | null; to?: string | null };
    return { base: presetNameOf(input.from), fallback: presetNameOf(input.to) };
  }
  return null;
}

/** 构造整个 trace 的完整可拷贝文本（所有步骤的 name + 完整 input + 完整 output，无截断）。 */
export function buildFullText(steps: ToolStep[]): string {
  const lines: string[] = [`思考过程（${steps.length} 步）`];
  steps.forEach((s, i) => {
    lines.push("");
    lines.push(`[${i + 1}] ${s.name}`);
    if (Object.keys(s.input).length) {
      lines.push("参数：");
      lines.push(JSON.stringify(s.input, null, 2));
    }
    if (s.output != null && s.output !== "") {
      lines.push("结果：");
      lines.push(s.output);
    } else {
      lines.push("结果：（无输出）");
    }
  });
  return lines.join("\n");
}

@customElement("chat-tool-trace")
export class ChatToolTrace extends LitElement {
  static styles = [
    dialogHeadStyles,
    css`
    :host {
      display: block;
      /* 边框减层（2026-10-05）：旧三层 hairline 叠框（bubble → host → step）
       * 视觉杂乱——host 层去边框，改 muted 底 + 圆角与周围留白分层；
       * 边框语义留给 .step 的状态描边（running/error），层级各司其职。 */
      border-radius: var(--cortex-radius-md);
      background: var(--cortex-surface-muted);
      overflow: hidden;
    }
    .summary {
      display: flex; align-items: center; gap: 6px;
      font-size: var(--cortex-fs-sm); color: var(--cortex-text-muted);
      cursor: pointer; user-select: none;
      padding: var(--cortex-space-2) var(--cortex-space-3);
    }
    .summary:hover { background: var(--cortex-surface); }
    .summary .arrow { color: var(--cortex-primary); font-weight: 700; }
    .summary .count { color: var(--cortex-text); font-weight: 600; }
    .steps {
      display: flex; flex-direction: column; gap: 6px;
      margin-top: 8px; padding: 0 var(--cortex-space-2) var(--cortex-space-2);
    }
    .step {
      background: var(--cortex-surface);
      border: 1px solid transparent; /* 占位对齐：状态描边出现时无布局跳动 */
      border-radius: var(--cortex-radius-md);
      padding: 7px 9px;
    }
    .step.running { border-color: var(--cortex-primary); background: var(--cortex-primary-soft); }
    .step.error { border-color: var(--cortex-danger); }
    .head { display: flex; align-items: center; gap: 7px; font-size: var(--cortex-fs-sm); color: var(--cortex-text); }
    .head .name { font-weight: 600; font-family: var(--cortex-font-mono); font-size: var(--cortex-fs-sm); }
    .head .meta { margin-left: auto; color: var(--cortex-text-subtle); font-family: var(--cortex-font-mono); font-size: var(--cortex-fs-xs); }
    .head .ok { color: var(--cortex-success); }
    .head .err { color: var(--cortex-danger); }
    .arg {
      color: var(--cortex-text-muted); margin-top: 3px;
      font-family: var(--cortex-font-mono); font-size: var(--cortex-fs-xs);
      white-space: pre-wrap; word-break: break-word;
    }
    /* edit_file 行级 diff（对齐 Claude Code CLI）：del 红底白字 / add 绿底青字 / ctx 上下文弱化 */
    .diff {
      margin-top: 3px; border: 1px solid var(--cortex-border);
      border-radius: var(--cortex-radius-sm);
      font-family: var(--cortex-font-mono); font-size: var(--cortex-fs-xs);
      max-height: 160px; overflow-y: auto;
      scrollbar-width: none; -ms-overflow-style: none;
    }
    .diff::-webkit-scrollbar { display: none; }
    .diff .dl {
      display: block; padding: 0 6px; min-height: 1.4em; line-height: 1.4;
      white-space: pre-wrap; word-break: break-word;
    }
    .diff .path { color: var(--cortex-text-muted); background: var(--cortex-surface); }
    .diff .ctx { color: var(--cortex-text-muted); }
    .diff .del { background: var(--cortex-danger); color: var(--cortex-on-danger); }
    .diff .add { background: var(--cortex-success); color: var(--cortex-on-primary); }
    .res {
      margin-top: 5px; background: var(--cortex-surface);
      border-radius: var(--cortex-radius-sm); padding: 5px 7px;
      font-family: var(--cortex-font-mono); font-size: var(--cortex-fs-xs);
      color: var(--cortex-text-muted);
      white-space: pre-wrap; word-break: break-word;
      max-height: 96px; overflow-y: auto;
      scrollbar-width: none;
      -ms-overflow-style: none;
    }
    .res::-webkit-scrollbar {
      display: none;
    }
    .res .more, .arg .more { color: var(--cortex-primary); cursor: pointer; display: inline-block; margin-top: 3px; }
    .running-text { color: var(--cortex-primary); font-size: var(--cortex-fs-xs); }
    .summary-actions {
      margin-left: auto;
      display: inline-flex;
      align-items: center;
      gap: var(--cortex-space-2);
    }
    .copy-btn {
      /* 右对齐统一由 .summary-actions 容器承担 */
      margin-left: 0;
      /* 背景融入 .summary 容器（transparent + 无边框），仅 hover/已复制 给轻反馈 */
      background: transparent;
      border: none;
      border-radius: var(--cortex-radius-sm);
      padding: 2px 6px;
      font-size: var(--cortex-fs-xs);
      cursor: pointer;
      color: var(--cortex-text-muted);
      font-family: var(--cortex-font);
      line-height: 1.2;
    }
    .copy-btn:hover { background: var(--cortex-surface); color: var(--cortex-primary); }
    .copy-btn.copied { color: var(--cortex-success); }
    /* 插话卡（ADR-0048）：用户问题 + 模型汇报，按时间序嵌在工具步骤之间。
     * 双色分区（问=主色调底 / 答=常规底）+ 左缘竖条强化「旁路询问」身份。 */
    .interject {
      background: var(--cortex-surface);
      border: 1px solid var(--cortex-border);
      border-left: 3px solid var(--cortex-primary);
      border-radius: var(--cortex-radius-md);
      padding: 7px 9px;
    }
    .interject .q {
      color: var(--cortex-text);
      font-size: var(--cortex-fs-sm);
      white-space: pre-wrap; word-break: break-word;
    }
    .interject .a {
      margin-top: 5px; background: var(--cortex-surface-muted);
      border-radius: var(--cortex-radius-sm); padding: 5px 7px;
      color: var(--cortex-text-muted);
      font-size: var(--cortex-fs-sm);
      white-space: pre-wrap; word-break: break-word;
    }
    .interject .waiting { color: var(--cortex-primary); font-size: var(--cortex-fs-xs); }
    /* 模型切换卡（ADR-0061）：琥珀色左缘标识「救场切换」身份；failed 态
     * 各候选被拒原因以清单列出（用户据此知道该充值哪个账号）。 */
    .model-switch {
      background: var(--cortex-surface);
      border: 1px solid var(--cortex-border);
      border-left: 3px solid var(--cortex-warning);
      border-radius: var(--cortex-radius-md);
      padding: 7px 9px;
      font-size: var(--cortex-fs-sm);
      color: var(--cortex-text);
    }
    .model-switch.failed { border-left-color: var(--cortex-danger); }
    .model-switch .sw-title { display: flex; align-items: center; gap: 6px; }
    .model-switch .arrow { color: var(--cortex-text-muted); }
    .model-switch .reason {
      margin-left: auto; color: var(--cortex-text-muted); font-size: var(--cortex-fs-xs);
    }
    .model-switch .waiting { color: var(--cortex-primary); font-size: var(--cortex-fs-xs); }
    .model-switch ul {
      margin: 6px 0 0; padding-left: 18px; color: var(--cortex-text-muted);
      font-size: var(--cortex-fs-xs);
    }
    .model-switch li { margin: 2px 0; }
    .interject-btn {
      /* 与复制钮同排的标题栏动作钮：生成中才渲染（ADR-0048），提交后转
       * 「已插入」提示态（等检查点送达）；停用态（插话在途）半透明。 */
      background: transparent;
      border: 1px solid var(--cortex-border);
      border-radius: var(--cortex-radius-sm);
      padding: 1px 8px;
      font-size: var(--cortex-fs-xs);
      cursor: pointer;
      color: var(--cortex-primary);
      font-family: var(--cortex-font);
      line-height: 1.4;
    }
    .interject-btn:hover { background: var(--cortex-surface); }
    .interject-btn.sent { color: var(--cortex-text-subtle); cursor: default; }
    .interject-btn.sent:hover { background: transparent; }
    .thinking-btn {
      background: transparent;
      border: none;
      padding: 4px 6px;
      border-radius: var(--cortex-radius-sm);
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      color: var(--cortex-text-muted);
      font-family: var(--cortex-font);
      line-height: 1.2;
    }
    .thinking-btn:hover { background: var(--cortex-surface); color: var(--cortex-primary); }
    .thinking-head-actions {
      display: inline-flex;
      align-items: center;
      gap: var(--cortex-space-2);
    }
    .dlg-copy-btn {
      background: transparent;
      border: 1px solid var(--cortex-border);
      border-radius: var(--cortex-radius-sm);
      padding: 3px 10px;
      cursor: pointer;
      font-size: var(--cortex-fs-xs);
      font-family: var(--cortex-font);
      color: var(--cortex-text-muted);
      display: inline-flex;
      align-items: center;
      gap: 4px;
    }
    .dlg-copy-btn:hover { background: var(--cortex-surface-muted); color: var(--cortex-primary); }
    .dlg-copy-btn.copied { color: var(--cortex-success); border-color: var(--cortex-success); }
    .thinking-body {
      box-sizing: border-box;
      width: min(680px, calc(100vw - 80px));
      max-height: 60vh;
      overflow-y: auto;
      margin: 0;
      padding: var(--cortex-space-4) var(--cortex-space-6);
      font-size: var(--cortex-fs-sm);
      line-height: 1.6;
      color: var(--cortex-text);
      white-space: pre-wrap;
      word-break: break-word;
    }
  `];

  @property({ attribute: false }) steps: ToolStep[] = [];
  /** 模型思考内容全文（2026-12-29）：仅非空时显示 sparkles 查看钮，
   *  点击打开弹窗展示纯思考文字（与工具步骤展开互不干扰）。 */
  @property({ attribute: false }) thinking = "";
  @state() private _thinkingOpen = false;
  @state() private _thinkingCopied = false;
  private _thinkingCopyTimer?: number;
  /** 全局展开指令（chat-stream 三钮组中间钮下发）：true/false 强制本 trace
   *  的展开态并压过流式自动展开/收起；null = 自动管理。
   *  指令生效期间视同「已手动切换」（自动行为停摆），指令清空后解冻。 */
  @property({ attribute: false }) expandOverride: boolean | null = null;
  /** 插话在途（ADR-0048）：宿主在提交后置 true（按钮转「已插入」禁点），
   *  interject_ack 送达（本 trace 出现 user_interject 步骤）后回落可点。 */
  @property({ type: Boolean }) interjectPending = false;
  /** 回合生成中（ADR-0048）：插话按钮显隐锚点——绑会话 streaming 态而非
   *  running 步骤（LLM 流式间隙步骤全 done，按步骤判定会闪烁显隐）。 */
  @property({ type: Boolean }) generating = false;
  @state() private _expanded = false;
  /** 用户手动切换过展开态——此后运行态自动展开/收起不再覆盖。 */
  private _userToggled = false;
  @state() private _fullResultIds = new Set<string>();
  @state() private _copied = false;
  /** 复制反馈复位（AP-41：句柄化 + 卸载清理，统一走 utils/clipboard）。 */
  private _copiedFlash = createCopiedFlash(() => { this._copied = false; });

  /** 置 _copied（复位由 _copiedFlash 统一安排，单一定时器入口）。 */
  private _flashCopied(): void {
    this._copied = true;
    this._copiedFlash.flash();
  }

  disconnectedCallback(): void {
    this._copiedFlash.dispose();
    if (this._thinkingCopyTimer !== undefined) {
      clearTimeout(this._thinkingCopyTimer);
      this._thinkingCopyTimer = undefined;
    }
    super.disconnectedCallback();
  }

  /** 已上报给宿主的展开态（避免每次 updated 重复派发同一状态） */
  private _reportedExpanded: boolean | null = null;
  /** lineDiff 结果记忆化（tool_use_id + 两文本长度 → 行）：流式期间每次
   *  input_json_delta 触发重渲染，O(n×m) LCS DP 不记忆化则每 delta 重算
   *  数十万 cell；文本单调增长，长度即版本号。超上限清空防长会话累积。 */
  private _diffCache = new Map<string, DiffRow[]>();

  willUpdate(changed: Map<string, unknown>) {
    // 全局指令优先（2026-10-21「展开全部/收起全部」钮）：非 null 时直接下发
    // 展开态并冻结自动行为；回到 null 时解冻，展开态保持当下值由宿主决定
    // （新消息由 chat-view → chat-stream.resetTraceExpand() 统一重置）
    if (changed.has("expandOverride")) {
      const override = this.expandOverride;
      this._userToggled = override !== null;
      if (override !== null) this._expanded = override;
    }
    if (changed.has("steps")) {
      const oldSteps = (changed.get("steps") as ToolStep[] | undefined) ?? [];
      const wasRunning = oldSteps.some((s) => s.status === "running");
      const nowRunning = this.steps.some((s) => s.status === "running");
      // 自动展开/收起只服务未手动操作过的 trace；用户切换过展开态后
      // 不再覆盖（手工展开不会被「运行结束自动收起」回吞）
      if (!this._userToggled) {
        if (!wasRunning && nowRunning) this._expanded = true;
        else if (wasRunning && !nowRunning) this._expanded = false;
      }
    }
  }

  updated() {
    // 展开态变化（自动展开/收起、全局指令生效）上报给 chat-stream：
    // 三钮组中间钮据各 trace 的实际状态算「展开全部 / 收起全部」
    if (this._reportedExpanded !== this._expanded) this._reportExpanded(false);
  }

  /** 上报当前展开态。manual=true = 用户手动单点 → 宿主作废全局指令。
   *  key 取首步 tool_use_id（会话内唯一、跨重渲染稳定）。 */
  private _reportExpanded(manual: boolean) {
    const key = this.steps[0]?.tool_use_id;
    if (!key) return;
    this._reportedExpanded = this._expanded;
    this.dispatchEvent(
      new CustomEvent("trace-expanded", {
        detail: { key, expanded: this._expanded, manual },
        bubbles: true,
        composed: true,
      }),
    );
  }

  private _toggle() {
    this._userToggled = true;
    this._expanded = !this._expanded;
    this._reportExpanded(true);
  }

  private _toggleResult(id: string) {
    const next = new Set(this._fullResultIds);
    if (next.has(id)) next.delete(id); else next.add(id);
    this._fullResultIds = next;
  }

  private async _onCopy(e: Event) {
    e.stopPropagation();
    const text = buildFullText(this.steps);
    if (await copyText(text)) this._flashCopied();
  }

  private _renderArgs(s: ToolStep): TemplateResult {
    const entries = orderedArgEntries(s.input);
    // pre-wrap 下模板换行会渲染成空行：参数间用 <br> 显式分隔，map 外不另起行。
    // 大块多行参数（write_file 的 content 等）不写 key 标签、值从新行开始；
    // 单行参数保持「key: value」同行。
    return html`${entries.map(([k, v], i) => {
      const text = typeof v === "string" ? v : JSON.stringify(v);
      const multi = text.includes("\n");
      const label = multi ? nothing : html`${k}: `;
      // 多行内容块与上方参数间空一行（两个 <br>），单行参数紧邻上一行
      const gap = i === 0 ? nothing : multi ? html`<br /><br />` : html`<br />`;
      return html`${gap}${label}${this._renderArgValue(s, k, v)}`;
    })}`;
  }

  /** 单个参数值：多行超 5 行截断为预览 + 「展开全部」（键 `${tool_use_id}:arg:${key}`
   *  复用 _fullResultIds 展开态，与 output 区交互一致）；非字符串 JSON 序列化。 */
  private _renderArgValue(s: ToolStep, key: string, value: unknown): TemplateResult {
    const text = typeof value === "string" ? value : JSON.stringify(value);
    const argKey = `${s.tool_use_id}:arg:${key}`;
    const { visible, totalLines } = argPreview(text);
    const truncated = !this._fullResultIds.has(argKey) && totalLines > 5;
    return html`${truncated ? visible : text}${truncated
      ? html`<span class="more" @click=${() => this._toggleResult(argKey)}>展开全部 (${totalLines} 行) ⌄</span>`
      : nothing}`;
  }

  /** edit_file 参数 → 行级 diff 块（首行 path，其后 ctx/-/+ 行）；running 中即展示
   *  （能看到将要改什么）。old_text/new_text 非 string 时返回 null，回退通用参数渲染。 */
  private _renderEditDiff(s: ToolStep): TemplateResult | null {
    if (s.name !== "edit_file") return null;
    const { path, old_text, new_text } = s.input;
    if (typeof old_text !== "string" || typeof new_text !== "string") return null;
    const key = `${s.tool_use_id}:${old_text.length}:${new_text.length}`;
    let rows = this._diffCache.get(key);
    if (rows === undefined) {
      if (this._diffCache.size > 64) this._diffCache.clear();
      rows = lineDiff(old_text, new_text);
      this._diffCache.set(key, rows);
    }
    const prefix: Record<DiffRow["type"], string> = { ctx: "  ", del: "- ", add: "+ " };
    return html`
      <div class="diff">
        ${typeof path === "string" && path
          ? html`<span class="dl path">${path}</span>`
          : nothing}
        ${rows.map(
          (r) => html`<span class="dl ${r.type}">${prefix[r.type]}${r.line}</span>`,
        )}
      </div>
    `;
  }

  private _renderStep(s: ToolStep) {
    if (isInterjectStep(s)) return this._renderInterject(s);
    if (isModelSwitchStep(s)) return this._renderModelSwitch(s);
    const running = s.status === "running";
    const error = s.status === "error";
    const mcpName = mcpDisplayName(s.name);
    const icon = mcpName ? "plug" : (TOOL_ICON[s.name] ?? "settings");
    // load_skill 有摘要时结果区只显示技能名（不渲染正文、无展开按钮）
    const summary = skillResultSummary(s);
    const showFull = this._fullResultIds.has(s.tool_use_id);
    // bash / powershell 成功输出默认收起，点击「展开输出」查看（再点收起）
    const shellCollapsed = isShellOutputCollapsed(s, showFull);
    // write_file 成功输出与 path/content 重复，整块不渲染（含「（无输出）」占位）
    const hideOutput = isRedundantOutput(s);
    // edit_file 有 diff 块时替代通用参数区（path 进 diff 头，old/new 进 diff 行）
    const editDiff = this._renderEditDiff(s);
    const { visible, totalLines } = argPreview(s.output ?? "");
    const truncated = !showFull && !summary && totalLines > 5;
    const hasOutput = s.output != null && s.output !== "";
    return html`
      <div class="step ${running ? "running" : ""} ${error ? "error" : ""}">
        <div class="head">
          ${running ? html`<c-spinner class="spin" size="12" variant="reverse"></c-spinner>` : html`<doclens-icon name=${icon}></doclens-icon>`}
          <span class="name" title=${s.name}>${mcpName ?? s.name}</span>
          ${running ? html`<span class="running-text">${mcpName ? `正在调用 ${mcpName.split(" / ")[0]}` : (TOOL_ACTION[s.name] ?? "正在调用")}...</span>` : null}
          <span class="meta">
            ${!running ? (error ? html`<doclens-icon class="err" name="x"></doclens-icon>` : html`<doclens-icon class="ok" name="check"></doclens-icon>`) : null}
            ${s.duration_ms != null ? html` ${Math.round(s.duration_ms)}ms` : null}
          </span>
        </div>
        ${editDiff
          ?? (Object.keys(s.input).length ? html`<div class="arg">${this._renderArgs(s)}</div>` : null)}
        ${hasOutput
          ? (hideOutput
              ? nothing
              : shellCollapsed
                ? html`<div class="res"><span class="more" @click=${() => this._toggleResult(s.tool_use_id)}>展开输出 (${totalLines} 行) ⌄</span></div>`
                : summary
                  ? html`<div class="res">${summary}</div>`
                  : html`<div class="res">${visible}${truncated
                      ? html`<span class="more" @click=${() => this._toggleResult(s.tool_use_id)}>展开全部 (${totalLines} 行) ⌄</span>`
                      : null}</div>`)
          : (running ? null : html`<div class="arg">（无输出）</div>`)}
      </div>
    `;
  }

  /** 插话卡（ADR-0048）：问（input.question）+ 汇报（output）。
   *  流式期间：ack 建卡时 output 尚未回填（running 态显示「正在汇报…」占位），
   *  interject_report 到达后回填（done 态）。回看：落库条目两字段齐全。 */
  private _renderInterject(s: ToolStep): TemplateResult {
    const question = typeof s.input?.question === "string" ? s.input.question : "";
    const report = s.output ?? "";
    const waiting = s.status === "running";
    return html`
      <div class="interject">
        <div class="q">💬 ${question}</div>
        ${report
          ? html`<div class="a">${report}</div>`
          : waiting
            ? html`<div class="waiting">正在汇报…</div>`
            : nothing}
      </div>
    `;
  }

  private _onInterjectClick(e: Event) {
    e.stopPropagation();
    // 宿主（chat-message → chat-view）承接：开原生 dialog（ADR-0048 决策 7）
    this.dispatchEvent(
      new CustomEvent("interject-request", {
        detail: { toolUseId: this.steps[0]?.tool_use_id ?? "" },
        bubbles: true,
        composed: true,
      }),
    );
  }

  /** 模型切换卡（ADR-0061）：from → to（原因）；failed 态列各候选被拒原因。
   *  流式期间：searching 建卡（running 态「正在寻找可用兜底模型…」），
   *  switched/failed 到达回填。回看：落库条目字段齐全。 */
  private _renderModelSwitch(s: ToolStep): TemplateResult {
    const input = (s.input ?? {}) as {
      from?: string | null; to?: string | null; reason?: string | null;
      report?: { label: string; reason: string }[];
    };
    const waiting = s.status === "running";
    const failed = s.status === "error" || (!input.to && !waiting);
    const reasonLabel =
      input.reason === "quota" ? "额度耗尽"
        : input.reason === "transient" ? "服务暂时不可用"
        : null;
    const report = Array.isArray(input.report) ? input.report : [];
    return html`
      <div class="model-switch ${failed ? "failed" : ""}">
        <div class="sw-title">
          <span>🔀</span>
          ${waiting
            ? html`<span>正在寻找可用的兜底模型…</span>`
            : failed
              ? html`<span>兜底模型全部不可用</span>`
              : html`<span class="from">${input.from ?? "?"}</span>
                     <span class="arrow">→</span>
                     <span class="to">${input.to ?? "?"}</span>`}
          ${reasonLabel ? html`<span class="reason">${reasonLabel}</span>` : null}
        </div>
        ${s.output && !waiting ? html`<div class="a">${s.output}</div>` : null}
        ${failed && report.length
          ? html`<ul>${report.map(
                (r) => html`<li><b>${r.label}</b>：${r.reason}</li>`,
              )}</ul>`
          : nothing}
      </div>
    `;
  }

  render() {
    if (!this.steps.length) return null;
    const running = this.steps.some((s) => s.status === "running");
    // 插话入口（ADR-0048）：主锚点是 generating（会话 streaming 态，整回合
    // 稳定），并兜底 `|| running`——LLM 流式间隙（步骤全 done、下一轮
    // tool_call 未到）父级状态若有任何缺失，running 仍在场即不隐藏；
    // 历史消息（步骤全 done 且非生成中）天然两者皆假，不亮按钮。
    const showInterjectBtn = this.generating || running;
    return html`
      <div class="summary" @click=${this._toggle}>
        <doclens-icon class="arrow" name=${this._expanded ? "chevron-down" : "chevron-right"}></doclens-icon>
        思考过程 · <span class="count">${this.steps.length} 步</span>
        <span class="summary-actions" @click=${(e: Event) => e.stopPropagation()}>
          ${showInterjectBtn
            ? html`<button class="interject-btn ${this.interjectPending ? "sent" : ""}"
                ?disabled=${this.interjectPending}
                @click=${this._onInterjectClick}
                title=${this.interjectPending ? "已插入，等待当前步骤完成后送达" : "插话：在生成中途向 AI 提问，不打断任务"}>
                ${this.interjectPending ? "已插入" : "插话"}
              </button>`
            : nothing}
          ${this.thinking.trim()
            ? html`<button class="thinking-btn" title="查看思考内容" aria-label="查看思考内容"
                @click=${this._openThinking}>
                <doclens-icon name="sparkles"></doclens-icon>
              </button>`
            : nothing}
          <button class="copy-btn ${this._copied ? "copied" : ""}" @click=${this._onCopy} title=${this._copied ? "已复制" : "复制全文"}>${this._copied ? html`<doclens-icon name="check"></doclens-icon> 已复制` : html`<doclens-icon name="copy"></doclens-icon>`}</button>
        </span>
      </div>
      ${this._expanded ? html`<div class="steps">${this.steps.map((s) => this._renderStep(s))}</div>` : null}
      ${this._thinkingOpen
        ? html`<c-dialog ?open=${this._thinkingOpen} minWidth="640"
            @cancel=${this._closeThinking}
            @close=${this._closeThinking}>
            <div class="head">
              <h3>思考内容</h3>
              <div class="thinking-head-actions">
                <button class="dlg-copy-btn ${this._thinkingCopied ? "copied" : ""}" @click=${this._onCopyThinking}>
                  ${this._thinkingCopied ? "已复制" : "复制"}
                </button>
                <button class="close-btn" aria-label="关闭" @click=${this._closeThinking}>✕</button>
              </div>
            </div>
            <div class="thinking-body">${this.thinking}</div>
          </c-dialog>`
        : nothing}
    `;
  }

  private _openThinking(e: Event) {
    e.stopPropagation();
    this._thinkingOpen = true;
  }

  private _closeThinking = () => {
    this._thinkingOpen = false;
    this._thinkingCopied = false;
    if (this._thinkingCopyTimer !== undefined) {
      clearTimeout(this._thinkingCopyTimer);
      this._thinkingCopyTimer = undefined;
    }
  };

  private async _onCopyThinking(e: Event) {
    e.stopPropagation();
    if (await copyText(this.thinking)) {
      this._thinkingCopied = true;
      if (this._thinkingCopyTimer !== undefined) clearTimeout(this._thinkingCopyTimer);
      this._thinkingCopyTimer = window.setTimeout(() => {
        this._thinkingCopied = false;
        this._thinkingCopyTimer = undefined;
      }, 1500);
    }
  }
}

declare global {
  interface HTMLElementTagNameMap {
    "chat-tool-trace": ChatToolTrace;
  }
}
