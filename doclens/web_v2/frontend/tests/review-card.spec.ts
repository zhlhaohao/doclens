/** 评审卡（ADR-0070）+ 宿主度量 / 封顶兜底（ADR-0072）：
 * - 宿主度量区与评审技能自报的 checks 分离（机器量 vs 模型说）；
 * - 封顶时分数旁注明「评审员 N · 明示要求未达标」；
 * - 无度量（任务无明示要求 / 先评后做）时整区不渲染——机制静默；
 * - 旧事件（无 measures 字段）兼容。
 */
import { describe, it, expect } from "vitest";
import { fixture } from "@open-wc/testing";
import { html } from "lit";
import "../src/components/review-card";
import type { ReviewEvent } from "../src/api/employees";

function review(over: Partial<ReviewEvent> = {}): ReviewEvent {
  return {
    iteration: 1, kind: "review", score: 89, threshold: 90, passed: false,
    issues: ["缺来源"], suggestions: [], summary: "ok",
    checks: [{ name: "结构", value: "齐全", pass: true }], error: "",
    ...over,
  };
}

const measures: NonNullable<ReviewEvent["measures"]> = {
  requirements: [
    { kind: "length", tier: "strict", min: 3000, max: null, unit: "chars", label: "不少于 3000 字", quote: "不少于 3000 字" },
    { kind: "sections", tier: "strict", min: 5, max: null, unit: "headings", label: "至少 5 个章节", quote: "至少 5 个章节" },
    { kind: "sources", tier: "generic", min: 5, max: null, unit: "any", label: "检索至少 5 份互联网资料", quote: "检索 5 篇资料" },
    { kind: "length", tier: "vague", min: null, max: null, unit: "", label: "内容要充实", quote: "内容要充实" },
  ],
  length: { cjk: 1820, words: 12, files: [{ path: "报告.md", cjk: 1820, words: 12 }, { path: "图.png", skipped: "不可计数" }] },
  sections: { levels: { H2: 3 }, top_content_count: 3, total_without_title: 4, headings: [[2, "a", true]] },
  sources: { arxiv: 2, web: 1, total: 3, items: [] },
  unmet: ["不少于 3000 字", "至少 5 个章节"],
};

describe("<review-card> · 宿主度量（ADR-0072）", () => {
  it("无 measures 时整区不渲染，checks 照常", async () => {
    const el = await fixture(html`<review-card .review=${review()}></review-card>`);
    await (el as any).updateComplete;
    const root = el.shadowRoot!;
    expect(root.querySelector(".checks")).not.toBeNull();
    expect(root.querySelector(".measures")).toBeNull();
    expect(root.textContent).not.toContain("宿主度量");
  });

  it("旧事件（measures 缺省）兼容：不抛、不渲染度量区", async () => {
    const r = review() as Partial<ReviewEvent>;
    delete r.measures;
    const el = await fixture(html`<review-card .review=${r}></review-card>`);
    await (el as any).updateComplete;
    expect(el.shadowRoot!.querySelector(".measures")).toBeNull();
  });

  it("渲染宿主度量区：与 checks 并列；未达标项用警示、泛称用信息、不可计数文件注明", async () => {
    const el = await fixture(html`<review-card .review=${review({ measures })}></review-card>`);
    await (el as any).updateComplete;
    const root = el.shadowRoot!;
    const mz = root.querySelector(".measures")!;
    expect(mz).not.toBeNull();
    expect(mz.querySelector(".measures-title")!.textContent).toContain("宿主度量");
    expect(mz.querySelector('doclens-icon[name="calculator"]')).not.toBeNull();

    const rows = [...mz.querySelectorAll(".measure-row")];
    // 字数（未达标）、章节（未达标）、检索量（泛称 info）= 3 行；vague 单独一行 info
    expect(rows.length).toBe(4);
    expect(rows[0].className).toContain("unmet");
    expect(rows[0].textContent).toContain("不少于 3000 字");
    expect(rows[0].textContent).toContain("1,820 字");
    expect(rows[0].textContent).toContain("报告.md 1820/12");
    expect(rows[0].textContent).toContain("图.png（不可计数）");
    expect(rows[1].className).toContain("unmet");
    expect(rows[1].textContent).toContain("主要分节 3 个");
    expect(rows[2].className).toContain("info");
    expect(rows[2].textContent).toContain("论文 2 篇、网页 1 个，合计 3");
    expect(rows[3].textContent).toContain("「内容要充实」");
    // unmet 行的图标是三角
    expect(rows[0].querySelector('doclens-icon[name="alert-triangle"]')).not.toBeNull();
  });

  it("明确要求达标 → 圆勾 + ok 类；elastic 要求即便不达也只 info", async () => {
    const m: typeof measures = {
      ...measures,
      requirements: [
        { kind: "length", tier: "strict", min: 3000, max: null, unit: "chars", label: "不少于 3000 字", quote: "" },
        { kind: "length", tier: "flex", min: 2700, max: 3300, unit: "chars", label: "2700–3300 字", quote: "" },
      ],
      unmet: [],
    };
    const el = await fixture(html`<review-card .review=${review({ measures: m, score: 95, passed: true })}></review-card>`);
    await (el as any).updateComplete;
    const rows = [...el.shadowRoot!.querySelectorAll(".measure-row")];
    expect(rows[0].className).toContain("ok");
    expect(rows[0].querySelector('doclens-icon[name="circle-check"]')).not.toBeNull();
    expect(rows[1].className).toContain("info");
  });

  it("words 单位显示「词」", async () => {
    const m: typeof measures = {
      ...measures,
      requirements: [{ kind: "length", tier: "strict", min: 500, max: null, unit: "words", label: "不少于 500 words", quote: "" }],
      unmet: ["不少于 500 words"],
    };
    const el = await fixture(html`<review-card .review=${review({ measures: m })}></review-card>`);
    await (el as any).updateComplete;
    expect(el.shadowRoot!.textContent).toContain("12 词");
  });

  it("度量失败注明 error 行", async () => {
    const el = await fixture(html`<review-card .review=${review({ measures: { ...measures, error: "度量失败：ValueError" } })}></review-card>`);
    await (el as any).updateComplete;
    expect(el.shadowRoot!.querySelector(".measures")!.textContent).toContain("度量失败：ValueError");
  });

  it("图表要求（figures）：显示图片文件 / 正文引用 / 合计；未达标用警示", async () => {
    const m: typeof measures = {
      ...measures,
      requirements: [
        { kind: "figures", tier: "strict", min: 5, max: null, unit: "images", label: "至少 5 张图", quote: "至少 5 张图" },
        { kind: "figures", tier: "flex", min: 3, max: 5, unit: "images", label: "约 4 张图", quote: "大概 4 张图" },
      ],
      length: null, sections: null, sources: null,
      figures: { files: 2, embedded: 1, total: 3, embedded_in_artifact: 1,
                 items: [{ path: "p/figures/a.png", embedded: true, in_artifact: true }, { path: "p/figures/b.png", embedded: false, in_artifact: true }, { path: "素材/x.png", embedded: true, in_artifact: false }] },
      unmet: ["至少 5 张图"],
    };
    const el = await fixture(html`<review-card .review=${review({ measures: m })}></review-card>`);
    await (el as any).updateComplete;
    const rows = [...el.shadowRoot!.querySelectorAll(".measures .measure-row")] as HTMLElement[];
    expect(rows[0].className).toContain("unmet");
    expect(rows[0].textContent).toContain("合计 3 张（图片文件 2，1 张已嵌入正文，另引用既有图 1）");
    expect(rows[0].textContent).toContain("a.png；b.png；x.png");
    expect(rows[1].className).toContain("info");               // flex 永不封顶
  });
});

describe("<review-card> · 封顶兜底（ADR-0072）", () => {
  it("raw_score ≠ score → 分数旁注明评审员原分与原因", async () => {
    const el = await fixture(html`<review-card .review=${review({ measures, raw_score: 95 })}></review-card>`);
    await (el as any).updateComplete;
    const capped = el.shadowRoot!.querySelector(".score .capped")!;
    expect(capped).not.toBeNull();
    expect(capped.textContent).toContain("评审员 95");
    expect(capped.textContent).toContain("明示要求未达标");
    expect(el.shadowRoot!.querySelector(".score")!.textContent).toContain("89");
  });

  it("未封顶（raw_score 缺省 / 等于 score）→ 不显示封顶说明", async () => {
    const a = await fixture(html`<review-card .review=${review({ measures, raw_score: null })}></review-card>`);
    await (a as any).updateComplete;
    expect(a.shadowRoot!.querySelector(".capped")).toBeNull();
    const b = await fixture(html`<review-card .review=${review({ measures, raw_score: 89 })}></review-card>`);
    await (b as any).updateComplete;
    expect(b.shadowRoot!.querySelector(".capped")).toBeNull();
  });

  it("measures 有但 unmet 为空 → 不出现 unmet 行", async () => {
    const el = await fixture(html`<review-card .review=${review({ measures: { ...measures, unmet: [] } })}></review-card>`);
    await (el as any).updateComplete;
    expect(el.shadowRoot!.querySelector(".measure-row.unmet")).toBeNull();
  });
});
