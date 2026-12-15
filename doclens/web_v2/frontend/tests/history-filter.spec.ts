/** 会话历史类别筛选（ADR-0138）：筛选按钮控制是否显示普通会话 / 编排类会话。 */
import { describe, it, expect } from "vitest";
import { fixture, html } from "@open-wc/testing";
import "../src/components/history-list";
import "../src/components/history-item";
import type { HistoryList } from "../src/components/history-list";
import type { Session, SessionFilter } from "../src/state/types";

const mk = (id: string, title: string, orchestration: boolean): Session => ({
  id, type: "chat", title, preview: "",
  updated_at: "2026-12-15T00:00:00Z", message_count: 1,
  orchestration,
});

const sessions = [
  mk("n1", "普通对话一", false),
  mk("o1", "自动编排 · 写诗", true),
  mk("n2", "普通对话二", false),
  mk("o2", "工蜂派活", true),
];

const ALL: SessionFilter = { normal: true, orchestration: true };

async function mount(filter: SessionFilter = ALL, filterable = true): Promise<HistoryList> {
  const el = await fixture<HistoryList>(html`
    <history-list .sessions=${sessions} ?filterable=${filterable}
                  .sessionFilter=${filter}></history-list>
  `);
  await el.updateComplete;
  return el;
}

function titles(el: HistoryList): string[] {
  return [...el.shadowRoot!.querySelectorAll("history-item")].map(
    (i) => (i as unknown as { session: Session }).session.title,
  );
}

describe("<history-list> 会话类别筛选", () => {
  it("默认两类都显示；未开启 filterable 时没有筛选按钮", async () => {
    const el = await mount();
    expect(titles(el)).toEqual(["普通对话一", "自动编排 · 写诗", "普通对话二", "工蜂派活"]);
    expect(el.shadowRoot!.querySelector(".filter-wrap")).toBeTruthy();

    const plain = await mount(ALL, false);
    expect(plain.shadowRoot!.querySelector(".filter-wrap")).toBeNull();
    expect(titles(plain).length).toBe(4);
  });

  it("筛选按钮展开后有两个复选项；点击复选派发 session-filter-change", async () => {
    const el = await mount();
    const btn = el.shadowRoot!.querySelector(".filter-wrap button") as HTMLButtonElement;
    btn.click();
    await el.updateComplete;
    const labels = [...el.shadowRoot!.querySelectorAll(".filter-menu label")].map(
      (n) => n.textContent?.trim(),
    );
    expect(labels).toEqual(["普通会话", "编排类会话"]);

    let detail: SessionFilter | null = null;
    el.addEventListener("session-filter-change", (e) => {
      detail = (e as CustomEvent<{ filter: SessionFilter }>).detail.filter;
    });
    const boxes = [...el.shadowRoot!.querySelectorAll<HTMLInputElement>(".filter-menu input")];
    boxes[0].click();
    await el.updateComplete;
    expect(detail).toEqual({ normal: false, orchestration: true });
  });

  it("只显示编排类会话：普通会话被隐藏", async () => {
    const el = await mount({ normal: false, orchestration: true });
    expect(titles(el)).toEqual(["自动编排 · 写诗", "工蜂派活"]);
  });

  it("只显示普通会话：编排类会话被隐藏", async () => {
    const el = await mount({ normal: true, orchestration: false });
    expect(titles(el)).toEqual(["普通对话一", "普通对话二"]);
  });

  it("两类都关闭：列表空，给出筛选空态文案（不是暂无历史）", async () => {
    const el = await mount({ normal: false, orchestration: false });
    expect(titles(el)).toEqual([]);
    expect(el.shadowRoot!.querySelector(".empty")?.textContent).toContain("没有符合筛选条件的会话");
    // 清空按钮仍按原始会话存在而显示
    expect(el.shadowRoot!.querySelector("button.clear-btn")).toBeTruthy();
  });
});
