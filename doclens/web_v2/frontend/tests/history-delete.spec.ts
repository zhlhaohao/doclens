import { describe, it, expect, vi } from "vitest";
import { fixture } from "@open-wc/testing";
import { html } from "lit";
import type { Session } from "../src/state/types";
import "../src/components/history-list";
import "../src/components/history-item";

function sess(id: string, title: string, starred = false): Session {
  return {
    id, type: "chat", title, preview: "",
    updated_at: "2026-12-02T10:00:00Z", message_count: 3, starred,
  } as Session;
}

/** 历史列表单条删除入口（2026-12-02）：行内 trash 钮顶替已移除的复制
 *  标题钮；加星行禁用；点击冒泡 delete 且不触发行选中。 */
describe("history-item 删除按钮", () => {
  it("不再渲染复制标题钮，渲染删除钮", async () => {
    const list = await fixture(
      html`<history-list .sessions=${[sess("s1", "第一条")]}></history-list>`
    );
    await (list as any).updateComplete;
    const item = list.shadowRoot!.querySelector("history-item")!;
    expect(item.shadowRoot!.querySelector("button.copy-btn")).toBeNull();
    expect(item.shadowRoot!.querySelector("button.delete-btn")).not.toBeNull();
  });

  it("点击删除：冒泡 delete {session}，不冒泡 select", async () => {
    const onDelete = vi.fn();
    const onSelect = vi.fn();
    const list = await fixture(
      html`<history-list .sessions=${[sess("s1", "第一条")]}
        @delete=${onDelete} @select=${onSelect}></history-list>`
    );
    await (list as any).updateComplete;
    const item = list.shadowRoot!.querySelector("history-item")!;
    item.shadowRoot!.querySelector("button.delete-btn")!
      .dispatchEvent(new MouseEvent("click", { bubbles: true, composed: true }));
    expect(onDelete).toHaveBeenCalledTimes(1);
    expect(onDelete.mock.calls[0][0].detail.session.id).toBe("s1");
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("加星行：删除钮禁用 + title 说明受保护；click 不冒泡 delete", async () => {
    const onDelete = vi.fn();
    const list = await fixture(
      html`<history-list .sessions=${[sess("s1", "第一条", true)]}
        @delete=${onDelete}></history-list>`
    );
    await (list as any).updateComplete;
    const btn = list.shadowRoot!.querySelector("history-item")!
      .shadowRoot!.querySelector<HTMLButtonElement>("button.delete-btn")!;
    expect(btn.disabled).toBe(true);
    expect(btn.title).toContain("加星");
    btn.dispatchEvent(new MouseEvent("click", { bubbles: true, composed: true }));
    expect(onDelete).not.toHaveBeenCalled();
  });

  it("search 类型会话同样渲染删除钮（两个列表共用组件）", async () => {
    const s = { ...sess("s1", "关键词"), type: "search" } as Session;
    const list = await fixture(html`<history-list .sessions=${[s]}></history-list>`);
    await (list as any).updateComplete;
    const item = list.shadowRoot!.querySelector("history-item")!;
    expect(item.shadowRoot!.querySelector("button.delete-btn")).not.toBeNull();
  });
});
