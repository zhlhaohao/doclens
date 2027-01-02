"""read_file / edit_file 工具行为测试（ADR-0024）。

覆盖：
- read_file：行号前缀格式（行号<TAB>内容，1-based）、offset/limit 按行分块、
  空文件、offset 越界、字符预算截断与续读提示
- edit_file：唯一匹配替换、非唯一报错、replace_all 全替换、文本不存在报错
"""

from pathlib import Path

import pytest

from planify.tools import basic
from planify.tools.basic import run_edit, run_read


@pytest.fixture
def workdir(tmp_path) -> Path:
    return tmp_path


@pytest.fixture
def sample(workdir) -> Path:
    p = workdir / "a.txt"
    p.write_text("第一行\nsecond line\n第三行\n", encoding="utf-8")
    return p


# -------------------- read_file --------------------


def test_read_full_with_line_numbers(workdir, sample):
    out = run_read("a.txt", workdir)
    assert out == "1\t第一行\n2\tsecond line\n3\t第三行"


def test_read_offset_limit(workdir, sample):
    out = run_read("a.txt", workdir, offset=2, limit=1)
    assert out == "2\tsecond line"


def test_read_offset_to_eof(workdir, sample):
    out = run_read("a.txt", workdir, offset=3)
    assert out == "3\t第三行"


def test_read_limit_clamps_at_eof(workdir, sample):
    out = run_read("a.txt", workdir, offset=2, limit=99)
    assert out == "2\tsecond line\n3\t第三行"


def test_read_offset_beyond_eof(workdir, sample):
    out = run_read("a.txt", workdir, offset=10)
    assert "超出文件范围" in out
    assert "共 3 行" in out


def test_read_empty_file(workdir):
    (workdir / "empty.txt").write_text("", encoding="utf-8")
    out = run_read("empty.txt", workdir)
    assert "文件为空" in out


def test_read_truncation_with_resume_hint(workdir, monkeypatch):
    monkeypatch.setattr(basic, "READ_FILE_MAX_WORDS", 30)
    lines = [f"line-{i:03d}-abcdefghij" for i in range(1, 21)]
    (workdir / "big.txt").write_text("\n".join(lines), encoding="utf-8")

    out = run_read("big.txt", workdir)
    assert "内容已截断" in out
    assert "共 20 行" in out
    assert "使用 offset=" in out

    # 续读提示的 offset 正好接续已显示行
    import re

    m = re.search(r"已显示第 1-(\d+) 行.*使用 offset=(\d+)", out)
    assert m is not None
    shown_end, next_offset = int(m.group(1)), int(m.group(2))
    assert next_offset == shown_end + 1

    # 续读能拿到下一行
    out2 = run_read("big.txt", workdir, offset=next_offset, limit=1)
    assert out2.startswith(f"{next_offset}\tline-")


def test_read_explicit_limit_no_hint(workdir):
    """显式 limit 是调用方自己开的窗，不附截断提示（对齐 Claude Code）。"""
    (workdir / "b.txt").write_text("a\nb\nc\nd\n", encoding="utf-8")
    out = run_read("b.txt", workdir, limit=2)
    assert out == "1\ta\n2\tb"


def test_read_no_truncation_marker_when_complete(workdir, sample):
    out = run_read("a.txt", workdir)
    assert "内容已截断" not in out


# -------------------- read_file: 超长 Markdown 结构摘要 --------------------


def _write_big_md(workdir: Path, name="big.md") -> Path:
    """~13000 当量词的 md：4 个叶子节（每节 ~5000 词 / 2000 字符块），围栏内藏一个伪标题。
    叶子节数须 ≥ MD_OUTLINE_MIN_LEAVES(4)，否则摘要被视为「层次不足」不附。"""
    para = ("word " * 5000).strip()  # 5000 词
    body = (
        "# Title\n\n"
        "## Section A\n\n"
        f"### A1\n\n{para}\n\n"
        "```bash\n# not a heading\n```\n\n"
        "### A2\n\n" + ("x" * 2000) + "\n\n"
        "## Section B\n\n"
        f"### B1\n\n{para}\n\n"
        "### B2\n\n" + ("y" * 2000) + "\n\n"
        "## Section C\n\n"
        f"### C1\n\n{para}\n\n"
    )
    p = workdir / name
    p.write_text(body, encoding="utf-8")
    return p


def test_read_big_md_returns_outline(workdir):
    _write_big_md(workdir)
    out = run_read("big.md", workdir)
    assert out.startswith("[Markdown 结构摘要] big.md")
    assert "# Title" in out and "## Section A" in out and "### A2" in out
    assert "(L" in out and "行, ~" in out          # 叶子节附行范围与词量
    assert "not a heading" not in out               # 围栏内的 # 不算标题
    assert "word word" not in out                   # 正文不进摘要
    assert "内容已截断" not in out                  # 不是预算截断路径


def test_read_big_md_with_limit_reads_body(workdir):
    """带 offset/limit 的大 md：正文照常返回，且无 session_id 时每次都在前面附标题树（对齐代码骨架约定）。"""
    _write_big_md(workdir)
    out = run_read("big.md", workdir, limit=3)
    assert out.startswith("[Markdown 结构摘要] big.md")
    assert "## Section A" in out and "word word" not in out   # 摘要只有标题，无正文
    assert out.endswith("--- 以下为本次读取内容（L1–3）---\n1\t# Title\n2\t\n3\t## Section A")


def test_read_big_md_session_first_window_prepends_outline_once(workdir):
    """有 session_id 时：同会话首次带窗读附标题树，第二次不附；文件改后重附。"""
    from planify.skills.access_state import reset_current_session_id, set_current_session_id

    _write_big_md(workdir)
    token = set_current_session_id("sess-md-outline-1")
    try:
        out1 = run_read("big.md", workdir, offset=19, limit=2)
        assert out1.startswith("[Markdown 结构摘要] big.md")
        assert out1.endswith("--- 以下为本次读取内容（L19–20）---\n19\t### B1\n20\t")

        out2 = run_read("big.md", workdir, offset=1, limit=2)
        assert "结构摘要" not in out2
        assert out2 == "1\t# Title\n2\t"
    finally:
        reset_current_session_id(token)


def test_read_small_md_with_limit_not_affected(workdir):
    """未超词量阈值的小 md 带窗读不附摘要（「必须是大文件」）。"""
    (workdir / "mid.md").write_text("# A\n\n" + ("hello " * 2000).strip() + "\n", encoding="utf-8")
    out = run_read("mid.md", workdir, offset=1, limit=2)
    assert "结构摘要" not in out
    assert out == "1\t# A\n2\t"


def test_read_big_md_without_headings_with_limit_reads_body(workdir):
    """超阈值但无标题的 md 无法定位，带窗读不附摘要。"""
    (workdir / "nohead.md").write_text(("word " * 9000).strip() + "\n", encoding="utf-8")
    out = run_read("nohead.md", workdir, offset=1, limit=1)
    assert "结构摘要" not in out
    assert out.startswith("1\tword word")


def test_read_big_md_few_leaf_sections_no_outline(workdir):
    """超阈值但叶子节 < 4：摘要无定位价值，带窗读不附；无参读也退回预算截断整读。"""
    body = "# Only Title\n\n" + ("word " * 9000).strip() + "\n"
    (workdir / "flat.md").write_text(body, encoding="utf-8")
    win = run_read("flat.md", workdir, offset=3, limit=2)
    assert "结构摘要" not in win
    assert win.startswith("3\tword word")
    full = run_read("flat.md", workdir)
    assert "结构摘要" not in full
    assert full.startswith("1\t# Only Title")   # 退回正常整读


def test_read_big_md_heading_per_line_no_outline(workdir):
    """超阈值且每行一个标题：标题树 ≈ 全文翻版，不附；无参读退回正常整读。"""
    # 每行 "## 第 N 节" + 几个短词，凑够 8000+ 当量词：标题密度 100%
    body = "\n".join(f"## 第{i}节 word word word word" for i in range(1500)) + "\n"
    (workdir / "dense.md").write_text(body, encoding="utf-8")
    win = run_read("dense.md", workdir, offset=500, limit=2)
    assert "结构摘要" not in win
    assert win.startswith("500\t## 第499节")
    full = run_read("dense.md", workdir)
    assert "结构摘要" not in full
    assert full.startswith("1\t## 第0节")


def test_read_big_non_md_not_affected(workdir):
    _write_big_md(workdir, "big.txt")
    out = run_read("big.txt", workdir)
    assert "[Markdown 结构摘要]" not in out
    assert out.startswith("1\t# Title")


def test_read_big_md_outline_is_fast(workdir):
    import time

    _write_big_md(workdir)
    t0 = time.perf_counter()
    run_read("big.md", workdir)
    assert time.perf_counter() - t0 < 0.5


def test_read_small_md_not_affected(workdir):
    (workdir / "small.md").write_text("# A\n\nhello\n", encoding="utf-8")
    assert run_read("small.md", workdir) == "1\t# A\n2\t\n3\thello"


# -------------------- read_file: 二进制守卫（2026-12-15）--------------------


def _fake_png(width=16, height=16) -> bytes:
    """最小合法 PNG 签名 + IHDR + 若干 IDAT 乱码，不含真实图像数据。"""
    import struct
    import zlib

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">II5B", width, height, 8, 2, 0, 0, 0)
    chunk = b"IHDR" + ihdr
    ihdr_chunk = struct.pack(">I", len(ihdr)) + chunk + struct.pack(">I", zlib.crc32(chunk))
    idat_payload = bytes(range(256)) * 64  # 含 NUL 的伪压缩数据
    chunk = b"IDAT" + idat_payload
    idat_chunk = struct.pack(">I", len(idat_payload)) + chunk + struct.pack(">I", zlib.crc32(chunk))
    return sig + ihdr_chunk + idat_chunk


def test_read_binary_png_rejected_with_hint(workdir):
    """起因回归：编排者对生成图调 read_file，3×80 万字符乱码把 GLM 顶到 400。"""
    (workdir / "pic.png").write_bytes(_fake_png())
    out = run_read("pic.png", workdir)
    assert out.startswith("（pic.png 是二进制文件")
    assert "inspect_image" in out
    assert "read_document" not in out
    assert len(out) < 400


@pytest.mark.parametrize("ext", [".jpg", ".jpeg", ".webp", ".gif", ".bmp"])
def test_read_binary_image_exts_route_to_inspect_image(workdir, ext):
    # 扩展名判据优先于内容：即便文件体是文本也拒读，避免模型误读
    (workdir / f"img{ext}").write_bytes(b"\x00\x01\x02\x03")
    out = run_read(f"img{ext}", workdir)
    assert "inspect_image" in out
    assert out.startswith("（")


@pytest.mark.parametrize("ext", [".pdf", ".docx", ".pptx", ".xlsx", ".epub"])
def test_read_binary_doc_exts_route_to_read_document(workdir, ext):
    (workdir / f"doc{ext}").write_bytes(b"\x00\x01\x02\x03")
    out = run_read(f"doc{ext}", workdir)
    assert "read_document" in out
    assert "inspect_image" not in out


def test_read_binary_by_nul_sniff_without_known_ext(workdir):
    """未知扩展名但内容含 NUL → 通用嗅探拒读，指路 bash。"""
    (workdir / "blob.dat").write_bytes(b"hello\x00world" + b"\x00" * 100)
    out = run_read("blob.dat", workdir)
    assert "是二进制文件" in out
    assert "bash" in out


def test_read_binary_sniff_only_looks_at_head(workdir):
    """NUL 只嗅探文件头 8KB：8KB 之后才出现 NUL 的文件视为文本（与 git 同口径）。"""
    (workdir / "late_nul.txt").write_bytes(b"a" * 9000 + b"\x00" + b"b" * 10)
    out = run_read("late_nul.txt", workdir)
    assert out.startswith("1\taaaa")


def test_read_text_with_utf8_cjk_not_binary(workdir):
    """中文 / emoji 文本不含 NUL，不被误判。"""
    (workdir / "zh.txt").write_text("你好，世界 🌍\n第二行\n", encoding="utf-8")
    out = run_read("zh.txt", workdir)
    assert out == "1\t你好，世界 🌍\n2\t第二行"


def test_read_binary_guard_honors_explicit_offset_limit(workdir):
    """带 offset/limit 也拒读——模型想「只读几行」绕过守卫同样不行。"""
    (workdir / "pic.png").write_bytes(_fake_png())
    out = run_read("pic.png", workdir, offset=1, limit=5)
    assert "是二进制文件" in out


def test_read_empty_binary_ext_file_still_rejected(workdir):
    """空 .png：扩展名判据生效（size 0），不因 sniff 为空而放行。"""
    (workdir / "empty.png").write_bytes(b"")
    out = run_read("empty.png", workdir)
    assert "inspect_image" in out


# -------------------- read_file: 字符数硬上限兜底（2026-12-15）--------------------


def test_read_char_cap_truncates_single_huge_line(workdir, monkeypatch):
    """无空白超长行：词预算失效（1 行 = 1 词），字符上限兜底截断并给续读提示。"""
    monkeypatch.setattr(basic, "READ_FILE_MAX_CHARS", 1000)
    # 一行 5000 字符无空白 → 词预算只算几个词，但字符数触顶
    (workdir / "huge.txt").write_text("x" * 5000 + "\n" + "second\n", encoding="utf-8")
    out = run_read("huge.txt", workdir)
    assert "内容已截断" in out
    assert len(out) < 1500  # 不允许把 5000 字符整行放出去
    assert "共 2 行" in out


def test_read_char_cap_untouched_for_normal_text(workdir):
    """正常中英文文本先触词预算（或根本不触），字符上限不改变既有行为。"""
    text = "\n".join(f"line {i} content here" for i in range(200))
    (workdir / "normal.txt").write_text(text, encoding="utf-8")
    out = run_read("normal.txt", workdir)
    assert out.startswith("1\tline 0 content here")
    assert "内容已截断" not in out


# -------------------- read_file: py/ts 签名摘要 --------------------


def _pad(src: str, target_lines: int = 520) -> str:
    """把源码补到超过 CODE_OUTLINE_THRESHOLD_LINES 行（尾部加注释行）。"""
    n = src.count("\n")
    return src + "\n" + "# padding\n" * max(0, target_lines - n)


def _write_big(workdir: Path, name: str, src: str) -> None:
    (workdir / name).write_text(_pad(src), encoding="utf-8")


def test_read_big_py_returns_outline(workdir):
    src = (
        "import os\n\n"
        "def helper(a, b):\n"
        "    return a + b\n\n"
        "@dataclass\n"
        "class Foo(Base):\n"
        "    x: int = 0\n\n"
        "    def method(self):\n"
        "        pass\n\n"
        "    @property\n"
        "    def prop(self):\n"
        "        return 1\n\n"
        "    async def run(self):\n"
        "        pass\n\n"
        "async def top_async():\n"
        "    pass\n"
    )
    _write_big(workdir, "big.py", src)
    out = run_read("big.py", workdir)
    assert out.startswith("[Python 结构摘要] big.py")
    assert "def helper(...)" in out
    assert "@dataclass class Foo(Base)" in out
    assert "    def method(...)" in out          # 方法缩进一级
    assert "    @property def prop(...)" in out
    assert "    async def run(...)" in out
    assert "async def top_async(...)" in out
    assert "x: int = 0" not in out               # 字段不列
    assert "return a + b" not in out             # 函数体不进摘要
    # 行范围：helper 到 dataclass 前一行
    import re

    m = re.search(r"def helper\(\.\.\.\)\s+\(L(\d+)–(\d+)\)", out)
    assert m and m.group(1) == "3" and m.group(2) == "4"


def test_read_big_py_with_limit_reads_body(workdir):
    _write_big(workdir, "big.py", "def a():\n    pass\n")
    out = run_read("big.py", workdir, limit=2)
    assert "[Python 结构摘要]" in out  # 无 session_id 时每次带窗读均附骨架
    assert out.endswith("--- 以下为本次读取内容（L1–2）---\n1\tdef a():\n2\t    pass")


def test_read_small_py_not_affected(workdir):
    (workdir / "small.py").write_text("def a():\n    pass\n", encoding="utf-8")
    assert "结构摘要" not in run_read("small.py", workdir)


def test_read_big_py_syntax_error_falls_back(workdir):
    """ast 解析失败 → 退回原逻辑（预算截断），不报错。"""
    _write_big(workdir, "bad.py", "def broken(:\n    pass\n")
    out = run_read("bad.py", workdir)
    assert "结构摘要" not in out
    assert out.startswith("1\tdef broken(:")


def test_read_big_ts_returns_outline(workdir):
    src = (
        "import { LitElement } from 'lit';\n\n"
        "export function applyEvent(ev) {\n  return ev;\n}\n\n"
        "interface State {\n  x: number;\n}\n\n"
        "const CONFIG = { a: 1 };\n\n"
        "@customElement('x-view')\n"
        "export class XView extends LitElement {\n"
        "  static readonly KEY = 'k';\n\n"
        "  @state() private draft = '';\n\n"
        "  private _ops = new Controller(this, {\n    onChange: () => this._run(),\n  });\n\n"
        "  async run() {\n    if (x) {\n      this.y = 1;\n    }\n  }\n\n"
        "  render() {\n    return html`<div></div>`;\n  }\n\n"
        "  connectedCallback() {\n    super.connectedCallback();\n  }\n"
        "}\n"
    )
    _write_big(workdir, "big.ts", src)
    out = run_read("big.ts", workdir)
    assert out.startswith("[TypeScript 结构摘要] big.ts")
    assert "function applyEvent" in out
    assert "interface State" in out
    assert "const CONFIG" in out
    assert "@customElement('x-view') class XView" in out
    assert "    static readonly KEY" in out
    assert "    @state private draft" in out
    assert "    private _ops" in out
    assert "    async run" in out
    assert "    render" in out
    assert "    connectedCallback" in out
    # 噪声：对象字面量回调、控制流、interface 字段、函数体不进摘要
    assert "onChange" not in out
    assert "if (" not in out
    assert "x: number" not in out
    assert "return html" not in out


def test_read_big_ts_with_offset_reads_body(workdir):
    _write_big(workdir, "big.ts", "export const A = 1;\n")
    out = run_read("big.ts", workdir, offset=1, limit=1)
    assert out.endswith("--- 以下为本次读取内容（L1–1）---\n1\texport const A = 1;")


def test_read_big_code_session_first_window_prepends_outline_once(workdir):
    """有 session_id 时：同会话首次带窗读附骨架，第二次不附；别的会话仍附；mtime 变了再附。"""
    from planify.skills.access_state import (
        reset_current_session_id,
        set_current_session_id,
    )

    src = "def target_func():\n" + "".join(f"    x{i} = {i}\n" for i in range(520)) + "\n    return 1\n"
    (workdir / "big.py").write_text(src, encoding="utf-8")

    token = set_current_session_id("sess-outline-1")
    try:
        out1 = run_read("big.py", workdir, offset=522, limit=2)
        assert out1.startswith("[Python 结构摘要] big.py")
        assert "def target_func(...)" in out1
        assert out1.endswith("--- 以下为本次读取内容（L522–523）---\n522\t\n523\t    return 1")

        out2 = run_read("big.py", workdir, offset=1, limit=5)
        assert "结构摘要" not in out2
        assert out2.startswith("1\tdef target_func():")

        # 文件被修改（mtime 变化）后再读 → 重新附骨架
        import os

        st = (workdir / "big.py").stat()
        os.utime(workdir / "big.py", ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        out3 = run_read("big.py", workdir, offset=1, limit=1)
        assert "[Python 结构摘要]" in out3
    finally:
        reset_current_session_id(token)

    token = set_current_session_id("sess-outline-2")
    try:
        out_other = run_read("big.py", workdir, offset=2, limit=2)
        assert "[Python 结构摘要]" in out_other
    finally:
        reset_current_session_id(token)


def test_read_code_outline_is_fast(workdir):
    import time

    _write_big(workdir, "big.py", "def f():\n    pass\n")
    _write_big(workdir, "big.ts", "export class A {\n  m() {}\n}\n")
    t0 = time.perf_counter()
    run_read("big.py", workdir)
    run_read("big.ts", workdir)
    assert time.perf_counter() - t0 < 0.5


# -------------------- edit_file --------------------


def test_edit_unique_match(workdir, sample):
    out = run_edit("a.txt", "second line", "2nd line", workdir)
    assert out == "Edited a.txt"
    assert sample.read_text(encoding="utf-8") == "第一行\n2nd line\n第三行\n"


def test_edit_non_unique_rejected(workdir):
    (workdir / "dup.txt").write_text("foo\nbar\nfoo\n", encoding="utf-8")
    out = run_edit("dup.txt", "foo", "baz", workdir)
    assert out.startswith("Error:")
    assert "不唯一" in out
    assert "replace_all" in out
    # 文件未被改动
    assert (workdir / "dup.txt").read_text(encoding="utf-8") == "foo\nbar\nfoo\n"


def test_edit_replace_all(workdir):
    p = workdir / "dup.txt"
    p.write_text("foo\nbar\nfoo\n", encoding="utf-8")
    out = run_edit("dup.txt", "foo", "baz", workdir, replace_all=True)
    assert "替换 2 处" in out
    assert p.read_text(encoding="utf-8") == "baz\nbar\nbaz\n"


def test_edit_text_not_found(workdir, sample):
    out = run_edit("a.txt", "不存在的内容", "x", workdir)
    assert out.startswith("Error:")
    assert "not found" in out


def test_edit_line_number_prefix_not_required(workdir, sample):
    """old_text 用 read_file 输出剥掉行号前缀后的内容即可匹配。"""
    read_out = run_read("a.txt", workdir, offset=2, limit=1)
    content_after_prefix = read_out.split("\t", 1)[1]
    out = run_edit("a.txt", content_after_prefix, "replaced", workdir)
    assert out == "Edited a.txt"
