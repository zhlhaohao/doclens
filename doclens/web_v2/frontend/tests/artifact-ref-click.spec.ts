/** 用真实会话的结论正文，验证「参考资料 → 可点击链接 → 正确路径」的完整链路。 */
import { describe, it, expect } from "vitest";
import { fixture } from "@open-wc/testing";
import { html } from "lit";
import "../src/components/chat-message";
import type { ChatMessageEl } from "../src/components/chat-message";

describe("产物结论的参考资料可点击（真机回归）", () => {
  it("修复后：参考资料条目是产物路径，点击发出 reference-click 携带该路径", async () => {
    // 这是 2026-12-11 真机那条结论经 curate_skill_references 修复后的实际输出片段
    const artifact = "员工产物/researcher/20261211-背景：这是竞品分析任务的第二轮「补写与修正」，不是重写。上一轮产物已通过评审（9/竞品分析.md";
    const content = `上一轮「竞品分析」的结论：任务通过（90/90）。

产物：\`C:/…/${artifact}\`。

## 参考资料
1. ${artifact}
`;
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;

    const links = el.shadowRoot!.querySelectorAll(".ref-link");
    expect(links.length).toBe(1);
    expect(links[0].getAttribute("data-path")).toBe(artifact);

    let received: string | undefined;
    el.addEventListener("reference-click", (e: Event) => { received = (e as CustomEvent).detail.path; });
    (links[0] as HTMLAnchorElement).click();
    expect(received).toBe(artifact);
  });
});
