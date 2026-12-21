#!/usr/bin/env python3
"""site-map.py — 静态站的页面地图与入口检查。

  python scripts/site-map.py site/                 # 文本报告 + site-map.mmd（mermaid）
  python scripts/site-map.py site/ --dot           # 另出 site-map.dot（graphviz）
  python scripts/site-map.py site/ --brief BRIEF.md  # 与 brief 的「站点地图」表双向对照
  python scripts/site-map.py site/ --mermaid         # 只输出 mermaid 围栏块（agent 转发用），不写报告
  python scripts/site-map.py site/ --brief BRIEF.md --mermaid --declared   # 按 brief 声明画（页面还没建时）

检查：
  orphan      没有任何页链到的页面（只能输 URL 进去）
  unreachable 从首页沿链接走不到的页面（含 orphan）
  too-deep    从首页超过 3 次点击才到的页面（首页 = 0 级）
  broken      href 指向不存在的文件 / 锚点
  back        子页没有回首页的链接
  ext         外链与 mailto（只列，不判）
  --brief 时另加：
  declared-missing  地图声明有此页，site/ 里没有文件
  site-extra        site/ 有此页，地图没声明
  entry-missing     地图声明「X 链到 Y」，X 的页面里没有链到 Y
  edge-undeclared   页面里有一条站内链接 X→Y，地图没声明（出口列或入口列都没写）
"""
from __future__ import annotations
import re, sys, posixpath
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import urlsplit, unquote

SKIP_DIRS = {".taste-skill", "shots", "tiles", "assets", "node_modules"}
A_TAG = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.S | re.I)
HREF = re.compile(r"""href\s*=\s*["']([^"']*)["']""", re.I)
ID_ATTR = re.compile(r"""\bid\s*=\s*["']([^"']*)["']""", re.I)
TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
H1 = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
TAG = re.compile(r"<[^>]+>")


def norm(path: Path, root: Path) -> str:
    """页面标识：目录形式，首页 = /。"""
    rel = path.relative_to(root).as_posix()
    if rel.endswith("index.html"):
        rel = rel[: -len("index.html")] or "/"
    return "/" + rel if not rel.startswith("/") else rel


class Page:
    def __init__(self, path: Path, root: Path):
        self.path = path
        self.id = norm(path, root)
        html = path.read_text(encoding="utf-8", errors="replace")
        self.title = (TAG.sub("", (TITLE.search(html) or [None, ""])[1]).strip() if TITLE.search(html) else "")
        m = H1.search(html)
        self.h1 = TAG.sub("", m.group(1)).strip()[:60] if m else ""
        self.ids = set(ID_ATTR.findall(html))
        self.links: list[tuple[str, str, bool]] = []  # (target_page#anchor, text, in_nav)
        self.back = False
        in_nav = False
        depth = 0
        for m in re.finditer(r"<(nav|footer|main)\b|</(nav|footer|main)>", html, re.I):
            tag = m.group(1) or m.group(2)
            if m.group(1):
                if tag.lower() in ("nav", "footer"):
                    in_nav = True
            else:
                in_nav = False
        # simpler: nav/footer regions by position
        nav_spans = [(m.start(), m.end()) for m in re.finditer(r"<nav\b.*?</nav>", html, re.S | re.I)]
        footer_spans = [(m.start(), m.end()) for m in re.finditer(r"<footer\b.*?</footer>", html, re.S | re.I)]
        chrome = nav_spans + footer_spans
        for a in A_TAG.finditer(html):
            href_m = HREF.search(a.group(1))
            if not href_m:
                continue
            href = href_m.group(1).strip()
            text = TAG.sub("", a.group(2)).strip()[:40]
            pos = a.start()
            in_chrome = any(s <= pos < e for s, e in chrome)
            self._add(href, text, in_chrome)

    def _add(self, href: str, text: str, in_chrome: bool):
        u = urlsplit(href)
        if u.scheme or href.startswith("//"):
            self.links.append((href, text, in_chrome))
            return
        target = unquote(u.path)
        frag = unquote(u.fragment)
        # resolve relative to this page's directory; page ids are directory form (/features/, /)
        base = self.id if self.id.endswith("/") else self.id.rsplit("/", 1)[0] + "/"
        if target.startswith("/"):
            resolved = target
        elif target == "":
            resolved = self.id
        else:
            resolved = posixpath.normpath(posixpath.join(base, target))
        self.links.append((resolved + (("#" + frag) if frag else ""), text, in_chrome))


def _pid(tok: str):
    """'/features/' | '/features' | 'features/' | '/' -> page id; 'agent 屏链接' -> None.

    A page id is ASCII only (letters, digits, -, _, ., /); a Chinese description is not an id.
    """
    tok = tok.strip().lstrip("→-> ")
    if tok in ("/", "`/`"):
        return "/"
    # an id starts with '/' glued to a name, or is a bare name with no Chinese after it
    m = re.match(r"^`?/?([A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*/?)(?=[\s`「『(（#;；+]|$)", tok)
    if not m:
        return None
    pid = m.group(1)
    if "/" not in pid and not pid.endswith("/"):
        # bare ascii word: an id only if the whole cell is just this word
        return None
    return "/" + pid if pid.endswith("/") else "/" + pid + "/"


def parse_brief_map(brief: Path):
    """读 BRIEF.md「## 站点地图」表 -> (pages, entries{page: {from}}, exits{page: {to}}, error)。

    入口列：「/ nav「功能」+ 页脚列；install/ nav」—— 以 / 开头的 token 是来源页。
    出口列：「→ install/；features/#anchor」—— 以 / 开头的 token 是目标页（锚点忽略）。
    """
    text = brief.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^## 站点地图\s*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    if not m:
        return set(), {}, {}, "BRIEF.md 里没有「## 站点地图」节"
    pages: set[str] = set()
    entries: dict[str, set[str]] = {}
    exits: dict[str, set[str]] = {}
    for line in m.group(1).splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2 or set(cells[0]) <= set("-: ") or cells[0] == "页":
            continue
        pid = _pid(cells[0])
        if not pid:
            continue
        pages.add(pid)
        entries.setdefault(pid, set())
        for tok in re.split(r"[+;,，；]|\band\b", cells[1]):
            src = _pid(tok.strip())
            if src and src != pid:
                entries[pid].add(src)
        if len(cells) > 2:
            for tok in re.split(r"[+;,，；]|\band\b", cells[2]):
                dst = _pid(tok.strip().lstrip("→-> "))
                if dst and dst != pid:
                    exits.setdefault(pid, set()).add(dst)
    return pages, entries, exits, None


def compare_brief(brief: Path, pages: dict, edges: dict, home: str):
    bpages, entries, exits, err = parse_brief_map(brief)
    if err:
        print(f"\n== brief ({brief}) ==\n  {err}")
        return 1
    declared_missing = sorted(bpages - set(pages))
    site_extra = sorted(set(pages) - bpages)
    entry_missing = []
    for tgt, srcs in sorted(entries.items()):
        if tgt not in pages:
            continue
        for src in sorted(srcs):
            if (src, tgt) not in edges:
                entry_missing.append(f"{src} -> {tgt}  (declared entry, no link on {src})")
    declared_pairs = {(s, t) for t, ss in entries.items() for s in ss} | {(s, t) for s, tt in exits.items() for t in tt}
    edge_undeclared = []
    for (s, t), texts in sorted(edges.items()):
        if s in bpages and t in bpages and (s, t) not in declared_pairs:
            if (s == home and t in bpages) or t == home:
                continue  # 首页 nav 全量放、logo 回首页，是约定
            edge_undeclared.append(f"{s} -> {t}  ({texts[0][:20]!r}; not in brief map)")

    print(f"\n== brief site map ({brief.name}) ==")
    print(f"  declared pages: {len(bpages)}   site pages: {len(pages)}")
    print(f"\n== declared-missing ({len(declared_missing)}) ==")
    for k in declared_missing:
        print("  ", k, "  (brief says it exists; site/ has no file)")
    print(f"== site-extra ({len(site_extra)}) ==")
    for k in site_extra:
        print("  ", k, "  (site/ has it; brief does not declare it)")
    print(f"== entry-missing ({len(entry_missing)}) ==")
    for e in entry_missing:
        print("  ", e)
    print(f"== edge-undeclared ({len(edge_undeclared)}) ==")
    for e in edge_undeclared:
        print("  ", e)
    return 1 if (declared_missing or entry_missing or edge_undeclared) else 0


def main(root: Path, dot: bool, brief: Path | None = None, mermaid_only: bool = False, declared: bool = False):
    if declared and brief:
        bpages, entries, exits, err = parse_brief_map(brief)
        if err:
            print("```")
            print(err)
            print("```"); return 1
        nid = lambda k: k.strip("/").replace("/", "_") or "home"
        print("```mermaid")
        print("flowchart LR")
        for k in sorted(bpages):
            print(f'  {nid(k)}["{k}"]')
        for tgt, srcs in sorted(entries.items()):
            for src in sorted(srcs):
                print(f"  {nid(src)} --> {nid(tgt)}")
        for src, dsts in sorted(exits.items()):
            for dst in sorted(dsts):
                if (src, dst) not in {(a, b) for b, aa in entries.items() for a in aa}:
                    print(f"  {nid(src)} --> {nid(dst)}")
        print("```")
        return 0
    pages: dict[str, Page] = {}
    for p in sorted(root.rglob("*.html")):
        if any(part in SKIP_DIRS for part in p.relative_to(root).parts):
            continue
        if p.name.startswith("_") or "assets/" in p.as_posix():
            continue
        pg = Page(p, root)
        pages[pg.id] = pg

    # build graph
    edges: dict[tuple[str, str], list[str]] = {}
    inbound: dict[str, set[str]] = {k: set() for k in pages}
    broken: list[str] = []
    ext: set[str] = set()
    for src, pg in pages.items():
        for target, text, in_chrome in pg.links:
            if "://" in target or target.startswith("mailto:") or target.startswith("//"):
                ext.add(target)
                continue
            path, _, frag = target.partition("#")
            # normalize: /index.html -> /, /features/index.html -> /features/, /features -> /features/
            if path.endswith("/index.html"):
                path = path[: -len("index.html")]
            if path in pages:
                tgt = path
            elif path + "/" in pages:
                tgt = path + "/"
            elif path == "":
                tgt = src
            elif path.endswith("/"):
                broken.append(f"{src} -> {target}  (no such page)")
                continue
            else:
                # maybe an asset (svg/pdf) — only flag html
                if path.endswith(".html"):
                    broken.append(f"{src} -> {target}  (no such file)")
                continue
            if frag and tgt in pages and frag not in pages[tgt].ids:
                broken.append(f"{src} -> {target}  (no anchor #{frag} in {tgt})")
            if tgt != src:
                edges.setdefault((src, tgt), []).append(text)
                inbound[tgt].add(src)
            if tgt == "/" and src != "/":
                pg.back = True

    home = "/" if "/" in pages else next(iter(pages))
    if mermaid_only:
        nid = lambda k: k.strip("/").replace("/", "_") or "home"
        print("```mermaid")
        print("flowchart LR")
        for k, pg in pages.items():
            label = (pg.h1 or pg.title or k)[:24].replace('"', "'")
            print(f'  {nid(k)}["{label}<br/>{k}"]')
        seen = set()
        for (s_, t), texts in edges.items():
            if (s_, t) in seen or t == home: continue
            seen.add((s_, t))
            lbl = texts[0][:16].replace('"', "'").replace("|", "/")
            print(f'  {nid(s_)} -->|"{lbl}"| {nid(t)}')
        if too_deep:
            print("  classDef tooDeep fill:#fdd,stroke:#c00,stroke-width:2px")
            print("  class " + ",".join(nid(k) for k in too_deep) + " tooDeep")
        print("```")
        return 0
    reach: set[str] = set()
    depth: dict[str, int] = {home: 0}
    stack = [home]
    while stack:
        cur = stack.pop()
        if cur in reach:
            continue
        reach.add(cur)
        for (s, t) in edges:
            if s == cur and t not in reach:
                depth[t] = min(depth.get(t, 99), depth[cur] + 1)
                stack.append(t)

    MAX_DEPTH = 3  # 首页 = 0 级；首页 → 页 → 页 → 页 = 3 跳
    too_deep = sorted(k for k, d in depth.items() if d > MAX_DEPTH)

    orphans = [k for k in pages if k != home and not inbound[k]]
    unreachable = [k for k in pages if k not in reach]
    no_back = [k for k in pages if k != home and not pages[k].back]

    print(f"site root: {root}  pages: {len(pages)}\n")
    print("== pages ==")
    for k, pg in pages.items():
        flags = []
        if k in orphans: flags.append("ORPHAN")
        if k in unreachable: flags.append("UNREACHABLE")
        if k != home and not pg.back: flags.append("NO-BACK-LINK")
        if k in too_deep: flags.append(f"TOO-DEEP({depth[k]})")
        d = depth.get(k, "-")
        print(f"  {k:<20} depth={d!s:<2} in={len(inbound[k]):<2} out={len({t for (_, t) in edges if _ == k}):<2}  {pg.h1 or pg.title:<40} {' '.join(flags)}")
    print(f"\n== orphan ({len(orphans)}) ==")
    for k in orphans: print("  ", k)
    print(f"== unreachable from {home} ({len(unreachable)}) ==")
    for k in unreachable: print("  ", k)
    print(f"== no link back to home ({len(no_back)}) ==")
    for k in no_back: print("  ", k)
    print(f"== too deep (> {MAX_DEPTH} clicks from {home}) ({len(too_deep)}) ==")
    for k in too_deep: print("  ", k, f"  ({depth[k]} clicks)")
    print(f"== broken ({len(broken)}) ==")
    for b in broken: print("  ", b)
    print(f"== external ({len(ext)}) ==")
    for e in sorted(ext): print("  ", e)

    # mermaid
    mmd = ["flowchart LR"]
    for k, pg in pages.items():
        nid = k.strip("/").replace("/", "_") or "home"
        label = (pg.h1 or pg.title or k)[:24].replace('"', "'")
        cls = " orphan" if k in orphans else (" unreachable" if k in unreachable else "")
        mmd.append(f'  {nid}["{label}<br/>{k}"{cls}]')
    for (s, t), texts in edges.items():
        ns = s.strip("/").replace("/", "_") or "home"
        nt = t.strip("/").replace("/", "_") or "home"
        lbl = texts[0][:16].replace('"', "'").replace("|", "/")
        mmd.append(f'  {ns} -->|"{lbl}"| {nt}')
    mmd.append("  classDef orphan fill:#fdd,stroke:#c00")
    mmd.append("  classDef unreachable fill:#fee,stroke:#c60,stroke-dasharray: 5 5")
    (root / "site-map.mmd").write_text("\n".join(mmd) + "\n", encoding="utf-8")
    print(f"\nwrote {root / 'site-map.mmd'}")

    if dot:
        d = ["digraph site {", "  rankdir=LR;", '  node [shape=box, fontname="Microsoft YaHei"];']
        for k, pg in pages.items():
            nid = k.strip("/").replace("/", "_") or "home"
            color = "red" if k in orphans else ("orange" if k in unreachable else "black")
            d.append(f'  {nid} [label="{k}", color={color}];')
        for (s, t) in edges:
            ns = s.strip("/").replace("/", "_") or "home"
            nt = t.strip("/").replace("/", "_") or "home"
            d.append(f"  {ns} -> {nt};")
        d.append("}")
        (root / "site-map.dot").write_text("\n".join(d) + "\n", encoding="utf-8")
        print(f"wrote {root / 'site-map.dot'}")

    rc = 1 if (orphans or unreachable or too_deep or broken) else 0
    if brief:
        rc = max(rc, compare_brief(brief, pages, edges, home))
    return rc


if __name__ == "__main__":
    argv = sys.argv[1:]
    brief = None
    if "--brief" in argv:
        i = argv.index("--brief")
        brief = Path(argv[i + 1]) if i + 1 < len(argv) else Path("BRIEF.md")
        argv = argv[:i] + argv[i + 2:]
    args = [a for a in argv if not a.startswith("--")]
    root = Path(args[0]) if args else Path("site")
    sys.exit(main(root.resolve(), "--dot" in argv, brief.resolve() if brief else None, "--mermaid" in argv, "--declared" in argv))
