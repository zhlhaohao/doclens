import { describe, it, expect } from "vitest";
import {
  SETTINGS_FIELDS,
  SETTINGS_TABS,
  SETTINGS_TAB_LABELS,
  IMPLICIT_DEFAULTS,
} from "../src/views/settings-fields";

describe("SETTINGS_FIELDS", () => {
  it("has exactly 19 fields (network + 百度天气 AK + 即梦文生图×4 + 图像自动旋转 + 提问方式 + 外部访问门禁 + 思考深度 + 工作目录覆盖 + shell 超时/轮数/trace/记忆；模型/搜索参数/兜底清单由预设区块接管，兜底预检阈值不进界面)", () => {
    expect(SETTINGS_FIELDS).toHaveLength(19);
  });

  it("every field has a unique envVar", () => {
    const envVars = SETTINGS_FIELDS.map((f) => f.envVar);
    expect(new Set(envVars).size).toBe(envVars.length);
  });

  it("every field has tab/envVar/label/component", () => {
    for (const f of SETTINGS_FIELDS) {
      expect(f.tab).toBeTruthy();
      expect(f.envVar).toMatch(/^[A-Z][A-Z0-9_]*$/);
      expect(f.label).toBeTruthy();
      expect(["text", "number", "select", "password", "slider", "switch", "toggle"]).toContain(f.component);
    }
  });

  it("select fields have at least 2 options", () => {
    for (const f of SETTINGS_FIELDS) {
      if (f.component === "select") {
        expect(f.options?.length ?? 0).toBeGreaterThanOrEqual(2);
      }
    }
  });

  it("number/slider fields have min < max", () => {
    for (const f of SETTINGS_FIELDS) {
      if (f.component === "number" || f.component === "slider") {
        expect(typeof f.min).toBe("number");
        expect(typeof f.max).toBe("number");
        expect(f.min!).toBeLessThan(f.max!);
      }
    }
  });

  it("7 tabs are exposed in SETTINGS_TABS in display order", () => {
    expect(SETTINGS_TABS).toEqual(["ai", "search", "network", "mcp", "skills", "employees", "misc"]);
  });

  it("AI tab has 百度天气 AK + 即梦文生图×4 + 图像自动旋转 + 提问方式 + 外部访问门禁 + 思考深度 字段 (模型配置/兜底清单由预设区块接管；兜底预检阈值不进界面)", () => {
    const ai = SETTINGS_FIELDS.filter((f) => f.tab === "ai");
    expect(ai.map((f) => f.envVar)).toEqual([
      "BAIDU_WEATHER_AK",
      "JIMENG_API_KEY",
      "JIMENG_MODEL",
      "JIMENG_ACCESS_KEY",
      "JIMENG_SECRET_KEY",
      "VISION_AUTO_ROTATE",
      "PLANIFY_ASK_MODE",
      "PLANIFY_OUTSIDE_WORKDIR",
      "PLANIFY_THINKING_DEPTH",
    ]);
    // 兜底预检阈值不提供界面入口，也不进隐式默认镜像
    expect(SETTINGS_FIELDS.some((f) => f.envVar.startsWith("CORTEX_FALLBACK_"))).toBe(false);
    expect(Object.keys(IMPLICIT_DEFAULTS).some((k) => k.startsWith("CORTEX_FALLBACK_"))).toBe(false);
  });

  it("search tab has no SETTINGS_FIELDS (由 <search-presets-section> 接管)", () => {
    const search = SETTINGS_FIELDS.filter((f) => f.tab === "search");
    expect(search).toHaveLength(0);
  });

  it("misc tab has AI 工具（shell 超时 + 轮数 + 注入回执 + trace）与长期记忆字段 (1–3600 校验在后端)", () => {
    const misc = SETTINGS_FIELDS.filter((f) => f.tab === "misc");
    expect(misc.map((f) => f.envVar)).toEqual([
      "PLANIFY_SHELL_TIMEOUT",
      "PLANIFY_MAX_TOOL_ROUNDS",
      "PLANIFY_MAX_SUBAGENT_ROUNDS",
      "PLANIFY_INJECTION_ACK",
      "PLANIFY_LLM_TRACE",
      "CORTEX_MEMORY_DISABLE",
    ]);
    const f = misc[0];
    expect(f.component).toBe("slider");
    expect(f.min).toBeLessThan(f.max!);
    // 注入回执开关（2026-10-25 单参数化）：switch + live 热生效
    const ack = misc.find((x) => x.envVar === "PLANIFY_INJECTION_ACK")!;
    expect(ack.component).toBe("switch");
    expect(ack.effect).toBe("live");
  });

  it("SETTINGS_TAB_LABELS maps each tab to a Chinese label", () => {
    expect(SETTINGS_TAB_LABELS.ai).toBe("模型");
    expect(SETTINGS_TAB_LABELS.search).toBe("搜索");
  });
});
