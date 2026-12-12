import { describe, it, expect, vi, beforeEach } from "vitest";
import { fixture } from "@open-wc/testing";
import { html } from "lit";

/** mermaid 动态 import 打桩（同 chat-message-mermaid.spec）：真实渲染需要 DOM
 *  度量（jsdom 不稳），这里只验证「围栏分流 → 占位 → 异步回填 / 失败降级 /
 *  重渲」的编排逻辑，以及文档预览特有的行号锚点与分页懒渲染接线。 */
const renderMock = vi.fn();
vi.mock("mermaid", () => ({
  default: {
    initialize: vi.fn(),
    render: (...args: unknown[]) => renderMock(...args),
  },
}));

import "../src/components/md-viewer";
import "../src/components/chat-message";
import { MdViewer } from "../src/components/md-viewer";
import { ChatMessageEl } from "../src/components/chat-message";

const SVG = '<svg data-testid="mmd" viewBox="0 0 10 10"><text>x</text></svg>';
const FENCE = "```mermaid\nflowchart TD\n  A[索引] --> B[检索]\n```";

async function settle(el: MdViewer, rounds = 4) {
  // 动态 import + async render 跨多个微任务/宏任务；轮询直到稳定
  for (let i = 0; i < rounds; i++) {
    await el.updateComplete;
    await new Promise((r) => setTimeout(r, 0));
  }
}

const anchorLines = (el: MdViewer): string[] =>
  Array.from(el.shadowRoot!.querySelectorAll("[data-source-line]")).map((n) =>
    n.getAttribute("data-source-line"),
  );

describe("<md-viewer> mermaid 围栏（文档预览）", () => {
  beforeEach(() => {
    renderMock.mockReset();
  });

  it("```mermaid 输出占位块（非代码块）并回填 svg；占位块带行号锚点", async () => {
    renderMock.mockResolvedValue({ svg: SVG });
    const el = (await fixture(
      html`<md-viewer content=${`前文\n\n${FENCE}\n\n后文`}></md-viewer>`,
    )) as MdViewer;
    await settle(el);

    const block = el.shadowRoot!.querySelector<HTMLElement>(".mermaid-block")!;
    expect(block).toBeTruthy();
    expect(block.querySelector("svg")).toBeTruthy();
    expect(block.classList.contains("mermaid-error")).toBe(false);
    // 传给 mermaid 的是源码本体（非 HTML 转义后的文本）
    expect(renderMock.mock.calls[0][1]).toContain("flowchart TD");
    // 行号锚点：围栏首行是全文第 3 行（前文 / 空行 / ```mermaid）
    expect(block.getAttribute("data-source-line")).toBe("3");
    // 锚点序列完整：缺锚点的块会从行定位序列消失（围栏 4 行 → 后文在第 8 行）
    expect(anchorLines(el)).toEqual(["1", "3", "8"]);
    // 不再走代码块：无带 language-mermaid 的 pre、无复制钮
    expect(el.shadowRoot!.querySelector("pre.language-mermaid")).toBeNull();
    expect(el.shadowRoot!.querySelector(".language-mermaid")).toBeNull();
    expect(el.shadowRoot!.querySelector(".copy-btn")).toBeNull();
  });

  it("普通代码块不受影响：<pre data-source-line> + 复制钮 + language-*", async () => {
    const el = (await fixture(
      html`<md-viewer content=${"说明\n\n```python\nprint(1)\n```"}></md-viewer>`,
    )) as MdViewer;
    await settle(el);

    const pre = el.shadowRoot!.querySelector<HTMLElement>("pre[data-source-line]")!;
    expect(pre).toBeTruthy();
    expect(pre.getAttribute("data-source-line")).toBe("3");
    expect(pre.querySelector("code")!.classList.contains("language-python")).toBe(true);
    expect(pre.querySelector(".copy-btn")).toBeTruthy();
    expect(el.shadowRoot!.querySelector(".mermaid-block")).toBeNull();
    expect(renderMock).not.toHaveBeenCalled();
  });

  it("渲染失败 → 源码保留 + .mermaid-error + title 带错误（不炸预览）", async () => {
    renderMock.mockRejectedValue(new Error("Parse error on line 2"));
    const el = (await fixture(
      html`<md-viewer content=${FENCE}></md-viewer>`,
    )) as MdViewer;
    await settle(el);

    const block = el.shadowRoot!.querySelector<HTMLElement>(".mermaid-block")!;
    expect(block.classList.contains("mermaid-error")).toBe(true);
    expect(block.title).toContain("Parse error");
    expect(block.querySelector(".mermaid-src")!.textContent).toContain("flowchart TD");
  });

  it("分页懒渲染：围栏所在页回填 svg，行号锚点为全文绝对行号", async () => {
    renderMock.mockResolvedValue({ svg: SVG });
    // 行：1 P1 / 2 空 / 3 P2 / 4 ```mermaid / 5 flowchart / 6 A-->B / 7 ``` / 8 空 / 9 P3
    const content = "P1\n\nP2\n```mermaid\nflowchart TD\nA-->B\n```\n\nP3";
    const pages = [
      { label: "第 1 页", line_start: 1 },
      { label: "第 2 页", line_start: 3 },
    ];
    const el = (await fixture(
      html`<md-viewer .content=${content} .pages=${pages}></md-viewer>`,
    )) as MdViewer;
    await settle(el);

    const card = el.shadowRoot!.querySelector<HTMLElement>('.page-card[data-page-index="1"]')!;
    const block = card.querySelector<HTMLElement>(".page-content .mermaid-block")!;
    expect(block).toBeTruthy();
    expect(block.querySelector("svg")).toBeTruthy();
    // 分块内第 2 行 + 页起始偏移 2 = 全文第 4 行
    expect(block.getAttribute("data-source-line")).toBe("4");
  });

  it("content 变化 → innerHTML 重建后 svg 重渲；content 未变的重渲染不丢 svg", async () => {
    renderMock.mockResolvedValue({ svg: SVG });
    const el = (await fixture(html`<md-viewer content=${FENCE}></md-viewer>`)) as MdViewer;
    await settle(el);
    expect(el.shadowRoot!.querySelector(".mermaid-block svg")).toBeTruthy();
    const callsAfterFirst = renderMock.mock.calls.length;

    // content 未变（仅 keyword 变）：解析记忆化 + innerHTML 同值跳过，svg 不丢、不重渲
    el.keyword = "flowchart";
    await settle(el);
    expect(renderMock.mock.calls.length).toBe(callsAfterFirst);
    expect(el.shadowRoot!.querySelector(".mermaid-block svg")).toBeTruthy();

    // content 变化：占位块重建（无 svg）→ 再次渲染
    el.content = `${FENCE}\n\n补充说明`;
    await settle(el);
    expect(renderMock.mock.calls.length).toBeGreaterThan(callsAfterFirst);
    expect(el.shadowRoot!.querySelector(".mermaid-block svg")).toBeTruthy();
    expect(el.shadowRoot!.querySelector(".md-body")!.textContent).toContain("补充说明");
  });

  it("关键词高亮不改写 svg 内文本（HTML <mark> 插进 SVG 子树会让标签消失）", async () => {
    renderMock.mockResolvedValue({ svg: SVG });
    const el = (await fixture(html`<md-viewer content=${FENCE}></md-viewer>`)) as MdViewer;
    await settle(el);
    expect(el.shadowRoot!.querySelector(".mermaid-block svg text")).toBeTruthy();

    el.keyword = "x"; // 命中 svg 内 <text>x</text>
    await settle(el);
    const block = el.shadowRoot!.querySelector<HTMLElement>(".mermaid-block")!;
    expect(block.querySelector("svg text")!.textContent).toBe("x");
    expect(block.querySelector("mark")).toBeNull();
    expect(el.shadowRoot!.querySelector(".md-body")!.textContent).toContain("x");
  });
});

describe("mermaid 公共样式块（styles/mermaid-styles）", () => {
  /** styles 是数组（公共块组合）——拼全体 cssText 断言（仿 content-width.spec）。 */
  function cssTextOf(cls: unknown): string {
    const styles = (cls as any).styles;
    if (typeof styles?.cssText === "string") return styles.cssText;
    return (styles as { cssText: string }[]).map((s) => s.cssText).join("\n");
  }

  it("AI 气泡与文档预览共用同一份 .mermaid-block 样式", () => {
    for (const cls of [MdViewer, ChatMessageEl]) {
      const cssText = cssTextOf(cls);
      expect(cssText).toMatch(/\.md-body \.mermaid-block \.mermaid-src/);
      expect(cssText).toMatch(/\.md-body \.mermaid-block\.mermaid-error/);
    }
  });
});
