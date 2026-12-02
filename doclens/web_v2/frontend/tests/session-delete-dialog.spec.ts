import { describe, it, expect } from "vitest";
import { fixture, html, elementUpdated } from "@open-wc/testing";

import "../src/components/session-delete-dialog";
import type { SessionDeleteDialog } from "../src/components/session-delete-dialog";

/** 会话删除确认框（2026-12-02）：危险语义、chat/search 文案分支、
 *  提交中禁用与错误回填（submitting/errorMessage 由宿主回传，AP-36）。 */

function btn(el: SessionDeleteDialog, label: string): HTMLButtonElement {
  return Array.from(el.shadowRoot?.querySelectorAll("button") ?? [])
    .find((b) => (b.textContent ?? "").includes(label)) as HTMLButtonElement;
}

describe("<session-delete-dialog>", () => {
  it("chat：展示标题与消息数，主按钮为 danger，确认冒泡 session-delete-confirm", async () => {
    const el = await fixture<SessionDeleteDialog>(html`
      <session-delete-dialog sessionTitle="季度报告分析" .messageCount=${12}></session-delete-dialog>`);
    const text = el.shadowRoot?.textContent ?? "";
    expect(text).toContain("删除会话");
    expect(text).toContain("季度报告分析");
    expect(text).toContain("12 条消息");
    expect(text).toContain("不可撤销");

    const primary = btn(el, "删除");
    expect(primary.classList.contains("danger")).toBe(true);
    let fired = false;
    el.addEventListener("session-delete-confirm", () => { fired = true; });
    primary.click();
    await elementUpdated(el);
    expect(fired).toBe(true);
  });

  it("search：不显示消息数", async () => {
    const el = await fixture<SessionDeleteDialog>(html`
      <session-delete-dialog sessionTitle="关键词" .sessionType=${"search"}></session-delete-dialog>`);
    const text = el.shadowRoot?.textContent ?? "";
    expect(text).toContain("搜索历史");
    expect(text).not.toContain("条消息");
  });

  it("submitting：主按钮禁用且不派发；errorMessage 回填显示", async () => {
    const el = await fixture<SessionDeleteDialog>(html`
      <session-delete-dialog sessionTitle="x" .submitting=${true} errorMessage="会话不存在"></session-delete-dialog>`);
    const primary = btn(el, "删除");
    expect(primary.disabled).toBe(true);
    expect(primary.textContent).toContain("删除中");
    expect(el.shadowRoot?.querySelector(".error")?.textContent).toContain("会话不存在");
    let fired = false;
    el.addEventListener("session-delete-confirm", () => { fired = true; });
    primary.click();
    await elementUpdated(el);
    expect(fired).toBe(false);
  });

  it("取消：冒泡 cancel", async () => {
    const el = await fixture<SessionDeleteDialog>(html`
      <session-delete-dialog sessionTitle="x"></session-delete-dialog>`);
    let cancelled = false;
    el.addEventListener("cancel", () => { cancelled = true; });
    btn(el, "取消").click();
    await elementUpdated(el);
    expect(cancelled).toBe(true);
  });
});
