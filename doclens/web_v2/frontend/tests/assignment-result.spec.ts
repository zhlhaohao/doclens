/** 派活结局卡（ADR-0070 呈现补全）：
 * - chat-timeline：assignment_start（取首条，防 prepare_dispatch/_loop 双落）+ delivery（末次）
 *   + assignment_end → 单个 result 节点；进行中不产生；
 * - mergeTimeline：result 按 seq 插入，通常在末尾；
 * - <assignment-result>：结局/分数/轮数/token、产物目录、交付物可点（冒泡 reference-click）；
 *   未达标交付的提示语；未申报交付物的提示；旧事件缺 tokens_spent 不崩。
 */
import { describe, it, expect } from "vitest";
import { fixture } from "@open-wc/testing";
import { html } from "lit";
import { buildChatTimeline, mergeTimeline } from "../src/views/chat-timeline";
import "../src/components/assignment-result";
import type { AssignmentResultData } from "../src/components/assignment-result";

function item(kind: string, payload: unknown, seq: number) {
  return { kind, payload: JSON.stringify(payload), seq };
}

const start = {
  employee_id: "e1", employee_name: "研究员", artifact_dir: "C:/kb/产物/20260101-任务",
  task: "写报告", work_mode: "work_first",
};
const delivery = {
  summary: "产出调研报告",
  deliverables: [
    { path: "产物/报告.md", kind: "Markdown", description: "主产物", exists: true },
    { path: "产物/附件.md", kind: "", description: "", exists: false },
  ],
  modified_files: [],
  verified: true,
};
const end = { outcome: "passed", score: 97, iterations: 4, employee_id: "e1", tokens_spent: 13_255_984, token_budget: 0 };

describe("chat-timeline · 派活结局卡", () => {
  it("start + delivery + end → 单个 result 节点；start 双落取首条", () => {
    const items = [
      item("assignment_start", { ...start, artifact_dir: "C:/first" }, 1),
      item("assignment_start", { ...start, artifact_dir: "C:/second", threshold: 90 }, 2),
      item("delivery", { ...delivery, summary: "第一轮" }, 3),
      item("message_ai", { content: "完成", tool_calls: [] }, 4),
      item("review", { iteration: 1, kind: "review", score: 70, threshold: 90, passed: false, issues: [], suggestions: [], summary: "", checks: [], error: "" }, 5),
      item("delivery", delivery, 6),
      item("assignment_end", end, 7),
    ];
    const t = buildChatTimeline(items);
    expect(t.result).not.toBeNull();
    expect(t.result!.seq).toBe(7);
    expect(t.result!.data.employeeName).toBe("研究员");
    expect(t.result!.data.artifactDir).toBe("C:/first");          // 首条
    expect(t.result!.data.delivery?.summary).toBe("产出调研报告"); // 末次申报
    expect(t.result!.data.end).toEqual(end);
  });

  it("进行中（无 end）→ result 为 null，start/delivery 不进消息流", () => {
    const items = [item("assignment_start", start, 1), item("delivery", delivery, 2),
                   item("message_ai", { content: "工作", tool_calls: [] }, 3)];
    const t = buildChatTimeline(items);
    expect(t.result).toBeNull();
    expect(t.messages.length).toBe(1);
  });

  it("普通会话 → result 为 null（既有行为不变）", () => {
    const t = buildChatTimeline([item("message_user", { content: "hi" }, 0), item("message_ai", { content: "yo", tool_calls: [] }, 1)]);
    expect(t.result).toBeNull();
  });

  it("mergeTimeline：result 按 seq 插在末尾；未传 result 不变", () => {
    const r = { seq: 9, data: { end, employeeName: "x", artifactDir: "d", delivery: null } as AssignmentResultData };
    const nodes = mergeTimeline([], [{ role: "user", content: "a", seq: 1, tool_steps: [] } as any], [], r);
    expect(nodes.map((n) => n.type)).toEqual(["message", "assignment-result"]);
    expect(mergeTimeline([], [{ role: "user", content: "a", seq: 1, tool_steps: [] } as any]).map((n) => n.type)).toEqual(["message"]);
  });
});

describe("<assignment-result>", () => {
  const data: AssignmentResultData = { end, employeeName: "研究员", artifactDir: "C:/kb/产物/20260101-任务", delivery };

  it("达标：结局、分数、轮数、token（万为单位）、产物目录、交付物可点", async () => {
    const el = await fixture(html`<assignment-result .data=${data}></assignment-result>`);
    await (el as any).updateComplete;
    const root = el.shadowRoot!;
    expect(root.querySelector(".card")!.className).toContain("passed");
    expect(root.querySelector(".verdict")!.textContent).toContain("已达标");
    expect(root.querySelector(".meta")!.textContent).toContain("最终 97 分 · 4 轮 · 1326 万 token");
    expect(root.querySelector(".dir")!.textContent).toContain("C:/kb/产物/20260101-任务");
    expect(root.textContent).toContain("产出调研报告");
    expect(root.textContent).toContain("会话已归还为普通对话");
    const files = [...root.querySelectorAll("button.file")];
    expect(files.length).toBe(1);                                   // 不存在的文件不可点
    expect(files[0].textContent).toContain("产物/报告.md");
    expect(root.querySelector(".file.missing")!.textContent).toContain("产物/附件.md");
  });

  it("点交付物 → 冒泡 reference-click 带 path（复用预览栏打开链路）", async () => {
    const el = await fixture(html`<assignment-result .data=${data}></assignment-result>`);
    await (el as any).updateComplete;
    const seen: string[] = [];
    el.addEventListener("reference-click", (e: Event) => seen.push((e as CustomEvent).detail.path));
    (el.shadowRoot!.querySelector("button.file") as HTMLElement).click();
    expect(seen).toEqual(["产物/报告.md"]);
  });

  it("未达标结局：提示「未达标交付」", async () => {
    const d = { ...data, end: { ...end, outcome: "exhausted", score: 80 } };
    const el = await fixture(html`<assignment-result .data=${d}></assignment-result>`);
    await (el as any).updateComplete;
    const root = el.shadowRoot!;
    expect(root.querySelector(".card")!.className).toContain("unmet");
    expect(root.querySelector(".verdict")!.textContent).toContain("轮数耗尽");
    expect(root.textContent).toContain("未达标交付");
    const d2 = { ...data, end: { ...end, outcome: "budget_exhausted", score: 72, iterations: 3 } };
    const el2 = await fixture(html`<assignment-result .data=${d2}></assignment-result>`);
    await (el2 as any).updateComplete;
    expect(el2.shadowRoot!.textContent).toContain("预算耗尽");
  });

  it("评审失败 / 停止 / 中断：error 类与对应提示", async () => {
    for (const [outcome, word] of [["review_failed", "未正常提交"], ["stopped", "已停止"], ["interrupted", "已中断"]] as const) {
      const el = await fixture(html`<assignment-result .data=${{ ...data, end: { ...end, outcome } }}></assignment-result>`);
      await (el as any).updateComplete;
      expect(el.shadowRoot!.querySelector(".card")!.className).toContain("error");
      expect(el.shadowRoot!.textContent).toContain(word);
    }
  });

  it("未申报交付物 → 提示；旧事件缺 tokens_spent → 不显示 token、不崩", async () => {
    const d: AssignmentResultData = {
      end: { outcome: "stopped", score: null, iterations: 1, employee_id: null },
      employeeName: "", artifactDir: "", delivery: null,
    };
    const el = await fixture(html`<assignment-result .data=${d}></assignment-result>`);
    await (el as any).updateComplete;
    const txt = el.shadowRoot!.textContent!;
    expect(txt).toContain("未申报交付物");
    expect(txt).not.toContain("token");
    expect(txt).toContain("最终 —");
  });

  it("先评后做：只有 modified_files 时标题为「修改的文件」", async () => {
    const d: AssignmentResultData = {
      ...data, end: { ...end, outcome: "passed" },
      delivery: { summary: "", deliverables: [], modified_files: [{ path: "src/a.py", exists: true }] },
    };
    const el = await fixture(html`<assignment-result .data=${d}></assignment-result>`);
    await (el as any).updateComplete;
    expect(el.shadowRoot!.textContent).toContain("修改的文件");
    expect(el.shadowRoot!.querySelector("button.file")!.textContent).toContain("src/a.py");
  });

  it("同一文件同时出现在 deliverables 与 modified_files → 只列一次；超长摘要截断且 title 保留全文", async () => {
    const long = "按返工意见完成第三轮修订调研报告.md：".repeat(12);
    const d: AssignmentResultData = {
      ...data, end: { ...end, outcome: "passed" },
      delivery: {
        summary: long,
        deliverables: [{ path: "产物/报告.md", kind: "", description: "", exists: true }],
        modified_files: [{ path: "产物/报告.md", exists: true }, { path: "产物/other.py", exists: true }],
      },
    };
    const el = await fixture(html`<assignment-result .data=${d}></assignment-result>`);
    await (el as any).updateComplete;
    const files = [...el.shadowRoot!.querySelectorAll("button.file")].map((b) => b.textContent?.trim());
    expect(files).toEqual(["产物/报告.md", "产物/other.py"]);
    const s = el.shadowRoot!.querySelector("p.summary")!;
    expect(s.textContent!.endsWith("…")).toBe(true);
    expect(s.textContent!.length).toBeLessThan(long.length);
    expect(s.getAttribute("title")).toBe(long);
  });

  it("图片交付物 → 缩略图墙（/api/preview/raw），文档仍走列表；点缩略图冒泡 reference-click", async () => {
    const d: AssignmentResultData = {
      ...data, end: { ...end, outcome: "passed" },
      delivery: {
        summary: "",
        deliverables: [
          { path: "产物/报告.md", kind: "", description: "主产物", exists: true },
          { path: "产物/figures/fig1-市场规模.png", kind: "figure", description: "图 1：市场规模", exists: true },
          { path: "产物/figures/fig2.png", kind: "", description: "", exists: false },     // 不存在 → 列表里划线
          { path: "产物/figures/fig3.svg", kind: "", description: "", exists: true },
        ],
        modified_files: [],
      },
    };
    const el = await fixture(html`<assignment-result .data=${d}></assignment-result>`);
    await (el as any).updateComplete;
    const root = el.shadowRoot!;
    const files = [...root.querySelectorAll("button.file")].map((b) => b.textContent?.trim());
    expect(files).toEqual(["产物/报告.md"]);                          // 图片不进文件列表
    expect(root.querySelector(".file.missing")!.textContent).toContain("产物/figures/fig2.png");
    const thumbs = [...root.querySelectorAll("button.thumb")] as HTMLElement[];
    expect(thumbs.length).toBe(2);
    const imgs = [...root.querySelectorAll("button.thumb img")] as HTMLImageElement[];
    expect(imgs[0].getAttribute("src")).toBe("/api/preview/raw?path=%E4%BA%A7%E7%89%A9/figures/fig1-%E5%B8%82%E5%9C%BA%E8%A7%84%E6%A8%A1.png");
    expect(imgs[0].alt).toBe("图 1：市场规模");
    expect(thumbs[1].querySelector(".cap")!.textContent).toBe("fig3.svg");
    const seen: string[] = [];
    el.addEventListener("reference-click", (e: Event) => seen.push((e as CustomEvent).detail.path));
    thumbs[0].click();
    expect(seen).toEqual(["产物/figures/fig1-市场规模.png"]);
  });
});
