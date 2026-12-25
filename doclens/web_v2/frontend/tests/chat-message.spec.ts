import { describe, it, expect, vi } from "vitest";
import { fixture } from "@open-wc/testing";
import { html } from "lit";
import "../src/components/chat-message";
import { ChatMessageEl, _resetJumpPathCacheForTest, formatModelWithThinking } from "../src/components/chat-message";

/** 行内代码跳转钮的存在性校验走 fileExists（GET /files/attrs）；测试里按路径可控：
 *  默认全部「存在」，个别用例覆盖为「不存在」。 */
const fileExists = vi.fn(async (_p: string) => true);
vi.mock("../src/api/files", () => ({
  fileExists: (...a: unknown[]) => fileExists(...a),
}));

/** A 方案（01e38d1）：引用不再是结构化 references 属性，而是后端把工具检索结果
 *  重写进正文「## 参考资料」章节，前端 linkify 该章节的 <li> 为 .ref-link。 */
describe("<chat-message> reference links (## 参考资料 linkify)", () => {
  function refsBody(paths: string[]): string {
    return `回答正文。\n\n## 参考资料\n\n${paths.map((p, i) => `${i + 1}. ${p}`).join("\n")}\n`;
  }

  it("renders one .ref-link per list item under ## 参考资料 with data-path", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: refsBody(["科技/a.md", "科技/b.pdf"]) } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    const links = el.shadowRoot!.querySelectorAll(".ref-link");
    expect(links.length).toBe(2);
    expect(links[0].getAttribute("data-path")).toBe("科技/a.md");
    expect(links[1].getAttribute("data-path")).toBe("科技/b.pdf");
  });

  it("any file extension is clickable (not restricted to .md / dir)", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: refsBody(["report.pdf", "notes.txt", "data.xlsx"]) } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelectorAll(".ref-link").length).toBe(3);
  });

  it("no 参考资料 section → no .ref-link", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: "回答" } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelectorAll(".ref-link").length).toBe(0);
  });

  it("long CJK artifact path with punctuation is linkified intact", async () => {
    /** 数字员工产物路径：目录名含中文标点、长度 40+。后端已把绝对路径转为相对，
     *  前端要原样放进 data-path（不能截断、不能丢中文）。 */
    const rel = "员工产物/researcher/20261211-背景：这是竞品分析任务的第二轮「补写与修正」，不是重写。上一轮产物已通过评审（9/竞品分析.md";
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: refsBody([rel]) } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    const links = el.shadowRoot!.querySelectorAll(".ref-link");
    expect(links.length).toBe(1);
    expect(links[0].getAttribute("data-path")).toBe(rel);
    expect(links[0].textContent?.trim()).toBe(rel);
  });

  it("click .ref-link dispatches reference-click with path (composed)", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: refsBody(["docs/a.md"]) } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    const handler = vi.fn();
    el.addEventListener("reference-click", handler);
    const link = el.shadowRoot!.querySelector(".ref-link") as HTMLElement;
    link.click();
    expect(handler).toHaveBeenCalledTimes(1);
    const ev = handler.mock.calls[0][0] as CustomEvent<{ path: string }>;
    expect(ev.detail.path).toBe("docs/a.md");
    expect(ev.composed).toBe(true);
  });

  it("body text outside ## 参考资料 stays plain (no .ref-link)", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: "见 docs/a.md 与 docs/b.md 的对比。" } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelectorAll(".ref-link").length).toBe(0);
  });

  it("linkified content updates on message change (streaming append)", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: "回答..." } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelectorAll(".ref-link").length).toBe(0);
    el.message = { role: "assistant", content: refsBody(["a.md", "b.md"]) };
    await el.updateComplete;
    expect(el.shadowRoot!.querySelectorAll(".ref-link").length).toBe(2);
  });
});

/** 思考流滑窗（2026-10-05 二修）：可滚动容器 + JS 尾锚（updated 里
 *  scrollTop=scrollHeight）——超高时显示最后两行；不足两行时 scrollTop
 *  赋值无效、内容自然从顶显示。纯 CSS 方案均缺陷：rtl 只锚水平（纵向
 *  裁底冻结头两行）；flex-end 贴底在内容不足两行时把单行压到第二行
 *  位置（首行空置）。 */
describe("<chat-message> thinking stream tail window", () => {
  const css = (): string => String((ChatMessageEl.styles as any).map?.((s: any) => String(s.cssText ?? s)).join("\n")
    ?? String((ChatMessageEl.styles as any).cssText ?? ""));

  it("tail window is a scroll container anchored by JS, not rtl/flex-end", async () => {
    const style = css();
    const block = style.slice(style.indexOf(".thinking-stream"));
    expect(block).toContain("overflow-y: auto");      // 可滚动容器
    expect(block).toContain("max-height: 3em");       // 两行限高
    expect(block).not.toContain("direction: rtl");    // rtl 只锚水平，纵向裁底 bug 根因
    expect(block).not.toContain("justify-content: flex-end"); // 不足两行时首行空置 bug 根因
  });

  it("renders thinking stream with full delta text while content empty", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: "", thinking: "第一段推理" } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    const stream = el.shadowRoot!.querySelector(".thinking-stream span");
    expect(stream).toBeTruthy();
    expect(stream!.textContent).toBe("第一段推理");
    // 增量到达：textContent 跟随增长（DOM 层面增量可见，裁切由 CSS 负责）
    el.message = { role: "assistant", content: "", thinking: "第一段推理第二段推理" };
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector(".thinking-stream span")!.textContent)
      .toBe("第一段推理第二段推理");
  });

  it("thinking stream removed once body starts", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: "", thinking: "思考中..." } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector(".thinking-stream")).toBeTruthy();
    el.message = { role: "assistant", content: "答案", thinking: "思考中..." };
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector(".thinking-stream")).toBeNull();
  });

  it("recovering placeholder: shows live thinking when stream present, background notice only when absent", async () => {
    // 恢复态（派活 / 断开续跑，5s 轮询接管）：trace 快照带出思考流时照常展示
    // 「思考中 + 滑窗」；没有流才退回「正在后台继续生成」静态说明。
    const el = await fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: "" } as any} .recovering=${true}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector(".thinking")!.textContent).toContain("正在后台继续生成");
    expect(el.shadowRoot!.querySelector(".thinking-stream")).toBeNull();

    el.message = { role: "assistant", content: "", thinking: "正在核对第 3 个文件" };
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector(".thinking")!.textContent).not.toContain("正在后台继续生成");
    expect(el.shadowRoot!.querySelector(".thinking")!.textContent).toContain("思考中");
    expect(el.shadowRoot!.querySelector(".thinking-stream span")!.textContent).toBe("正在核对第 3 个文件");
  });

  it("anchors tail on thinking growth (scrollTop=scrollHeight in rAF)", async () => {
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
    try {
      const el = await fixture(
        html`<chat-message role="assistant" .message=${{ role: "assistant", content: "", thinking: "a" } as any}></chat-message>`,
      ) as ChatMessageEl;
      await el.updateComplete;
      // jsdom 无布局：scrollHeight 恒 0，scrollTop 赋值无效果——验证尾锚
      // 动作被触发即可（真实浏览器里布局真实，scrollTop 真实生效）
      const stream = el.shadowRoot!.querySelector(".thinking-stream") as HTMLElement;
      const setter = vi.spyOn(stream, "scrollTop", "set");
      el.message = { role: "assistant", content: "", thinking: "a".repeat(500) };
      await el.updateComplete;
      expect(setter).toHaveBeenCalled();
    } finally {
      vi.restoreAllMocks();
    }
  });
});

/** 占位行文案精简（2026-12-08）：一行拼成「模型 · 59s · 3.5k tokens」——
 *  去掉「思考中 / 推理中 / 生成中 / 已生成约」状态词（滑窗 + 秒表 + 递增
 *  token 数已表达"在跑"，状态词是重复信息）。 */
describe("<chat-message> placeholder line: model · elapsed · tokens", () => {
  function mount(message: Record<string, unknown>, props: { modelName?: string | null; recovering?: boolean; generating?: boolean } = {}): Promise<ChatMessageEl> {
    return fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: "", ...message } as any}
        .modelName=${props.modelName ?? null} .recovering=${props.recovering ?? false} .generating=${props.generating ?? false}></chat-message>`,
    ) as Promise<ChatMessageEl>;
  }
  const text = (el: ChatMessageEl): string => el.shadowRoot!.querySelector(".thinking")!.textContent ?? "";

  it("with model name + stream + progress → 'GLM-5.4-pro · 59s · 3.5k tokens'", async () => {
    const el = await mount(
      { thinking: "推理片段", progress: { tokens: 3500, elapsed_sec: 59, phase: "thinking" } },
      { modelName: "GLM-5.4-pro", generating: true },
    );
    await el.updateComplete;
    expect(text(el)).toContain("GLM-5.4-pro");
    expect(text(el)).toContain("59s");
    expect(text(el)).toContain("3.5k tokens");
    expect(text(el)).not.toContain("思考中");
    expect(text(el)).not.toContain("生成中");
    expect(text(el)).not.toContain("已生成约");
  });

  it("without model name → falls back to '思考中' prefix", async () => {
    const el = await mount({ thinking: "推理片段" });
    await el.updateComplete;
    expect(text(el)).toContain("思考中");
  });

  it("prefers round_* (turn-cumulative) over per-call tokens / elapsed_sec", async () => {
    // 工具链每次 LLM 调用归零的调用级字段不得直接显示——有 round_* 时优先
    const el = await mount(
      { thinking: "推理片段", progress: {
        tokens: 200, elapsed_sec: 3, phase: "generating",
        round_tokens: 35000, round_elapsed_sec: 125,
      } },
      { modelName: "GLM-5.4-pro", generating: true },
    );
    await el.updateComplete;
    const t = text(el);
    expect(t).toContain("2m05s");          // 125s → 分秒显示
    expect(t).toContain("35.0k tokens");
    expect(t).not.toContain("3s");
    expect(t).not.toContain("200");
  });

  it("falls back to per-call fields when round_* absent (old runner)", async () => {
    const el = await mount(
      { thinking: "推理片段", progress: { tokens: 3500, elapsed_sec: 59, phase: "thinking" } },
      { modelName: "GLM-5.4-pro", generating: true },
    );
    await el.updateComplete;
    expect(text(el)).toContain("59s");
    expect(text(el)).toContain("3.5k tokens");
  });

  /** 实际调用模型（2026-12-23）：progress.model = 本次调用实际 model id，
   *  兜底切换（ADR-0061）后与激活预设名不同——占位行必须优先显示前者，
   *  否则用户看到的是"配置的模型"而非"正在回答的模型"。 */
  it("prefers progress.model (actual model in use) over modelName (active preset)", async () => {
    const el = await mount(
      { thinking: "推理片段", progress: { tokens: 10, elapsed_sec: 3, phase: "generating", model: "glm-4.6-air" } },
      { modelName: "GLM-5.4-pro", generating: true },
    );
    await el.updateComplete;
    const t = text(el);
    expect(t).toContain("glm-4.6-air");
    expect(t).not.toContain("GLM-5.4-pro");
  });

  it("falls back to modelName when progress.model absent (old runner)", async () => {
    const el = await mount(
      { thinking: "推理片段", progress: { tokens: 10, elapsed_sec: 3, phase: "generating" } },
      { modelName: "GLM-5.4-pro", generating: true },
    );
    await el.updateComplete;
    expect(text(el)).toContain("GLM-5.4-pro");
  });

  it("prefers progress.model_label (preset name) over raw progress.model", async () => {
    const el = await mount(
      { thinking: "推理片段", progress: { tokens: 10, elapsed_sec: 3, phase: "generating",
        model: "glm-4.6-air", model_label: "GLM-4.6-兜底" } },
      { modelName: "GLM-5.4-pro", generating: true },
    );
    await el.updateComplete;
    const t = text(el);
    expect(t).toContain("GLM-4.6-兜底");
    expect(t).not.toContain("glm-4.6-air");
    expect(t).not.toContain("GLM-5.4-pro");
  });

  it("updates when progress.model changes after a fallback switch", async () => {
    // 同一气泡：先主模型心跳，切换后下一次心跳带兜底模型 id——文案跟着变
    const el = await mount(
      { thinking: "推理片段", progress: { tokens: 10, elapsed_sec: 3, phase: "generating", model: "glm-5.4-pro" } },
      { modelName: "GLM-5.4-pro", generating: true },
    );
    await el.updateComplete;
    expect(text(el)).toContain("glm-5.4-pro");
    el.message = { role: "assistant", content: "", thinking: "推理片段",
      progress: { tokens: 20, elapsed_sec: 6, phase: "generating",
        model: "glm-4.6-air", model_label: "GLM-4.6-兜底" } } as any;
    await el.updateComplete;
    const t = text(el);
    expect(t).toContain("GLM-4.6-兜底");
    expect(t).not.toContain("glm-5.4-pro");
  });

  it("recovering without stream → background notice, no '思考中'", async () => {
    const el = await mount({}, { recovering: true });
    await el.updateComplete;
    expect(text(el)).toContain("正在后台继续生成");
    expect(text(el)).not.toContain("思考中");
  });
});

describe("formatModelWithThinking & 模型 label 思考深度括号", () => {
  it("五档映射：high/medium/low/off/auto → 高思考/中思考/低思考/无思考/默认", () => {
    expect(formatModelWithThinking("GLM-5.4", "high")).toBe("GLM-5.4（高思考）");
    expect(formatModelWithThinking("GLM-5.4", "medium")).toBe("GLM-5.4（中思考）");
    expect(formatModelWithThinking("GLM-5.4", "low")).toBe("GLM-5.4（低思考）");
    expect(formatModelWithThinking("GLM-5.4", "off")).toBe("GLM-5.4（无思考）");
    expect(formatModelWithThinking("GLM-5.4", "auto")).toBe("GLM-5.4（默认）");
  });

  it("缺省 depth → 原样返回 label（旧后端向后兼容）；空 label → 空串", () => {
    expect(formatModelWithThinking("GLM-5.4", null)).toBe("GLM-5.4");
    expect(formatModelWithThinking("GLM-5.4", "")).toBe("GLM-5.4");
    expect(formatModelWithThinking(null, "high")).toBe("");
  });

  it("占位行：progress.model_label + progress.thinking_depth → label（高思考）", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .modelName=${"激活预设"} .thinkingDepth=${"low"} .message=${{
        role: "assistant", content: "", thinking: "推理中",
        progress: { tokens: 10, elapsed_sec: 3, phase: "generating",
          model: "m1", model_label: "预设A", thinking_depth: "high" },
      } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    const t = el.shadowRoot!.textContent || "";
    expect(t).toContain("预设A（高思考）");
    expect(t).not.toContain("预设A（低思考）");
  });

  it("progress 未带 depth（心跳前 3s 空窗）→ 回退 thinkingDepth（全局/激活预设已物化值）", async () => {
    const el = await fixture(
      html`<chat-message role="assistant" .modelName=${"GLM-5.4"} .thinkingDepth=${"off"} .message=${{
        role: "assistant", content: "",
      } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).toContain("GLM-5.4（无思考）...");
  });
});

/** 代码块复制钮（2026-11-25；2026-12-16 改纯图标）：AI 气泡的围栏代码块右上角注入
 *  图标钮（lucide copy，hover 浮现），点击复制该块 code 文本，短暂切 check 图标
 *  （data-state=ok）后复位；inline code 不受影响。 */
describe("<chat-message> code block copy button", () => {
  const BODY = "说明\n\n```py\nprint('a')\n<b>\n```\n\n尾段 `inline`";

  function mount(): Promise<ChatMessageEl> {
    return fixture(
      html`<chat-message role="assistant" .message=${{ role: "assistant", content: BODY } as any}></chat-message>`,
    ) as Promise<ChatMessageEl>;
  }

  it("renders one .code-copy inside .code-block per fenced block; inline code gets a data-inline one", async () => {
    const el = await mount();
    await el.updateComplete;
    expect(el.shadowRoot!.querySelectorAll(".code-block > .code-copy").length).toBe(1);
    expect(el.shadowRoot!.querySelectorAll(".code-block pre > code.language-py").length).toBe(1);
    expect(el.shadowRoot!.querySelector(".code-block code")!.textContent).toBe("print('a')\n<b>\n");
    // 行内代码（2026-12-16）：每个 `x` 包 .inline-code + 一个 data-inline 小钮
    const inline = el.shadowRoot!.querySelectorAll(".inline-code");
    expect(inline.length).toBeGreaterThan(0);
    inline.forEach((s) => {
      const code = [...s.children].find((c) => c.tagName === "CODE");
      const btn = [...s.children].find((c) => c.classList.contains("code-copy"));
      expect(code).toBeTruthy();
      expect(btn?.hasAttribute("data-inline")).toBe(true);
    });
    expect(el.shadowRoot!.querySelectorAll(".code-copy").length).toBe(1 + inline.length);
  });

  it("inline copy button copies only that span's code text", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    const el = await mount();
    await el.updateComplete;
    const span = el.shadowRoot!.querySelector(".inline-code")!;
    const want = ([...span.children].find((c) => c.tagName === "CODE") as HTMLElement).textContent;
    ([...span.children].find((c) => c.classList.contains("code-copy")) as HTMLButtonElement).click();
    await Promise.resolve(); await Promise.resolve();
    expect(writeText).toHaveBeenCalledWith(want);
  });

  it("inline code that looks like a kb path gets a .code-jump button (after fileExists confirms) dispatching reference-click", async () => {
    fileExists.mockImplementation(async (p: string) => p !== "README.md");   // README.md 假装不存在
    _resetJumpPathCacheForTest();
    const el = await fixture(html`<chat-message role="assistant" .message=${{
      role: "assistant",
      content: "见 `docs/adr/0073-inspect-image.md` 与 `README.md`；不是路径：`foo()` `src/components` `https://x.io/a.md`",
    } as any}></chat-message>`) as ChatMessageEl;
    await el.updateComplete;
    await new Promise((r) => setTimeout(r, 0));   // 等 _verifyJumpTargets 的异步校验
    await el.updateComplete;
    const spans = [...el.shadowRoot!.querySelectorAll(".inline-code")];
    expect(spans.length).toBe(5);
    // 启发式命中 2 个路径（https://x.io/a.md 是 URL，走 data-url 分支不算路径）；
    // 其中 README.md 文件不存在 → 按钮被移除
    expect(fileExists).toHaveBeenCalledWith("docs/adr/0073-inspect-image.md");
    expect(fileExists).toHaveBeenCalledWith("README.md");
    const jumps = spans.filter((s) => s.querySelector(".code-jump[data-path]"));
    expect(jumps.length).toBe(1);
    // `https://x.io/a.md` 是 URL → data-url 钮，不是路径钮
    expect(spans[4].querySelector(".code-jump[data-url]")?.getAttribute("data-url")).toBe("https://x.io/a.md");
    const btn = jumps[0].querySelector(".code-jump[data-path]") as HTMLButtonElement;
    expect(btn.hasAttribute("hidden")).toBe(false);                     // 确认存在后显示
    expect(btn.dataset.path).toBe("docs/adr/0073-inspect-image.md");
    // 跳转钮确认存在的 span 带 .has-jump（复制钮据此右移）；其他 span 不带
    jumps.forEach((s) => expect(s.classList.contains("has-jump")).toBe(true));
    spans.filter((s) => !s.querySelector(".code-jump")).forEach((s) => expect(s.classList.contains("has-jump")).toBe(false));
    // 有跳转钮的 span 仍保留复制钮
    expect(jumps[0].querySelector(".code-copy[data-inline]")).toBeTruthy();
    // 点击派发 reference-click（composed）
    const handler = vi.fn();
    el.addEventListener("reference-click", handler);
    btn.click();
    expect(handler).toHaveBeenCalledTimes(1);
    expect((handler.mock.calls[0][0] as CustomEvent).detail.path).toBe("docs/adr/0073-inspect-image.md");
    expect((handler.mock.calls[0][0] as Event).composed).toBe(true);
  });

  it("inline code that is an http(s) URL gets a visible .code-jump[data-url] that opens a new window", async () => {
    fileExists.mockImplementation(async () => true);
    _resetJumpPathCacheForTest();
    const open = vi.spyOn(window, "open").mockImplementation(() => null);
    try {
      const el = await fixture(html`<chat-message role="assistant" .message=${{
        role: "assistant",
        content: "接口文档 `https://example.com/docs/api?q=1` 与 `http://a.b.cn/x`；不是 URL：`example.com/x` `ftp://x.io/a` `mailto:a@b.c`",
      } as any}></chat-message>`) as ChatMessageEl;
      await el.updateComplete;
      const spans = [...el.shadowRoot!.querySelectorAll(".inline-code")];
      expect(spans.length).toBe(5);
      const urlBtns = [...el.shadowRoot!.querySelectorAll<HTMLButtonElement>(".code-jump[data-url]")];
      expect(urlBtns.length).toBe(2);
      // URL 钮不需要存在性校验：立即可见（无 hidden），span 立即带 .has-jump；
      // fileExists 不会被以这两个 URL 为参数调用
      urlBtns.forEach((b) => expect(b.hasAttribute("hidden")).toBe(false));
      expect(fileExists).not.toHaveBeenCalledWith("https://example.com/docs/api?q=1");
      expect(fileExists).not.toHaveBeenCalledWith("http://a.b.cn/x");
      expect(spans[0].classList.contains("has-jump")).toBe(true);
      expect(spans[3].classList.contains("has-jump")).toBe(false);   // example.com/x 无协议 → 不是 URL
      expect(spans[3].querySelector(".code-jump")).toBeNull();
      expect(spans[4].querySelector(".code-jump")).toBeNull();        // ftp:// 不认
      // 点击 → window.open(_blank, noopener,noreferrer)，不发 reference-click
      const ref = vi.fn();
      el.addEventListener("reference-click", ref);
      urlBtns[0].click();
      expect(open).toHaveBeenCalledWith("https://example.com/docs/api?q=1", "_blank", "noopener,noreferrer");
      expect(ref).not.toHaveBeenCalled();
    } finally {
      open.mockRestore();
    }
  });

  it("copy button is icon-only (lucide svg, no text label) with copy/check stacked", async () => {
    const el = await mount();
    await el.updateComplete;
    const btn = el.shadowRoot!.querySelector(".code-copy") as HTMLButtonElement;
    expect(btn.textContent?.trim()).toBe("");                         // 纯图标，无文字
    expect(btn.dataset.state).toBe("idle");
    const copy = btn.querySelector(".ico-copy svg") as SVGSVGElement | null;
    const check = btn.querySelector(".ico-check svg") as SVGSVGElement | null;
    expect(copy).toBeTruthy();
    expect(check).toBeTruthy();
    expect(btn.getAttribute("aria-label")).toBe("复制代码");           // 无障碍靠 aria-label
  });

  it("click copies the block text (no button label), flips data-state to ok, then resets", async () => {
    vi.useFakeTimers();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    try {
      const el = await mount();
      await el.updateComplete;
      const btn = el.shadowRoot!.querySelector(".code-copy") as HTMLButtonElement;
      const svgBefore = btn.querySelector(".ico-copy svg");
      btn.click();
      // 只冲微任务（不推进定时器）：runAllTimers 会连 1500ms 复位一起跑掉
      await vi.advanceTimersByTimeAsync(0);
      expect(writeText).toHaveBeenCalledWith("print('a')\n<b>\n");
      expect(btn.dataset.state).toBe("ok");
      expect(btn.title).toBe("已复制");
      expect(btn.querySelector(".ico-copy svg")).toBe(svgBefore);      // 图标 DOM 不被重建
      await vi.advanceTimersByTimeAsync(1500);
      expect(btn.dataset.state).toBe("idle");
      expect(btn.title).toBe("复制代码");
    } finally {
      vi.useRealTimers();
    }
  });

  it("copy failure dispatches copy-failed (composed)", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    const exec = vi.spyOn(document, "execCommand").mockReturnValue(false);
    try {
      const el = await mount();
      await el.updateComplete;
      const handler = vi.fn();
      el.addEventListener("copy-failed", handler);
      (el.shadowRoot!.querySelector(".code-copy") as HTMLButtonElement).click();
      await Promise.resolve(); await Promise.resolve();
      expect(handler).toHaveBeenCalledTimes(1);
      expect((handler.mock.calls[0][0] as Event).composed).toBe(true);
    } finally {
      exec.mockRestore();
    }
  });
});

/** 导出到此为止（2026-10-29）：user 气泡操作行多一个下载钮，点击冒泡
 *  锚点 seq（chat-view 走截断导出，避免整段会话上下文过长）。 */
describe("<chat-message> user export-upto button", () => {
  it("renders .export for a user message carrying seq", async () => {
    const el = await fixture(
      html`<chat-message role="user" .message=${{ role: "user", content: "问题", seq: 7 } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    const btn = el.shadowRoot!.querySelector("button.export");
    expect(btn).toBeTruthy();
    expect(btn!.getAttribute("title")).toContain("导出到此为止");
  });

  it("no seq (streaming/new message) → no export button", async () => {
    const el = await fixture(
      html`<chat-message role="user" .message=${{ role: "user", content: "问题" } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector("button.export")).toBeNull();
  });

  it("click dispatches export-upto with seq (composed)", async () => {
    const el = await fixture(
      html`<chat-message role="user" .message=${{ role: "user", content: "问题", seq: 3 } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    const handler = vi.fn();
    el.addEventListener("export-upto", handler);
    (el.shadowRoot!.querySelector("button.export") as HTMLElement).click();
    expect(handler).toHaveBeenCalledTimes(1);
    const ev = handler.mock.calls[0][0] as CustomEvent<{ seq: number }>;
    expect(ev.detail.seq).toBe(3);
    expect(ev.composed).toBe(true);
  });
});

/** 删除对话对（2026-10-29）：user 气泡操作行多一个删除钮，点击冒泡锚点
 *  seq（chat-view 弹确认框后删整轮），流式期间禁用。 */
describe("<chat-message> user delete-turn button", () => {
  it("renders .delete for a user message carrying seq", async () => {
    const el = await fixture(
      html`<chat-message role="user" .message=${{ role: "user", content: "问题", seq: 4 } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    const btn = el.shadowRoot!.querySelector("button.delete");
    expect(btn).toBeTruthy();
    expect(btn!.getAttribute("title")).toContain("删除这一轮");
  });

  it("no seq (streaming/new message) → no delete button", async () => {
    const el = await fixture(
      html`<chat-message role="user" .message=${{ role: "user", content: "问题" } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector("button.delete")).toBeNull();
  });

  it("disabled while streaming (rewindDisabled)", async () => {
    const el = await fixture(
      html`<chat-message role="user" ?rewindDisabled=${true} .message=${{ role: "user", content: "问题", seq: 4 } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    expect((el.shadowRoot!.querySelector("button.delete") as HTMLButtonElement).disabled).toBe(true);
  });

  it("click dispatches delete-turn with seq (composed)", async () => {
    const el = await fixture(
      html`<chat-message role="user" .message=${{ role: "user", content: "问题", seq: 5 } as any}></chat-message>`,
    ) as ChatMessageEl;
    await el.updateComplete;
    const handler = vi.fn();
    el.addEventListener("delete-turn", handler);
    (el.shadowRoot!.querySelector("button.delete") as HTMLElement).click();
    expect(handler).toHaveBeenCalledTimes(1);
    const ev = handler.mock.calls[0][0] as CustomEvent<{ seq: number }>;
    expect(ev.detail.seq).toBe(5);
    expect(ev.composed).toBe(true);
  });
});
