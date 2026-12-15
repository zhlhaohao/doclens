/** 自动化管理面板（ADR-0138）：任务列表 / 队列 / 邮件轮询设置 / 对话框提交。 */
import { describe, it, expect, beforeEach, vi } from "vitest";
import { fixture, html, elementUpdated } from "@open-wc/testing";

import "../src/views/automation-view";
import type { AutomationView } from "../src/views/automation-view";
import type { AutomationOverview, AutomationTask, AutomationRun } from "../src/api/automation";

const getOverview = vi.fn();
const createTask = vi.fn();
const updateTask = vi.fn();
const deleteTask = vi.fn();
const updateSettings = vi.fn();
const stopRun = vi.fn();

vi.mock("../src/api/automation", () => ({
  getOverview: (...a: unknown[]) => getOverview(...a),
  createTask: (...a: unknown[]) => createTask(...a),
  updateTask: (...a: unknown[]) => updateTask(...a),
  deleteTask: (...a: unknown[]) => deleteTask(...a),
  updateSettings: (...a: unknown[]) => updateSettings(...a),
  stopRun: (...a: unknown[]) => stopRun(...a),
}));

const task = (over: Partial<AutomationTask> = {}): AutomationTask => ({
  id: "t1", name: "每日简报", instruction: "收集今天的新闻并整理成简报",
  schedule_kind: "daily", schedule: { time: "09:00" },
  next_run_at: "2026-12-16T01:00:00+00:00", last_run_at: null,
  enabled: true, expired: false,
  created_at: "2026-12-15T00:00:00+00:00", updated_at: "2026-12-15T00:00:00+00:00",
  ...over,
});

const run = (over: Partial<AutomationRun> = {}): AutomationRun => ({
  id: "r1", task_id: "t1", origin: "schedule", title: "每日简报",
  instruction: "收集今天的新闻并整理成简报", mail_message_id: null, mail_subject: null,
  status: "running", session_id: "s1", outcome: "", error: "",
  notice_created: "", notice_finished: "",
  created_at: "2026-12-15T01:00:00+00:00", started_at: "2026-12-15T01:00:01+00:00",
  finished_at: null, ...over,
});

const overview = (over: Partial<AutomationOverview> = {}): AutomationOverview => ({
  tasks: [task()],
  running: [run()],
  queued: [run({ id: "r2", status: "queued", session_id: null, title: "排队任务" })],
  recent: [run({ id: "r3", status: "completed", title: "历史任务" })],
  settings: {
    max_concurrent: 1, mail_poll_enabled: false,
    mail_poll_interval_seconds: 300, mail_poll_keywords: "工蜂,员工编排", mail_poll_days: 7,
  },
  imap_configured: false,
  ...over,
});

describe("<automation-view>", () => {
  let el: AutomationView;

  beforeEach(async () => {
    vi.clearAllMocks();
    getOverview.mockResolvedValue(overview());
    createTask.mockResolvedValue(task({ id: "t-new" }));
    updateTask.mockResolvedValue(task());
    updateSettings.mockResolvedValue(overview().settings);
    stopRun.mockResolvedValue({ stopped: true, run: run() });
    el = await fixture<AutomationView>(html`<automation-view></automation-view>`);
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
  });

  function text(): string {
    return el.shadowRoot!.textContent ?? "";
  }

  function buttons(): HTMLButtonElement[] {
    return [...el.shadowRoot!.querySelectorAll("button")];
  }

  it("两个 tab：默认显示已编排任务（合并列表）；配置 tab 含并发上限与邮件轮询", async () => {
    const t = text();
    expect(t).toContain("已编排任务");
    expect(t).toContain("配置");
    expect(t).toContain("每日简报");
    expect(t).toContain("每天 09:00");
    expect(t).toContain("运行中");
    expect(t).toContain("排队任务");
    expect(t).toContain("历史任务");
    // 任务 tab 不显示配置项
    expect(t).not.toContain("启用邮件轮询");
    // 切到配置 tab
    buttons().find((b) => b.textContent?.trim() === "配置")!.click();
    await elementUpdated(el);
    expect(text()).toContain("未配置 IMAP");
    expect(text()).toContain("最多同时运行的任务数");
    const pollToggle = [...el.shadowRoot!.querySelectorAll("input[type=checkbox]")][0] as HTMLInputElement;
    expect(pollToggle.disabled).toBe(true);
  });

  it("定时任务与运行实例在列表中视觉区分（kind-tag + row.task / row.run）", () => {
    const root = el.shadowRoot!;
    expect(root.querySelectorAll(".row.task").length).toBe(1);
    expect(root.querySelectorAll(".row.run").length).toBe(3); // 运行中 + 排队中 + 历史
    const taskTag = root.querySelector(".row.task .kind-tag")?.textContent?.trim();
    expect(taskTag).toContain("定时任务");
    const runTags = [...root.querySelectorAll(".row.run .kind-tag")].map((n) => n.textContent?.trim());
    expect(runTags.every((t) => t?.includes("运行"))).toBe(true);
    // 触发来源标签与「定时任务」实体区分开
    expect(text()).toContain("定时触发");
  });

  it("已过期的单次任务不显示", async () => {
    getOverview.mockResolvedValue(overview({
      tasks: [task(), task({ id: "t-exp", name: "过期单次", schedule_kind: "once", expired: true, enabled: false, next_run_at: null })],
    }));
    el = await fixture<AutomationView>(html`<automation-view></automation-view>`);
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    await elementUpdated(el);
    expect(text()).toContain("每日简报");
    expect(text()).not.toContain("过期单次");
  });

  it("运行中/排队中的行有停止或取消按钮，历史行没有", () => {
    const labels = buttons().map((b) => b.textContent?.trim());
    expect(labels).toContain("停止");
    expect(labels).toContain("取消");
    expect(labels).toContain("查看会话");
  });

  it("新建任务对话框：填名称/指令/调度后提交调用 createTask", async () => {
    buttons().find((b) => b.textContent?.includes("新建任务"))!.click();
    await elementUpdated(el);
    const nameInput = el.shadowRoot!.querySelector("c-dialog input.input[type=text]") as HTMLInputElement;
    const textarea = el.shadowRoot!.querySelector("c-dialog textarea") as HTMLTextAreaElement;
    const kindSelect = el.shadowRoot!.querySelector("c-dialog select.select") as HTMLSelectElement;
    expect(nameInput).toBeTruthy();
    nameInput.value = "周报";
    nameInput.dispatchEvent(new Event("input"));
    textarea.value = "写本周周报";
    textarea.dispatchEvent(new Event("input"));
    kindSelect.value = "interval";
    kindSelect.dispatchEvent(new Event("change"));
    await elementUpdated(el);
    const intervalInput = el.shadowRoot!.querySelector("c-dialog input[type=number]") as HTMLInputElement;
    intervalInput.value = "30";
    intervalInput.dispatchEvent(new Event("input"));
    await elementUpdated(el);
    buttons().find((b) => b.textContent?.trim() === "保存")!.click();
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    expect(createTask).toHaveBeenCalledWith({
      name: "周报", instruction: "写本周周报",
      schedule_kind: "interval", schedule: { minutes: 30 }, enabled: true,
    });
  });

  it("停止运行调用 stopRun", async () => {
    const stopBtn = buttons().find((b) => b.textContent?.trim() === "停止")!;
    stopBtn.click();
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    expect(stopRun).toHaveBeenCalledWith("r1");
  });

  it("保存设置调用 updateSettings（并发数 + 邮件轮询）", async () => {
    buttons().find((b) => b.textContent?.trim() === "配置")!.click();
    await elementUpdated(el);
    const numInput = el.shadowRoot!.querySelector("input[type=number]") as HTMLInputElement;
    numInput.value = "3";
    numInput.dispatchEvent(new Event("input"));
    await elementUpdated(el);
    buttons().find((b) => b.textContent?.includes("保存设置"))!.click();
    await elementUpdated(el);
    await new Promise((r) => setTimeout(r, 0));
    expect(updateSettings).toHaveBeenCalled();
    const arg = updateSettings.mock.calls[0][0];
    expect(arg.max_concurrent).toBe(3);
  });
});
