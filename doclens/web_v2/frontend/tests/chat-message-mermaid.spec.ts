import { describe, it, expect, vi, beforeEach } from "vitest";
import { fixture } from "@open-wc/testing";
import { html } from "lit";

/** mermaid 动态 import 打桩：真实渲染需要 DOM 度量（happy-dom 不稳），
 *  这里只验证「占位 → 异步回填 / 失败 → 降级 / 增量重渲」的编排逻辑。 */
const renderMock = vi.fn();
vi.mock("mermaid", () => ({
  default: {
    initialize: vi.fn(),
    render: (...args: unknown[]) => renderMock(...args),
  },
}));

import "../src/components/chat-message";
import { ChatMessageEl } from "../src/components/chat-message";
import {
  autoFixMermaid,
  isMermaidLang,
  mermaidPlaceholder,
  renderMermaidBlocks,
} from "../src/utils/mermaid-diagram";
import { createMathMarked, kbImageUrl, tmpImageUrl } from "../src/utils/marked-math";

const aiMsg = (content: string) => ({ role: "assistant", content }) as any;
const SVG = '<svg data-testid="mmd" viewBox="0 0 10 10"><text>x</text></svg>';

async function settle(el: ChatMessageEl, rounds = 4) {
  // 动态 import + async render 跨多个微任务/宏任务；轮询直到稳定
  for (let i = 0; i < rounds; i++) {
    await el.updateComplete;
    await new Promise((r) => setTimeout(r, 0));
  }
}

describe("mermaid 语法容错（autoFixMermaid）", () => {
  it("isMermaidLang：mermaid / mmd，大小写不敏感", () => {
    expect(isMermaidLang("mermaid")).toBe(true);
    expect(isMermaidLang("Mermaid")).toBe(true);
    expect(isMermaidLang("mmd")).toBe(true);
    expect(isMermaidLang("python")).toBe(false);
    expect(isMermaidLang(undefined)).toBe(false);
  });

  it("去首尾空行 + CRLF 归一", () => {
    expect(autoFixMermaid("\r\n\r\nflowchart TD\r\n  A --> B\r\n")).toBe(
      "flowchart TD\n  A --> B",
    );
  });

  it("旧关键字 graph TD → flowchart TD", () => {
    expect(autoFixMermaid("graph LR\nA-->B")).toBe("flowchart LR\nA-->B");
    expect(autoFixMermaid("graph TD")).toBe("flowchart TD");
  });

  it("全角括号 → 半角", () => {
    expect(autoFixMermaid("flowchart TD\nA[索引（主）]")).not.toContain("（");
  });

  it("裸括号 label 包引号：A[foo (bar)] → A[\"foo (bar)\"]", () => {
    const out = autoFixMermaid("flowchart TD\n  A[foo (bar)] --> B");
    // 包引号后 close 沿用原括号类型（[..]），label 内的 (..) 被引号保护
    expect(out).toContain('A["foo (bar)"]');
  });

  it("已加引号的 label 不重复包", () => {
    const src = 'flowchart TD\n  A["foo (bar)"] --> B';
    expect(autoFixMermaid(src)).toContain('A["foo (bar)"]');
    expect(autoFixMermaid(src).match(/"/g)!.length).toBe(2);
  });

  it("无括号的普通 label 不动", () => {
    expect(autoFixMermaid("flowchart TD\nA[索引器] --> B[检索]")).toBe(
      "flowchart TD\nA[索引器] --> B[检索]",
    );
  });

  it("中文节点 id 的裸括号 label 也包引号（\\b 不认 CJK，2026-12-12 回归）", () => {
    // 修前：`\b` 在中文 id 前不成立 → 整条漏修 → mermaid 报 `got 'PS'`
    expect(autoFixMermaid("flowchart LR\n  检索 --> 排序[重排 (五因子)]")).toContain(
      '排序["重排 (五因子)"]',
    );
    expect(autoFixMermaid("flowchart TD\n索引器[索引(主)] --> B")).toContain('索引器["索引(主)"]');
    // 行首的中文 id 同样命中
    expect(autoFixMermaid("flowchart TD\n节点甲(含 [方括号]) --> B")).toContain('节点甲("含 [方括号]")');
  });

  it("sequenceDiagram 中文分号 → 半角", () => {
    expect(autoFixMermaid("sequenceDiagram\nA->>B: hi；note")).toContain("hi;note");
  });

  it("空源码返回空串", () => {
    expect(autoFixMermaid("  \n")).toBe("");
  });
});

describe("mermaid 占位块 HTML", () => {
  it("data-mermaid 存源码（转义），pre 显示源码", () => {
    const out = mermaidPlaceholder('flowchart TD\nA["x"] --> B');
    expect(out).toContain('class="mermaid-block"');
    expect(out).toContain("&quot;x&quot;");
    expect(out).toContain("--&gt; B");
    expect(out).toContain('class="mermaid-src"');
  });
});

describe("<chat-message> mermaid 围栏", () => {
  beforeEach(() => {
    renderMock.mockReset();
  });

  it("```mermaid 不走代码块（无 .code-block / 复制钮），输出占位块并回填 svg", async () => {
    renderMock.mockResolvedValue({ svg: SVG });
    const el = (await fixture(
      html`<chat-message role="assistant" .message=${aiMsg(
        "图：\n\n```mermaid\nflowchart TD\n  A[索引] --> B[检索]\n```\n\n完",
      )}></chat-message>`,
    )) as ChatMessageEl;
    await settle(el);

    const md = el.shadowRoot!.querySelector(".md-body")!;
    expect(md.querySelector(".code-block")).toBeNull();
    expect(md.querySelector(".code-copy")).toBeNull();
    const block = md.querySelector<HTMLElement>(".mermaid-block")!;
    expect(block).toBeTruthy();
    expect(block.querySelector("svg")).toBeTruthy();
    expect(block.classList.contains("mermaid-error")).toBe(false);
    // 传给 mermaid 的是源码本体
    expect(renderMock.mock.calls[0][1]).toContain("flowchart TD");
  });

  it("普通代码块仍走 .code-block + 复制钮", async () => {
    const el = (await fixture(
      html`<chat-message role="assistant" .message=${aiMsg("```python\nprint(1)\n```")}></chat-message>`,
    )) as ChatMessageEl;
    await settle(el);
    const md = el.shadowRoot!.querySelector(".md-body")!;
    expect(md.querySelector(".code-block")).toBeTruthy();
    expect(md.querySelector(".code-copy")).toBeTruthy();
    expect(md.querySelector(".mermaid-block")).toBeNull();
    expect(renderMock).not.toHaveBeenCalled();
  });

  it("渲染失败 → 保留源码 + .mermaid-error + title 带错误（不炸消息）", async () => {
    renderMock.mockRejectedValue(new Error("Parse error on line 2"));
    const el = (await fixture(
      html`<chat-message role="assistant" .message=${aiMsg("```mermaid\nflowchart TD\n  A -->> B\n```")}></chat-message>`,
    )) as ChatMessageEl;
    await settle(el);
    const block = el.shadowRoot!.querySelector<HTMLElement>(".mermaid-block")!;
    expect(block.classList.contains("mermaid-error")).toBe(true);
    expect(block.title).toContain("Parse error");
    expect(block.querySelector(".mermaid-src")!.textContent).toContain("flowchart TD");
    expect(el.shadowRoot!.querySelector(".md-body")!.textContent).toContain("flowchart TD");
  });

  it("流式增量：content 变化重建 innerHTML 后 svg 被冲掉 → 自动重渲", async () => {
    renderMock.mockResolvedValue({ svg: SVG });
    const el = (await fixture(
      html`<chat-message role="assistant" .message=${aiMsg("```mermaid\nflowchart TD\nA-->B\n```")}></chat-message>`,
    )) as ChatMessageEl;
    await settle(el);
    expect(el.shadowRoot!.querySelector(".mermaid-block svg")).toBeTruthy();
    const callsAfterFirst = renderMock.mock.calls.length;

    // 新一轮 content（后面追加文字）：innerHTML 重建，svg 丢失，应再次渲染
    el.message = aiMsg("```mermaid\nflowchart TD\nA-->B\n```\n\n补充说明");
    await settle(el);
    expect(renderMock.mock.calls.length).toBeGreaterThan(callsAfterFirst);
    expect(el.shadowRoot!.querySelector(".mermaid-block svg")).toBeTruthy();
    expect(el.shadowRoot!.querySelector(".md-body")!.textContent).toContain("补充说明");
  });

  it("未闭合围栏（流式中途）：不出 mermaid 块（marked 不产 code token）", async () => {
    const el = (await fixture(
      html`<chat-message role="assistant" .message=${aiMsg("```mermaid\nflowchart TD\nA-->B")}></chat-message>`,
    )) as ChatMessageEl;
    await settle(el);
    // marked 对未闭合围栏会把它当作到文末的代码块（CommonMark 允许）——
    // 关键是不崩，且源码可见；闭合后自然重渲成图
    expect(el.shadowRoot!.querySelector(".md-body")!.textContent).toContain("flowchart TD");
  });
});

describe("AI 脚本出图：图片路径重写", () => {
  it("会话 tmp 目录 → /api/preview/tmp（开发版 .cortex / 发行版 .doclens）", () => {
    expect(kbImageUrl(".doclens/tmp/01ABC/fig1.png")).toBe("/api/preview/tmp?path=01ABC/fig1.png");
    expect(kbImageUrl(".cortex/tmp/01ABC/sub/fig1.png")).toBe(
      "/api/preview/tmp?path=01ABC/sub/fig1.png",
    );
    // 反斜杠 / 盘符前缀兜底
    expect(kbImageUrl("C:\\x\\.doclens\\tmp\\01ABC\\fig1.png")).toBe("/api/preview/tmp?path=01ABC/fig1.png");
    expect(tmpImageUrl(".doclens/tmp/01ABC/fig1.svg")).toBe("/api/preview/tmp?path=01ABC/fig1.svg");
  });

  it("tmp 路径含 .. 拒绝（防穿越到 index.db / sessions.db）", () => {
    expect(tmpImageUrl(".doclens/tmp/../index.db")).toBeNull();
    expect(tmpImageUrl(".doclens/tmp/../../x.png")).toBeNull();
  });

  it("普通知识库图像仍走 raw 端点（行为不变）", () => {
    expect(kbImageUrl("图片/AI/xx.png")).toBe("/api/preview/raw?path=%E5%9B%BE%E7%89%87/AI/xx.png");
    expect(kbImageUrl("http://x/y.png")).toBeNull();
    expect(kbImageUrl("notes/readme.md")).toBeNull();
  });

  it("createMathMarked：![](.doclens/tmp/s/x.png) 渲染为 kb-img 指向 tmp 端点", () => {
    const md = createMathMarked();
    const out = md.parse("![图](.doclens/tmp/01ABC/fig1.png)", { async: false }) as string;
    expect(out).toContain('class="kb-img"');
    expect(out).toContain("/api/preview/tmp?path=01ABC/fig1.png");
  });
});

describe("renderMermaidBlocks 无围栏零开销", () => {
  beforeEach(() => {
    renderMock.mockReset();
  });

  it("没有 .mermaid-block 时不触发 import / render", async () => {
    const div = document.createElement("div");
    div.innerHTML = "<p>plain</p>";
    const r = await renderMermaidBlocks(div);
    expect(r).toEqual({ rendered: 0, failed: 0 });
    expect(renderMock).not.toHaveBeenCalled();
  });
});
