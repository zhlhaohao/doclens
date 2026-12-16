/** 带 KaTeX 数学公式支持的 marked 实例工厂。
 *
 *  背景：md-viewer 的公式支持挂在**全局** marked 上（ensureMdConfigured），
 *  只在打开过文档预览后才注册——纯聊天场景（AI 气泡）拿不到公式渲染。
 *  这里用独立的 `new Marked()` 实例，与全局 marked 互不影响。
 *
 *  用法（组件模块级创建一次即可）：
 *    const md = createMathMarked();
 *    const html = md.parse(content, { async: false });
 *
 *  注意：组件还需把 `katex/dist/katex.min.css?inline` 注入 shadow styles，
 *  否则 .katex 只有结构没有样式。
 */
import { Marked } from "marked";
import markedKatex from "marked-katex-extension";
import katex from "katex";
import copyIcon from "lucide-static/icons/copy.svg?raw";
import checkIcon from "lucide-static/icons/check.svg?raw";
import arrowUpRightIcon from "lucide-static/icons/arrow-up-right.svg?raw";
import { isMermaidLang, mermaidPlaceholder } from "./mermaid-diagram";

/** 单行 `$$...$$` 块级公式扩展工厂（AP-6：与 md-viewer 此前各一份复制，
 *  已收敛单源）。md-viewer 版传 attrsFn 注入 data-source-line 行号
 *  （源行对齐），聊天版（createMathMarked）不传。
 *
 *  arxiv 转换的 md 常写成单行 `$$ $A$ ( $B$ ) $$`，且内部嵌套 `$...$`
 *  （LaTeX→md 转换残留）。自定义 block tokenizer 整行匹配、不改写源文本
 *  （改写会打乱 data-source-line 与后端行号对齐）；renderer 剥掉内层 `$`
 *  后按 displayMode 渲染。 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function makeSingleLineDisplayMath(attrsFn?: (token: any) => string): any {
  return {
    name: "singleLineDisplayMath",
    level: "block",
    start(src: string) {
      return src.indexOf("$$");
    },
    tokenizer(src: string) {
      const m = /^\$\$([^\n]+?)\$\$\s*(?:\n|$)/.exec(src);
      if (!m) return undefined;
      return { type: "singleLineDisplayMath", raw: m[0], text: m[1].trim() };
    },
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    renderer(token: any) {
      const attrs = attrsFn ? ` ${attrsFn(token)}` : "";
      const body = katex.renderToString(token.text.replace(/\$/g, ""), {
        displayMode: true,
        throwOnError: false,
      });
      return `<div${attrs}>${body}</div>\n`;
    },
  };
}

/** CJK 语境行内公式扩展（marked-katex-extension 标准规则的补充）。
 *
 *  标准规则 inlineRule 有两个限制，在中文论文/笔记里大面积失效：
 *  1. start() 要求开 $ 前必须是空格（或行首）——`type-$l$`、`，$W^{lk}$`、
 *     `：$\alpha$`、`→$(...)` 这些紧贴中文/符号的写法直接被跳过；
 *  2. 闭 $ 的 lookahead 只认 `[\s?!\.,:？！。，：]`——`$...$（`、`$...$）`、
 *     `$...$；` 无法闭合。
 *  跳过/无法闭合后，$...$ 落入 marked 默认规则，反斜杠转义与 `_` emphasis
 *  会把公式啃烂（`\|`→`|`、`\alpha`→α 文本、`_j(...)k_`→<em>）。
 *
 *  本规则（参照 Pandoc 约定）：
 *  - 开 $ 后不跟空格/$（防 `$$` 块级与空内容）；
 *  - 闭 $ 前必须是非空白字符、后不跟数字（防 `$100 和 $200` 货币误判——
 *    闭合 $ 前是空格则不匹配）；
 *  - 内容不跨行、不含 $，支持 `\x` 转义单元。
 *
 *  注册顺序注意：marked 对同级扩展 tokenizer 用 unshift，后注册者先尝试。
 *  本扩展须在 markedKatex 之后注册，标准写法先命中本规则（渲染结果相同），
 *  CJK 写法由本规则兜底。 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const CJK_INLINE_RULE = /^\$(?![\s$])((?:\\.|[^\\\n$])+?)(?<=\S)\$(?![\d$])/;
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export const cjkInlineMath: any = {
  name: "cjkInlineMath",
  level: "inline",
  start(src: string) {
    // 返回首个能匹配规则公式的 $ 位置（相对传入 src）；跳过货币等伪 $。
    let offset = 0;
    let s = src;
    for (;;) {
      const i = s.indexOf("$");
      if (i === -1) return;
      if (CJK_INLINE_RULE.test(s.slice(i))) return offset + i;
      offset += i + 1;
      s = s.slice(i + 1);
    }
  },
  tokenizer(src: string) {
    const m = CJK_INLINE_RULE.exec(src);
    if (!m) return undefined;
    return { type: "cjkInlineMath", raw: m[0], text: m[1].trim() };
  },
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  renderer(token: any) {
    return katex.renderToString(token.text, { displayMode: false, throwOnError: false });
  },
};

/** 知识库图像路径 → /api/preview/raw URL（AI 气泡内嵌图，2026-10-28）。
 *
 *  jimeng 生成工具返回本地路径，agent 会把路径写进 markdown
 *  （`![...](图片/AI/xx.png)` 或裸路径行）。这里识别 workdir 内的
 *  图像扩展名路径，重写为服务端 URL——图直接在气泡里可见。
 *  返回 null 表示不是图像路径（不重写）。 */
const KB_IMAGE_EXT_RE = /\.(png|jpe?g|webp|gif|bmp|tiff?|svg)([?#].*)?$/i;

/** 会话临时工作区图像（AI 写脚本出图，2026-12-07）：路径形如
 *  `<数据目录>/tmp/<session>/x.png` 时重写到专用端点 `/api/preview/tmp`
 *  ——该目录在数据目录下，被 raw 端点的常规解析与点文件保护双重拦截。
 *  目录名不写死：开发版 .cortex / 发行版 .doclens，两者都认（端点侧按
 *  实际 data_dirname() 解析，不匹配自然 404）。 */
const TMP_IMAGE_RE = /(?:^|[/\\])\.(cortex|doclens)[/\\]tmp[/\\](.+)$/i;

export function tmpImageUrl(path: string): string | null {
  const p = (path || "").trim().replace(/\\/g, "/");
  // 协议检测排除单字母盘符（C:/ 不是协议）
  if (/^[a-z][a-z0-9+.-]+:/i.test(p) && !/^[a-z]:/i.test(p)) return null;
  const m = TMP_IMAGE_RE.exec(p);
  if (!m) return null;
  const rest = m[2].replace(/[?#].*$/, "");
  if (rest.split("/").some((s) => s === ".." || s === "")) return null;
  return `/api/preview/tmp?path=${rest.split("/").map(encodeURIComponent).join("/")}`;
}

export function kbImageUrl(path: string): string | null {
  let p = (path || "").trim();
  if (!p || p.startsWith("#")) return null;
  // 会话临时目录优先于协议检测：AI 可能写回 Windows 绝对路径
  // （C:\kb\.doclens\tmp\<sid>\x.png），`C:` 会被下面的协议正则误判。
  // 不能靠「剥盘符 + 过滤空段」的相对路径归一——那条路会把 /x/.doclens/...
  // 变成 x/.doclens/...，开头不再是数据目录名。tmpImageUrl 允许前导目录。
  if (KB_IMAGE_EXT_RE.test(p)) {
    const tmpDirect = tmpImageUrl(p);
    if (tmpDirect) return tmpDirect;
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(p)) {
    return null; // 带协议 URL（含 data:）不处理
  }
  if (!KB_IMAGE_EXT_RE.test(p)) return null;
  // Windows 绝对路径兜底（agent 可能写回绝对路径）：剥盘符按相对处理
  p = p.replace(/\\/g, "/");
  if (/^[a-z]:/i.test(p)) p = p.slice(2);
  const rel = p.split(/[?#]/)[0];
  const resolved = rel.split("/").filter((s) => s !== "" && s !== ".").map(encodeURIComponent).join("/");
  if (!resolved || resolved.split("/").includes("..")) return null;
  return `/api/preview/raw?path=${resolved}`;
}

function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]!);
}

/** 代码块 renderer 工厂：mermaid 围栏 → 占位块（异步渲染成图）；其它语言
 *  → 可选包一层 `.code-block`（复制钮定位锚，气泡用）。
 *
 *  marked v18 的 renderer 链：后 `use` 者包前者，返回 false 回落上一层——
 *  所以组件层不要再 `use({renderer:{code}})` 覆盖，统一在这里配置。 */
/** 代码块复制钮的内联图标（2026-12-16 改纯图标）：lucide copy / check 的 raw SVG
 *  直接注入 innerHTML（<doclens-icon> 是 Lit 组件，在 innerHTML 里不会升级）。
 *  stroke=currentColor，颜色随按钮 color；尺寸由组件层 CSS 按 1em 控制。
 *  复制成功后组件层只切 data-state，图标靠 [data-state] 选择器换，不动 DOM。 */
const COPY_SVG = copyIcon.trim();
const CHECK_SVG = checkIcon.trim();

/** 复制钮 HTML：两枚图标叠加，默认显示 copy，data-state="ok" 时显示 check。 */
export const CODE_COPY_BTN_HTML =
  `<button class="code-copy" type="button" title="复制代码" aria-label="复制代码" data-state="idle">` +
  `<span class="ico-copy">${COPY_SVG}</span><span class="ico-check">${CHECK_SVG}</span></button>`;

/** 行内代码复制钮（2026-12-16）：比块级小一号（22px），带 data-inline 标记——
 *  组件层按此区分点击时取哪个文本（同级 <code> vs 兄弟 <pre><code>）。 */
const INLINE_COPY_BTN_HTML =
  `<button class="code-copy" data-inline type="button" title="复制代码" aria-label="复制代码" data-state="idle">` +
  `<span class="ico-copy">${COPY_SVG}</span><span class="ico-check">${CHECK_SVG}</span></button>`;

/** 行内代码「跳转」钮（2026-12-16）：
 *  - 知识库路径（looksLikeKbPath）→ data-path，默认 hidden，组件层 fileExists 确认后才显示；
 *  - http(s) URL（looksLikeUrl）→ data-url，直接显示（无需校验），点击新窗口打开。
 *  只放行路径/URL 字符，防把代码片段误塞进属性。 */
const JUMP_SVG = arrowUpRightIcon.trim();
function makeJumpBtnHtml(opts: { path: string } | { url: string }): string {
  const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;");
  const common = `class="code-jump" type="button" title="打开" aria-label="打开"`;
  if ("url" in opts) {
    return `<button ${common} data-url="${esc(opts.url)}" title="在新窗口打开链接" aria-label="在新窗口打开链接">${JUMP_SVG}</button>`;
  }
  return `<button ${common} hidden data-path="${esc(opts.path)}" title="在预览中打开" aria-label="在预览中打开">${JUMP_SVG}</button>`;
}

/** 行内代码文本是否像 http(s) URL：以协议开头、无空白/反引号/括号等会被 marked 吞掉的分隔符。
 *  只认 http/https——mailto/file/javascript 等一律不认（后者还有 XSS 面）。 */
export function looksLikeUrl(text: string): boolean {
  const t = text.trim();
  if (!t || t.length > 2048) return false;
  if (!/^https?:\/\/[^\s/]+\//i.test(t)) return false;
  return !/[\s`"'<>\\]/.test(t);
}

/** 行内代码文本是否像知识库文件路径（启发式，宁可漏不可滥）：
 *  - 无空白 / 换行 / 通配符 / 括号等代码字符；不含 http(s)://；不含冒号
 *    （排除 mailto: / file: / Windows 盘符 C:\ 等非库内路径）
 *  - 不以 / ~ \ 开头（绝对路径与家目录不是库内路径）
 *  - **必须带已知文档/代码/图片扩展名**——目录名、路由、`a/b` 这类不猜
 *  判错代价低——点了预览打不开会 toast 报错，不会造成破坏。 */
const _PATH_EXT_RE = /\.(md|markdown|txt|rst|py|ts|tsx|js|mjs|cjs|json|ya?ml|toml|ini|cfg|csv|html?|xml|sh|ps1|bat|c|cpp|h|hpp|java|go|rs|sql|tex|bib|docx?|pptx?|xlsx?|pdf|epub|png|jpe?g|gif|webp|svg)$/i;
const _PATH_BAD_RE = /[\s`*?{}()=;<>|"'$:]|https?:\/\//;
export function looksLikeKbPath(text: string): boolean {
  const t = text.trim();
  if (!t || t.length > 260) return false;
  if (t.startsWith("/") || t.startsWith("~") || t.startsWith("\\")) return false;
  if (_PATH_BAD_RE.test(t)) return false;
  return _PATH_EXT_RE.test(t);
}

/** 行内 codespan renderer：`x` → <span class="inline-code"><code>x</code>+复制钮</span>。
 *  外层 span 是 hover 钮的定位锚（inline code 本身要参与行内排版，不能 position:relative
 *  上挂绝对定位钮——会撑高行）。数学公式（$…$）不经过 codespan，不受影响。 */
export function makeCodespanRenderer(withCopyBtn: boolean): (token: any) => string {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  return (token: any) => {
    const text = String(token.text ?? "");
    const escaped = escapeHtml(text);
    if (!withCopyBtn) return `<code>${escaped}</code>`;
    // URL 优先（looksLikeKbPath 已排除 http(s)://，两者互斥）
    const isUrl = looksLikeUrl(text);
    const jump = isUrl
      ? makeJumpBtnHtml({ url: text.trim() })
      : looksLikeKbPath(text) ? makeJumpBtnHtml({ path: text }) : "";
    // .has-jump：URL 钮立即可见，由 renderer 直接加；路径钮由组件层 fileExists 确认后加
    return `<span class="inline-code${isUrl ? " has-jump" : ""}"><code>${escaped}</code>${INLINE_COPY_BTN_HTML}${jump}</span>`;
  };
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function makeCodeRenderer(withCopyBtn: boolean): (token: any) => string {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  return (token: any) => {
    const lang = String(token.lang ?? "").match(/^\S+/)?.[0] ?? "";
    const text = String(token.text ?? "");
    if (isMermaidLang(lang)) return mermaidPlaceholder(text);
    const langAttr = lang ? ` class="language-${escapeHtml(lang)}"` : "";
    const code = escapeHtml(text.replace(/\n$/, "")) + "\n";
    if (!withCopyBtn) return `<pre><code${langAttr}>${code}</code></pre>\n`;
    return `<div class="code-block">${CODE_COPY_BTN_HTML}<pre><code${langAttr}>${code}</code></pre></div>\n`;
  };
}

/** 创建配置好 KaTeX 的 marked 实例：$...$ 行内（含 CJK 兜底）/ $$...$$ 块级 +
 *  单行 $$...$$ 兜底；throwOnError:false 非法公式渲染为红色源码而非抛错。
 *
 *  breaks:true（GFM 换行模式）——段内单个换行渲染为 <br>。聊天语境的
 *  换行几乎总是有意的（AI 多选项回答「A. …\nB. …」无空行分隔即典型），
 *  CommonMark 默认折叠会并成一段。文档预览（md-viewer）同样开 breaks，
 *  保持「预览所见 = 原文换行」一致。 */
export function createMathMarked(opts: { codeCopyBtn?: boolean } = {}): Marked {
  const md = new Marked();
  md.use(markedKatex({ throwOnError: false }));
  md.use({ extensions: [cjkInlineMath, makeSingleLineDisplayMath()] });
  md.use({ breaks: true });

  // mermaid 围栏（2026-12-07）：```mermaid 不走代码块，输出占位 div；
  // 异步回填 svg 由组件 updated() 调 renderMermaidBlocks（见 mermaid-diagram.ts）。
  // 未闭合围栏（流式中途）marked 不出 code token，自然不命中——显示源码。
  md.use({ renderer: {
    code: makeCodeRenderer(opts.codeCopyBtn === true),
    codespan: makeCodespanRenderer(opts.codeCopyBtn === true),
  } });

  // 知识库图像内联（AI 气泡）：md image 的 href 是 workdir 内图像路径时
  // 重写为 /api/preview/raw URL——jimeng 生成图等直接在气泡里看到。
  md.use({
    renderer: {
      image(token: any) {
        const rawHref: string = token.href ?? "";
        const url = kbImageUrl(rawHref) ?? rawHref;
        const title = token.title ? ` title="${String(token.title).replace(/"/g, "&quot;")}"` : "";
        const alt = String(token.text ?? "").replace(/"/g, "&quot;");
        return `<img class="kb-img" src="${url}" alt="${alt}"${title} loading="lazy">`;
      },
    },
  });
  return md;
}
