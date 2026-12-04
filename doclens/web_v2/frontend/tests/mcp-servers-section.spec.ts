import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { fixture, html, elementUpdated } from "@open-wc/testing";

import "../src/components/mcp-servers-section";
import type { McpServersSection } from "../src/components/mcp-servers-section";
import * as mcpApi from "../src/api/mcp";

vi.mock("../src/api/mcp", () => ({
  createMcpServer: vi.fn(),
  deleteMcpServer: vi.fn(),
  listBuiltinMcp: vi.fn(),
  listMcpServerTools: vi.fn(),
  listMcpServers: vi.fn(),
  reconnectMcpServer: vi.fn(),
  setBuiltinMcpEnabled: vi.fn(),
  setMcpServerEnabled: vi.fn(),
  updateMcpServer: vi.fn(),
  McpApiError: class extends Error {},
}));

const listMock = mcpApi.listMcpServers as ReturnType<typeof vi.fn>;
const builtinMock = mcpApi.listBuiltinMcp as ReturnType<typeof vi.fn>;
const setBuiltinMock = mcpApi.setBuiltinMcpEnabled as ReturnType<typeof vi.fn>;

const BUILTIN_ALL_ON = {
  disabled_key: "CORTEX_DISABLED_BUILTIN_MCP",
  servers: [
    { name: "arxiv", available: true, enabled: true, label: "arXiv 论文搜索 / 下载", requires: "" },
    { name: "jimeng", available: false, enabled: false, label: "即梦文生图", requires: "JIMENG_API_KEY" },
  ],
};

async function mount(servers: unknown[] = [], builtin = BUILTIN_ALL_ON) {
  listMock.mockResolvedValue(servers);
  builtinMock.mockResolvedValue(builtin);
  const el = await fixture<McpServersSection>(html`<mcp-servers-section></mcp-servers-section>`);
  await vi.waitFor(() => expect((el as any)._loading).toBe(false));
  await elementUpdated(el);
  return el;
}

function rows(el: McpServersSection) {
  return Array.from(el.shadowRoot?.querySelectorAll(".builtin-row") ?? []);
}

beforeEach(() => vi.clearAllMocks());
afterEach(() => vi.restoreAllMocks());

describe("<mcp-servers-section> 内置 MCP 区块", () => {
  it("渲染内置区块：名称 + 标签，置顶在外部列表前", async () => {
    const el = await mount();
    const group = el.shadowRoot!.querySelector(".builtin-group")!;
    expect(group).toBeTruthy();
    const names = rows(el).map((r) => r.querySelector(".builtin-name")!.textContent!.trim());
    expect(names[0]).toBe("arxiv");
    expect(names[1]).toContain("jimeng");
    expect(rows(el)[0].querySelector(".builtin-meta")!.textContent).toContain("arXiv");
  });

  it("未配 key 的项：unavailable 样式 + 「未配置」徽章 + 开关未勾", async () => {
    const el = await mount();
    const jimeng = rows(el)[1];
    expect(jimeng.classList.contains("unavailable")).toBe(true);
    expect(jimeng.textContent).toContain("未配置 JIMENG_API_KEY");
    expect((jimeng.querySelector("input") as HTMLInputElement).checked).toBe(false);
    expect((rows(el)[0].querySelector("input") as HTMLInputElement).checked).toBe(true);
  });

  it("点开关调 setBuiltinMcpEnabled 并用返回回填", async () => {
    const after = {
      disabled_key: "CORTEX_DISABLED_BUILTIN_MCP",
      servers: [
        { ...BUILTIN_ALL_ON.servers[0], enabled: false },
        BUILTIN_ALL_ON.servers[1],
      ],
    };
    setBuiltinMock.mockResolvedValue(after);
    const el = await mount();
    const input = rows(el)[0].querySelector("input") as HTMLInputElement;
    input.checked = false;
    input.dispatchEvent(new Event("change"));
    await vi.waitFor(() => expect(setBuiltinMock).toHaveBeenCalledWith("arxiv", false));
    await vi.waitFor(() =>
      expect((el as any)._builtin[0].enabled).toBe(false));
    expect(el.shadowRoot!.textContent).toContain("已停用内置「arxiv」");
  });

  it("内置列表加载失败不影响外部列表渲染", async () => {
    builtinMock.mockRejectedValue(new Error("boom"));
    listMock.mockResolvedValue([
      { id: "x", name: "ctx", transport: "http", enabled: true, command: "", args: [], env: {},
        cwd: "", url: "https://x", headers: {}, timeout: 30, notes: "",
        runtime: { server_id: "x", status: "ok", tool_count: 1, error: null } },
    ]);
    const el = await fixture<McpServersSection>(html`<mcp-servers-section></mcp-servers-section>`);
    await vi.waitFor(() => expect((el as any)._loading).toBe(false));
    expect(el.shadowRoot!.querySelector(".builtin-group")).toBeNull();
    expect(el.shadowRoot!.querySelector(".server-row")).toBeTruthy();
  });

  it("两边都空时显示「暂无服务器」", async () => {
    const el = await mount([], { disabled_key: "x", servers: [] });
    expect(el.shadowRoot!.textContent).toContain("暂无服务器");
  });

  it("只有内置项时不显示「暂无服务器」", async () => {
    const el = await mount([], BUILTIN_ALL_ON);
    expect(el.shadowRoot!.textContent).not.toContain("暂无服务器");
    expect(rows(el).length).toBe(2);
  });
});
