/** 数字员工管理区块（2026-12-14 重做）：六个运行参数行内编辑 + 免检开关（2026-12-15）、新增（从预置）、真删除。
 *
 * 守三条契约：① 没有启用/停用 toggle（enabled 已取消）；② 只暴露六个运行参数与免检开关，
 * 其余属性（prompt / tools_allow / skills_allow …）不渲染；③ 预置对话框里单实例已入库置灰、
 * 工蜂可反复新增并显示将得到的名字。
 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import { fixture, html, elementUpdated } from "@open-wc/testing";

import "../src/components/employees-section";
import type { EmployeesSection } from "../src/components/employees-section";
import type { Employee, EmployeePreset } from "../src/api/employees";

const emp = (over: Partial<Employee> = {}): Employee => ({
  id: "e1", name: "研究员", description: "查资料做调研", work_mode: "work_first",
  review_scope: null, workdir_write: false, unconditional_pass: false, prompt: "私有提示词",
  tools_allow: ["read_file"], tools_deny: [], skills_allow: ["research-report"],
  review_skill: "review-research", model_preset_id: "p-glm", review_model_presets: ["p-mm", "p-ds"],
  thinking_depth: "low", artifact_root: "员工产物/researcher", template_path: null,
  review_criteria: "私有标准", score_threshold: 90, max_iterations: 5, token_budget: 6_000_000,
  max_tool_rounds: 28, review_tool_rounds: 7, created_at: "t", updated_at: "t",
  model_missing: false, review_model_missing: false, skills_missing: [], running: null,
  ...over,
});

const listEmployees = vi.fn();
const listEmployeePresets = vi.fn();
const updateEmployee = vi.fn();
const deleteEmployee = vi.fn();
const createFromPreset = vi.fn();

vi.mock("../src/api/employees", () => ({
  listEmployees: (...a: unknown[]) => listEmployees(...a),
  listEmployeePresets: (...a: unknown[]) => listEmployeePresets(...a),
  updateEmployee: (...a: unknown[]) => updateEmployee(...a),
  deleteEmployee: (...a: unknown[]) => deleteEmployee(...a),
  createFromPreset: (...a: unknown[]) => createFromPreset(...a),
}));
vi.mock("../src/api/presets", () => ({
  listPresets: vi.fn().mockResolvedValue([
    { id: "p-glm", name: "GLM-5.4-pro" }, { id: "p-mm", name: "MiniMax-M3" },
  ]),
}));

const presets: EmployeePreset[] = [
  { preset: "researcher", name: "研究员", description: "调研", work_mode: "work_first",
    multi_instance: false, installed: true, installed_as: ["研究员"], next_name: "研究员", skills: ["research-report"] },
  { preset: "worker-bee", name: "工蜂", description: "通用执行者", work_mode: "work_first",
    multi_instance: true, installed: false, installed_as: ["工蜂-1", "工蜂-3"], next_name: "工蜂-4", skills: ["general-work", "review-general"] },
];

describe("<employees-section> · 列表与编辑", () => {
  let el: EmployeesSection;
  beforeEach(async () => {
    vi.clearAllMocks();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ status: 204, ok: true }));
    listEmployees.mockResolvedValue([emp()]);
    listEmployeePresets.mockResolvedValue(presets);
    el = await fixture<EmployeesSection>(html`<employees-section></employees-section>`);
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
  });

  /** 只查按钮文本——shadowRoot.textContent 会把 <style> 里的 CSS 注释也带进来。 */
  function buttons(el: EmployeesSection): HTMLButtonElement[] {
    return [...el.shadowRoot!.querySelectorAll("button")];
  }
  /** 只取内容容器（非 <style>）的文本：ShadowRoot 不能 cloneNode，改为按容器聚合。 */
  function visibleText(el: EmployeesSection): string {
    const parts: string[] = [];
    el.shadowRoot!.querySelectorAll(".toolbar, .emp-row, .emp-body, .msg, .load-error, c-dialog").forEach((n) => parts.push(n.textContent ?? ""));
    return parts.join("\n");
  }

  it("没有启用/停用 toggle；顶栏有新增按钮；展开后有删除按钮", async () => {
    // 收起时没有任何 checkbox（展开后才有「免检通过」一个开关，且不是启用/停用）
    expect(el.shadowRoot!.querySelectorAll("input[type=checkbox]")).toHaveLength(0);
    expect(buttons(el).some((b) => b.textContent?.includes("新增员工"))).toBe(true);
    expect(buttons(el).some((b) => b.textContent?.trim() === "删除")).toBe(false);   // 收起时没有
    (el.shadowRoot!.querySelector(".emp-head") as HTMLElement).click();
    await elementUpdated(el);
    expect(buttons(el).some((b) => b.textContent?.trim() === "删除")).toBe(true);
    expect(visibleText(el)).not.toContain("停用");
    expect(el.shadowRoot!.querySelectorAll("input[type=checkbox]")).toHaveLength(1);
    expect(el.shadowRoot!.querySelector(".field-wide .toggle input[type=checkbox]")).not.toBeNull();
  });

  it("收起时只显示名字与描述；不泄露提示词、工具白名单、评审标准", () => {
    const text = visibleText(el);
    expect(text).toContain("研究员");
    expect(text).not.toContain("私有提示词");
    expect(text).not.toContain("read_file");
    expect(text).not.toContain("私有标准");
  });

  it("展开后恰好是六个运行参数 + 免检开关，没有其他字段", async () => {
    const head = el.shadowRoot!.querySelector(".emp-head") as HTMLElement;
    head.click();
    await elementUpdated(el);
    const labels = [...el.shadowRoot!.querySelectorAll(".field-label")].map((n) => n.textContent?.trim());
    expect(labels).toEqual(["工作模型", "评审模型", "思考深度", "分数阈值（0–100）", "消耗预算（token / 派活，0 = 不限）", "最大迭代数（轮）", "免检通过"]);
    // 评审模型单选：选中数组第一个，并提示还有顺延候选
    const selects = el.shadowRoot!.querySelectorAll("select");
    expect((selects[1] as HTMLSelectElement).value).toBe("p-mm");
    expect(visibleText(el)).toContain("另有 1 个顺延候选");
    // 免检开关：不带说明小字（用户要求配置页少注释），语义只在 title 里
    const toggle = el.shadowRoot!.querySelector(".field-wide .toggle input[type=checkbox]") as HTMLInputElement;
    expect(toggle.checked).toBe(false);
    expect(el.shadowRoot!.querySelector(".field-wide .field-hint")).toBeNull();
    expect((toggle.closest(".toggle") as HTMLElement).title).toContain("低于阈值返工");
  });

  it("免检开关：打开后草稿变脏、保存 PUT unconditional_pass=true", async () => {
    updateEmployee.mockResolvedValue(emp({ unconditional_pass: true }));
    (el.shadowRoot!.querySelector(".emp-head") as HTMLElement).click();
    await elementUpdated(el);
    const toggle = el.shadowRoot!.querySelector(".field-wide .toggle input[type=checkbox]") as HTMLInputElement;
    toggle.checked = true;
    toggle.dispatchEvent(new Event("change", { bubbles: true }));
    await elementUpdated(el);
    expect((toggle.closest(".toggle") as HTMLElement).title).toContain("不做门槛");
    const save = buttons(el).find((b) => b.textContent?.trim() === "保存")!;
    expect(save).toBeTruthy();
    save.click();
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    expect(updateEmployee).toHaveBeenCalledTimes(1);
    const [, patch] = updateEmployee.mock.calls[0] as [string, Record<string, unknown>];
    expect(patch.unconditional_pass).toBe(true);
    expect(el.shadowRoot!.textContent).toContain("免检通过");
  });

  it("免检开关：员工已免检时开关初始为开，收起态显示「免检通过」徽标", async () => {
    listEmployees.mockResolvedValue([emp({ unconditional_pass: true })]);
    const el2 = await fixture<EmployeesSection>(html`<employees-section></employees-section>`);
    await elementUpdated(el2);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el2);
    const badge = el2.shadowRoot!.querySelector(".emp-name .mode-badge[title*='不返工']");
    expect(badge).not.toBeNull();
    expect(badge!.textContent?.trim()).toBe("免检通过");
    (el2.shadowRoot!.querySelector(".emp-head") as HTMLElement).click();
    await elementUpdated(el2);
    const toggle = el2.shadowRoot!.querySelector(".field-wide .toggle input[type=checkbox]") as HTMLInputElement;
    expect(toggle.checked).toBe(true);
  });

  it("改动后出现保存/放弃；保存只 PUT 运行参数，评审数组保留第 2 个起的元素", async () => {
    updateEmployee.mockResolvedValue(emp({ score_threshold: 70 }));
    (el.shadowRoot!.querySelector(".emp-head") as HTMLElement).click();
    await elementUpdated(el);
    expect(buttons(el).some((b) => b.textContent?.trim() === "保存")).toBe(false);   // 未改动
    const input = el.shadowRoot!.querySelectorAll("input[type=number]")[0] as HTMLInputElement;
    input.value = "70";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await elementUpdated(el);
    const save = buttons(el).find((b) => b.textContent?.trim() === "保存")!;
    save.click();
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    expect(updateEmployee).toHaveBeenCalledTimes(1);
    const [id, patch] = updateEmployee.mock.calls[0] as [string, Record<string, unknown>];
    expect(id).toBe("e1");
    expect(Object.keys(patch).sort()).toEqual(["max_iterations", "model_preset_id", "review_model_presets", "score_threshold", "thinking_depth", "token_budget", "unconditional_pass"]);
    expect(patch.score_threshold).toBe(70);
    expect(patch.unconditional_pass).toBe(false);
    expect(patch.review_model_presets).toEqual(["p-mm", "p-ds"]);   // 没截断
    expect("prompt" in patch).toBe(false);
  });
});

describe("<employees-section> · 新增与删除", () => {
  let el: EmployeesSection;
  beforeEach(async () => {
    vi.clearAllMocks();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ status: 204, ok: true }));
    listEmployees.mockResolvedValue([emp()]);
    listEmployeePresets.mockResolvedValue(presets);
    el = await fixture<EmployeesSection>(html`<employees-section></employees-section>`);
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
  });

  it("预置对话框：单实例已入库置灰；工蜂可加并显示将得到 工蜂-4；说明技能不复制", async () => {
    const add = [...el.shadowRoot!.querySelectorAll("button")].find((b) => b.textContent?.includes("新增员工"))!;
    add.click();
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    const rows = [...el.shadowRoot!.querySelectorAll(".preset-row")];
    expect(rows).toHaveLength(2);
    const researcherBtn = rows[0].querySelector("button") as HTMLButtonElement;
    const beeBtn = rows[1].querySelector("button") as HTMLButtonElement;
    expect(researcherBtn.disabled).toBe(true);
    expect(researcherBtn.textContent?.trim()).toBe("已在册");
    expect(beeBtn.disabled).toBe(false);
    expect(rows[1].textContent).toContain("工蜂-4");
    expect(rows[1].textContent).toContain("已有 2 只");
    expect(el.shadowRoot!.textContent).toContain("不复制");
  });

  it("点工蜂的新增 → POST 预置接口；对话框保持打开（多实例可连加）", async () => {
    createFromPreset.mockResolvedValue(emp({ id: "bee4", name: "工蜂-4", workdir_write: true, unconditional_pass: true }));
    listEmployeePresets.mockResolvedValue(presets);
    const add = [...el.shadowRoot!.querySelectorAll("button")].find((b) => b.textContent?.includes("新增员工"))!;
    add.click();
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    const beeBtn = [...el.shadowRoot!.querySelectorAll(".preset-row")][1].querySelector("button") as HTMLButtonElement;
    beeBtn.click();
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    expect(createFromPreset).toHaveBeenCalledWith("worker-bee");
    expect(el.shadowRoot!.querySelectorAll(".emp-row")).toHaveLength(2);
    expect(el.shadowRoot!.textContent).toContain("工蜂-4");
    expect(el.shadowRoot!.querySelector("c-dialog[open]")).not.toBeNull();
  });

  it("删除：确认后 DELETE；取消则不发请求", async () => {
    deleteEmployee.mockResolvedValue(undefined);
    (el.shadowRoot!.querySelector(".emp-head") as HTMLElement).click();
    await elementUpdated(el);
    // 行内的「删除」按钮（展开后在 .emp-actions 里）打开确认框
    const openConfirm = () => {
      const b = el.shadowRoot!.querySelector(".emp-actions button.danger") as HTMLButtonElement;
      b.click();
    };
    const dialogButtons = () => [...el.shadowRoot!.querySelectorAll("c-dialog button")] as HTMLButtonElement[];
    openConfirm();
    await elementUpdated(el);
    expect(el.shadowRoot!.querySelector("c-dialog[open]")).not.toBeNull();
    dialogButtons().find((b) => b.textContent?.trim() === "取消")!.click();
    await elementUpdated(el);
    expect(deleteEmployee).not.toHaveBeenCalled();
    expect(el.shadowRoot!.querySelector("c-dialog[open]")).toBeNull();
    openConfirm();
    await elementUpdated(el);
    dialogButtons().find((b) => b.textContent?.trim() === "删除")!.click();
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    expect(deleteEmployee).toHaveBeenCalledWith("e1");
    expect(el.shadowRoot!.querySelectorAll(".emp-row")).toHaveLength(0);
  });
});
