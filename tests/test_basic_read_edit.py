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
    """~11000 当量词的 md：3 个 ### 节，每节 ~5000 词，围栏内藏一个伪标题。"""
    para = ("word " * 5000).strip()  # 5000 词
    body = (
        "# Title\n\n"
        "## Section A\n\n"
        f"### A1\n\n{para}\n\n"
        "```bash\n# not a heading\n```\n\n"
        "### A2\n\n" + ("x" * 2000) + "\n\n"
        "## Section B\n\n"
        f"### B1\n\n{para}\n\n"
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
    """显式 limit 是模型自己开的窗，不触发摘要，走原逻辑。"""
    _write_big_md(workdir)
    out = run_read("big.md", workdir, limit=3)
    assert out == "1\t# Title\n2\t\n3\t## Section A"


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
