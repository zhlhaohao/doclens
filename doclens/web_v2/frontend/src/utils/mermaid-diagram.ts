/** mermaid 围栏渲染（AI 气泡 / 文档预览共用）。
 *
 *  LLM 写 mermaid 常犯的语法错有固定模式（见 autoFixMermaid）；本模块提供
 *  「确定性修正 → 渲染 → 失败降级」三段式，调用方只管把占位块交给
 *  renderMermaidBlocks。
 *
 *  包体：mermaid 入口 ~55KB，图型全部懒加载 chunk——必须动态 import，
 *  不能静态进首屏 bundle。 */

function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]!);
}

/** 围栏 lang → 是否 mermaid（容错：mmd / mermaid 大小写不敏感）。 */
export function isMermaidLang(lang: string | undefined): boolean {
  const l = (lang ?? "").trim().toLowerCase();
  return l === "mermaid" || l === "mmd";
}

/** 确定性语法修正：只做「改了必然更接近合法」的规范化，不猜测意图。
 *
 *  模型高频错误（按命中率排序）：
 *  1. 围栏首尾空行 / 尾随空格
 *  2. `graph TD` → `flowchart TD`（旧关键字，v11+ 仍兼容但易与新写法混出歧义）
 *  3. 流程图节点 label 含裸括号/方括号未包引号：`A[foo (bar)]` → `A["foo (bar)"]`
 *  4. 全角括号 `（）` → 半角（mermaid 不识别全角）
 *  5. sequenceDiagram / stateDiagram 里的中文分号 `；` `：` → 半角
 *  6. 节点 id 含空格/中文（`索引器[索引]`）——不动（合法），但 `A B[x]` 不合法
 *     的修法不确定，留给降级
 */
export function autoFixMermaid(src: string): string {
  let s = src.replace(/\r\n/g, "\n").trim();
  if (!s) return s;
  // 2. 旧关键字
  s = s.replace(/^(\s*)graph\s+(TD|TB|LR|RL|BT)/im, "$1flowchart $2");
  // 4. 全角括号
  s = s.replace(/（/g, "(").replace(/）/g, ")");
  // 5. 中文分号/冒号（仅 sequence/state/class 图里作为语句分隔符有意义）
  if (/^\s*(sequenceDiagram|stateDiagram|classDiagram)/im.test(s)) {
    s = s.replace(/；/g, ";");
  }
  // 3. 裸括号 label：`id[text (x)]` / `id(text [x])` → 加引号。只处理未以
  //    引号开头的 label；引号内的括号不动。body 允许出现「另一种」括号
  //    （[..] 内的 ()、(..) 内的 []），否则会在内层括号处截断、把闭合
  //    括号留给 close 组，产出 `A["foo (bar")]` 这种不合法结果。
  const ID = String.raw`([A-Za-z0-9_\u4e00-\u9fa5-]+(?:\s*[|][^|\n]*[|])?)\s*`;
  const quoteBody = (open: string, body: string, close: string): string =>
    body.trim() ? `${open}"${body.trim().replace(/"/g, "#quot;")}"${close}` : `${open}${close}`;
  s = s.replace(
    new RegExp(String.raw`\b${ID}(\[)(?!\s*["'])([^"\n\]]*?[()（）][^"\n\]]*?)(\])`, "g"),
    (_m, id: string, open: string, body: string, close: string) => id + quoteBody(open, body, close),
  );
  s = s.replace(
    new RegExp(String.raw`\b${ID}(\()(?!\s*["'])([^"\n\)]*?[\[\]［］][^"\n\)]*?)(\))`, "g"),
    (_m, id: string, open: string, body: string, close: string) => id + quoteBody(open, body, close),
  );
  return s;
}

/** mermaid 占位块的 HTML（renderer 输出，经 sanitize 后仍是这个结构）。
 *  data-mermaid 存原始源码（渲染失败/重渲染时取用，text 内容会被 svg 替换）。 */
export function mermaidPlaceholder(src: string): string {
  return `<div class="mermaid-block" data-mermaid="${escapeHtml(src)}"><pre class="mermaid-src">${escapeHtml(src)}</pre></div>\n`;
}

/** 已初始化标志（mermaid.initialize 只能调一次）。 */
let initialized = false;
let initPromise: Promise<void> | null = null;
let seq = 0;

function ensureInit(): Promise<void> {
  if (initialized) return Promise.resolve();
  if (!initPromise) {
    initPromise = import("mermaid").then((m) => {
      const mermaid = (m.default ?? m) as any;
      mermaid.initialize({
        startOnLoad: false,
        securityLevel: "strict",
        theme: "default",
        // 气泡宽度有限：图随容器收缩，不撑破布局
        // （mermaid.useMaxWidth 语义：svg width=100%，按 viewBox 等比缩放）
        flowchart: { useMaxWidth: true },
        sequence: { useMaxWidth: true },
        // 模型偶尔写超大图；超限报错走降级而不是卡死
        maxTextSize: 90000,
        maxEdges: 600,
      });
      initialized = true;
    });
  }
  return initPromise;
}

export interface MermaidRenderResult {
  rendered: number;
  failed: number;
}

/** 渲染 root 下的全部 .mermaid-block（同步占位 → 异步回填 svg）。
 *
 *  去重键 = 源码串拼接：流式期间每次 content 增量都重建 innerHTML，svg 被
 *  冲掉——源码未变且块内已有 svg 才跳过，否则重渲。渲染是异步的，回填前
 *  校验块仍挂在 root 上（流式期间可能已被新一轮 innerHTML 替换）。 */
export async function renderMermaidBlocks(root: ParentNode): Promise<MermaidRenderResult> {
  const blocks = Array.from(root.querySelectorAll<HTMLElement>(".mermaid-block"));
  if (!blocks.length) return { rendered: 0, failed: 0 };

  let mermaid: any;
  try {
    await ensureInit();
    mermaid = (await import("mermaid")).default;
  } catch {
    // 加载失败（离线）：保留源码占位，不打扰
    return { rendered: 0, failed: blocks.length };
  }

  let rendered = 0;
  let failed = 0;
  for (const block of blocks) {
    if (block.querySelector("svg")) continue;
    const raw = block.getAttribute("data-mermaid") ?? block.textContent ?? "";
    const src = autoFixMermaid(raw);
    if (src !== raw) block.setAttribute("data-mermaid-fixed", src);
    try {
      const { svg } = await mermaid.render(`mmd-${Date.now()}-${seq++}`, src);
      if (!block.isConnected) continue;
      block.innerHTML = svg;
      block.classList.remove("mermaid-error");
      block.removeAttribute("title");
      rendered++;
    } catch (e) {
      failed++;
      if (!block.isConnected) continue;
      block.classList.add("mermaid-error");
      block.title = `mermaid 渲染失败：${String((e as Error)?.message ?? e).slice(0, 300)}`;
    }
  }
  return { rendered, failed };
}
