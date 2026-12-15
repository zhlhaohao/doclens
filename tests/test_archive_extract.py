"""压缩包预解压与确认解压（ADR-0137）。

覆盖：后缀判定 / 落点算名（剥最长后缀 + 自动改名）/ 预解压清点（跳过分类、
超限、路径穿越整包拒、空包）/ 解压（zip + tar 族、落点一致性 409、删包、
IO 中止保留现场、实际写入超上限）。
"""
import io
import tarfile
import threading
import zipfile
from pathlib import Path

import pytest

from doclens.config import CortexConfig
from doclens.index_manager import IndexManager
from doclens.web_v2.api import archive as archive_api
from doclens.web_v2.api._archive_ext import archive_ext, archive_kind, target_dir_name
from doclens.web_v2.api.errors import CortexAPIError
from doclens.web_v2.models.files import ExtractRequest


@pytest.fixture()
def idx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    kb = tmp_path / "kb"
    kb.mkdir()
    mgr = IndexManager.__new__(IndexManager)
    mgr.search_path = str(kb)
    mgr.index_path = str(tmp_path / "index.db")
    mgr._config = CortexConfig()
    mgr._ts = None
    mgr._needs_reload = False
    mgr._building = False
    mgr._startup_audit_done = True
    mgr._last_failed_count = 0
    mgr._sync_image_version_expectation = lambda: None
    mgr._path_map = {}
    mgr._build_cond = threading.Condition()
    mgr._reindex_lock = threading.Lock()
    # 不真的触发重索引
    mgr.trigger_background_reindex = lambda: None
    monkeypatch.setattr(archive_api, "get_index_manager", lambda: mgr)
    return mgr


def _make_zip(path: Path, files: dict[str, bytes], *, symlink: str | None = None) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)  # S_IFLNK | 0777
            zf.writestr(info, "")


def _make_tar(path: Path, files: dict[str, bytes], *, symlink: str | None = None,
              mode: str = "w") -> None:
    with tarfile.open(path, mode) as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
        if symlink:
            ti = tarfile.TarInfo(symlink)
            ti.type = tarfile.SYMTYPE
            ti.linkname = "/etc/passwd"
            tf.addfile(ti)


def _scan(idx, path: str):
    return archive_api.scan_archive(ExtractRequest(path=path), idx)


def _extract(idx, path: str, **kw):
    return archive_api.extract_archive(ExtractRequest(path=path, **kw), idx)


# ---------------------------------------------------------------------------
# 后缀判定（_archive_ext）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name,ext", [
    ("a.zip", ".zip"),
    ("a.ZIP", ".zip"),
    ("a.tar", ".tar"),
    ("a.tgz", ".tgz"),
    ("a.tar.gz", ".tar.gz"),
    ("a.tar.bz2", ".tar.bz2"),
    ("a.tar.xz", ".tar.xz"),
    ("a.rar", None),
    ("a.7z", None),
    ("a.gz", None),        # 裸 .gz 不是压缩包（只认 tar.gz）
    ("a.png", None),
    ("archive", None),
])
def test_archive_ext(name, ext):
    assert archive_ext(name) == ext


@pytest.mark.parametrize("name,kind", [
    ("a.zip", "zip"), ("a.tgz", "tar"), ("a.tar.gz", "tar"), ("a.rar", None),
])
def test_archive_kind(name, kind):
    assert archive_kind(name) == kind


@pytest.mark.parametrize("name,stem", [
    ("资料.tar.gz", "资料"),
    ("photo.tgz", "photo"),
    ("archive.tar", "archive"),
    ("data.zip", "data"),
    (".zip", ".zip"),            # 剥完为空 → 用原名
])
def test_target_dir_name(name, stem):
    assert target_dir_name(name) == stem


# ---------------------------------------------------------------------------
# 预解压：清点
# ---------------------------------------------------------------------------

def test_scan_zip_counts_and_target(idx, tmp_path: Path):
    kb = Path(idx.search_path)
    (kb / "notes").mkdir()
    _make_zip(kb / "notes" / "资料.zip", {"a.md": b"hello", "sub/b.pdf": b"%PDF"})
    res = _scan(idx, "notes/资料.zip")
    assert res.kind == "zip"
    assert res.file_count == 2
    assert res.total_bytes == len("hello") + len("%PDF")
    assert res.skipped_illegal == 0
    assert res.skipped_symlink == 0
    assert res.target_dir == "notes/资料"


def test_scan_tar_gz_target_strips_longest_ext(idx):
    kb = Path(idx.search_path)
    _make_tar(kb / "资料.tar.gz", {"x.txt": b"abc"}, mode="w:gz")
    res = _scan(idx, "资料.tar.gz")
    assert res.kind == "tar"
    assert res.file_count == 1
    assert res.target_dir == "资料"


def test_scan_tar_bz2_and_xz(idx):
    kb = Path(idx.search_path)
    _make_tar(kb / "a.tar.bz2", {"x.txt": b"abc"}, mode="w:bz2")
    _make_tar(kb / "b.tar.xz", {"y.txt": b"abc"}, mode="w:xz")
    assert _scan(idx, "a.tar.bz2").file_count == 1
    assert _scan(idx, "b.tar.xz").file_count == 1


def test_scan_target_autorenamed_when_exists(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "资料.zip", {"a.md": b"x"})
    (kb / "资料").mkdir()
    (kb / "资料(1)").mkdir()
    assert _scan(idx, "资料.zip").target_dir == "资料(2)"


def test_scan_zip_skips_symlink_and_illegal_names(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {
        "ok.md": b"x",
        "bad:name.md": b"x",     # Windows 非法字符
        "CON.md": b"x",          # 保留名带扩展名
        "trailing.": b"x",       # 尾部点（Windows 会静默剥掉）
    }, symlink="link.md")
    res = _scan(idx, "a.zip")
    assert res.file_count == 1
    assert res.skipped_illegal == 3
    assert res.skipped_symlink == 1


def test_scan_tar_skips_symlink_and_hardlink(idx):
    kb = Path(idx.search_path)
    with tarfile.open(kb / "a.tar", "w") as tf:
        ti = tarfile.TarInfo("ok.md"); ti.size = 1
        tf.addfile(ti, io.BytesIO(b"x"))
        ti = tarfile.TarInfo("sym"); ti.type = tarfile.SYMTYPE; ti.linkname = "ok.md"
        tf.addfile(ti)
        ti = tarfile.TarInfo("hard"); ti.type = tarfile.LNKTYPE; ti.linkname = "ok.md"
        tf.addfile(ti)
    res = _scan(idx, "a.tar")
    assert res.file_count == 1
    assert res.skipped_symlink == 2


@pytest.mark.parametrize("evil", ["../evil.md", "a/../../evil.md", "/abs/evil.md", "C:/evil.md"])
def test_scan_zip_rejects_path_traversal(idx, evil):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"ok.md": b"x", evil: b"x"})
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "a.zip")
    assert ei.value.status == 400 and ei.value.code == "UNSAFE_ARCHIVE"


def test_scan_tar_rejects_path_traversal(idx):
    kb = Path(idx.search_path)
    _make_tar(kb / "a.tar", {"../evil.md": b"x"})
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "a.tar")
    assert ei.value.code == "UNSAFE_ARCHIVE"


def test_scan_rejects_too_many_entries(idx, monkeypatch):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {f"f{i}.txt": b"" for i in range(10)})
    monkeypatch.setattr(archive_api, "_MAX_ARCHIVE_ENTRIES", 5)
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "a.zip")
    assert ei.value.status == 413 and ei.value.code == "ARCHIVE_TOO_LARGE"


def test_scan_rejects_declared_size_over_limit(idx, monkeypatch):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"big.bin": b"\0" * 1000})
    monkeypatch.setattr(archive_api, "_MAX_UNCOMPRESSED_BYTES", 500)
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "a.zip")
    assert ei.value.status == 413 and ei.value.code == "ARCHIVE_TOO_LARGE"


def test_scan_rejects_all_skipped(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"bad:name.md": b"x"}, symlink="l")
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "a.zip")
    assert ei.value.code == "ARCHIVE_EMPTY"


def test_scan_rejects_bad_zip(idx):
    kb = Path(idx.search_path)
    (kb / "a.zip").write_bytes(b"not a zip")
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "a.zip")
    assert ei.value.status == 400 and ei.value.code == "BAD_ARCHIVE"


def test_scan_rejects_bad_tar(idx):
    kb = Path(idx.search_path)
    (kb / "a.tar").write_bytes(b"not a tar")
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "a.tar")
    assert ei.value.code == "BAD_ARCHIVE"


def test_scan_rejects_non_archive_and_missing(idx):
    kb = Path(idx.search_path)
    (kb / "a.rar").write_bytes(b"x")
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "a.rar")
    assert ei.value.code == "NOT_ARCHIVE"
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "nope.zip")
    assert ei.value.status == 404


def test_scan_rejects_absolute_path(idx):
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, "C:/x/a.zip")
    assert ei.value.status == 400


def test_scan_does_not_write_disk(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"a.md": b"x"})
    _scan(idx, "a.zip")
    assert not (kb / "a").exists()
    assert sorted(p.name for p in kb.iterdir()) == ["a.zip"]


# ---------------------------------------------------------------------------
# 解压
# ---------------------------------------------------------------------------

def test_extract_zip_to_fresh_target(idx):
    kb = Path(idx.search_path)
    (kb / "notes").mkdir()
    _make_zip(kb / "notes" / "资料.zip", {"a.md": b"hello", "sub/b.txt": b"world"})
    res = _extract(idx, "notes/资料.zip")
    assert res.target_dir == "notes/资料"
    assert res.extracted == 2
    assert res.bytes_written == len("hello") + len("world")
    assert (kb / "notes" / "资料" / "a.md").read_bytes() == b"hello"
    assert (kb / "notes" / "资料" / "sub" / "b.txt").read_bytes() == b"world"
    assert (kb / "notes" / "资料.zip").exists()  # 压缩包保留
    assert res.deleted_archive is False


def test_extract_tar_gz_and_keeps_nested_archive_as_file(idx):
    kb = Path(idx.search_path)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("inner.txt", b"nested")
    _make_tar(kb / "outer.tgz", {"readme.md": b"top", "nested.zip": inner.getvalue()}, mode="w:gz")
    res = _extract(idx, "outer.tgz")
    assert res.extracted == 2
    assert (kb / "outer" / "nested.zip").exists()
    assert not (kb / "outer" / "nested").exists()  # 不递归解压


def test_extract_autorenamed_target_matches_scan(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"x.md": b"1"})
    (kb / "a").mkdir()
    (kb / "a" / "keep.txt").write_text("old", encoding="utf-8")
    s = _scan(idx, "a.zip")
    assert s.target_dir == "a(1)"
    res = _extract(idx, "a.zip", expected_target=s.target_dir)
    assert res.target_dir == "a(1)"
    assert (kb / "a" / "keep.txt").read_text(encoding="utf-8") == "old"  # 永不覆盖
    assert (kb / "a(1)" / "x.md").exists()


def test_extract_target_changed_409(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"x.md": b"1"})
    s = _scan(idx, "a.zip")
    (kb / "a").mkdir()  # 窗口期有人建了同名目录
    with pytest.raises(CortexAPIError) as ei:
        _extract(idx, "a.zip", expected_target=s.target_dir)
    assert ei.value.status == 409 and ei.value.code == "TARGET_CHANGED"
    assert not (kb / "a" / "x.md").exists()  # 没往旧目录写


def test_extract_delete_archive_only_on_success(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"x.md": b"1"})
    res = _extract(idx, "a.zip", delete_archive=True)
    assert res.deleted_archive is True
    assert not (kb / "a.zip").exists()
    assert (kb / "a" / "x.md").exists()


def test_extract_skips_symlink_and_illegal(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"ok.md": b"x", "bad:name.md": b"x"}, symlink="link.md")
    res = _extract(idx, "a.zip")
    assert res.extracted == 1
    assert res.skipped_illegal == 1
    assert res.skipped_symlink == 1
    assert (kb / "a" / "ok.md").exists()
    assert not (kb / "a" / "bad:name.md").exists()
    assert not (kb / "a" / "link.md").exists()


def test_extract_aborts_on_io_error_keeps_partial(idx, monkeypatch):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"one.md": b"1", "two.md": b"2", "three.md": b"3"})
    real_open_dest = archive_api._open_dest

    def flaky_open_dest(dest: Path):
        if dest.name == "two.md":
            raise OSError(28, "No space left on device")
        return real_open_dest(dest)

    monkeypatch.setattr(archive_api, "_open_dest", flaky_open_dest)
    with pytest.raises(CortexAPIError) as ei:
        _extract(idx, "a.zip")
    assert ei.value.status == 500 and ei.value.code == "EXTRACT_ABORTED"
    assert "已解出 1 个文件" in ei.value.detail
    assert (kb / "a" / "one.md").exists()      # 保留现场
    assert not (kb / "a" / "three.md").exists()  # 没继续
    assert (kb / "a.zip").exists()             # 压缩包保留


def test_extract_actual_size_over_limit_aborts(idx, monkeypatch):
    """声明值伪造（zip 条目头声明小、实际大）→ 实际写入计量兜底。

    构造：scan 阶段阈值放宽让声明值通过，extract 阶段阈值收窄到只能容纳
    一个文件——第二个文件写到一半超限中止，保留第一个。
    """
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"a.bin": b"\0" * 100, "b.bin": b"\0" * 100})
    # 让 _plan 的声明值检查放行（把声明值累计结果当作不超限）
    monkeypatch.setattr(archive_api, "_MAX_UNCOMPRESSED_BYTES", 10_000)
    real_plan = archive_api._plan

    def plan_then_tighten(entries, full, base):
        out = real_plan(entries, full, base)
        monkeypatch.setattr(archive_api, "_MAX_UNCOMPRESSED_BYTES", 150)
        return out

    monkeypatch.setattr(archive_api, "_plan", plan_then_tighten)
    with pytest.raises(CortexAPIError) as ei:
        _extract(idx, "a.zip")
    assert ei.value.status == 413 and ei.value.code == "ARCHIVE_TOO_LARGE"
    assert "已解出 1 个文件" in ei.value.detail
    assert (kb / "a" / "a.bin").exists()
    assert (kb / "a.zip").exists()


def test_scan_rejects_data_dir(idx):
    from doclens.config import data_dirname
    kb = Path(idx.search_path)
    dd = kb / data_dirname()
    dd.mkdir(exist_ok=True)
    _make_zip(dd / "a.zip", {"x.md": b"1"})
    with pytest.raises(CortexAPIError) as ei:
        _scan(idx, f"{data_dirname()}/a.zip")
    assert ei.value.status == 403
    with pytest.raises(CortexAPIError) as ei:
        _extract(idx, f"{data_dirname()}/a.zip")
    assert ei.value.status == 403


# ---------------------------------------------------------------------------
# 单一顶层目录剥除（ADR-0137 §3 修订：两层同名目录问题）
# ---------------------------------------------------------------------------

def test_strip_single_top_dir_zip(idx):
    """归档工具把文件夹整个打进去：剥掉顶层，文件直接落落点根下。"""
    kb = Path(idx.search_path)
    _make_zip(kb / "doclens.com.cn_nginx.zip", {
        "doclens.com.cn_nginx/": b"",
        "doclens.com.cn_nginx/doclens.com.cn.key": b"KEY",
        "doclens.com.cn_nginx/doclens.com.cn.csr": b"CSR",
    })
    res = _extract(idx, "doclens.com.cn_nginx.zip")
    assert res.extracted == 2
    assert res.target_dir == "doclens.com.cn_nginx"
    assert (kb / "doclens.com.cn_nginx" / "doclens.com.cn.key").read_bytes() == b"KEY"
    assert not (kb / "doclens.com.cn_nginx" / "doclens.com.cn_nginx").exists()


def test_strip_single_top_dir_tar_gz_with_nested_subdir(idx):
    """顶层目录下还有子目录：只剥一层，子目录结构保留。"""
    kb = Path(idx.search_path)
    _make_tar(kb / "site.tgz", {
        "site/docs/a.md": b"A",
        "site/docs/deep/b.md": b"B",
        "site/readme.md": b"R",
    }, mode="w:gz")
    res = _extract(idx, "site.tgz")
    assert res.extracted == 3
    assert (kb / "site" / "readme.md").exists()
    assert (kb / "site" / "docs" / "a.md").exists()
    assert (kb / "site" / "docs" / "deep" / "b.md").exists()
    assert not (kb / "site" / "site").exists()


def test_strip_target_name_from_archive_not_top_dir(idx):
    """落点名取自压缩包名，与包内顶层目录名无关。"""
    kb = Path(idx.search_path)
    _make_zip(kb / "certs.zip", {"doclens.com.cn_nginx/x.key": b"K"})
    res = _extract(idx, "certs.zip")
    assert res.target_dir == "certs"
    assert (kb / "certs" / "x.key").exists()


def test_no_strip_when_multiple_top_level_items(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"top/x.md": b"1", "loose.md": b"2"})
    res = _extract(idx, "a.zip")
    assert (kb / "a" / "top" / "x.md").exists()
    assert (kb / "a" / "loose.md").exists()


def test_no_strip_when_single_top_level_file(idx):
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {"only.md": b"1"})
    _extract(idx, "a.zip")
    assert (kb / "a" / "only.md").exists()


def test_strip_keeps_skip_accounting(idx):
    """剥顶层后跳过判定仍按文件名走，解压时按原始路径找成员。"""
    kb = Path(idx.search_path)
    _make_zip(kb / "a.zip", {
        "top/ok.md": b"1",
        "top/bad:name.md": b"2",
    }, symlink="top/link.md")
    res = _extract(idx, "a.zip")
    assert res.extracted == 1
    assert res.skipped_illegal == 1
    assert res.skipped_symlink == 1
    assert (kb / "a" / "ok.md").exists()
    assert not (kb / "a" / "bad:name.md").exists()
    assert not (kb / "a" / "link.md").exists()
