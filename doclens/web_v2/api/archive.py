"""POST /api/files/archive/scan · POST /api/files/extract — 压缩包预解压与确认解压（ADR-0137）。

流程：upload 落盘（响应带 ``archive`` 标记）→ scan 只读清点（文件数 /
解压后大小 / 跳过分类 / 落点目录名）→ 用户确认 → extract 同步解压。

落点 = 压缩包所在目录 + 同名子目录（剥最长已知压缩后缀），已存在自动
``(1)(2)…`` 改名，**永不覆盖**。scan 算出的落点名与确认绑定，extract
重算不一致则中止（``TARGET_CHANGED``）。

信任边界（与 skills_installer 同一组数字）：解压后 200MB / 5000 条目，
声明值 + 实际写入双重计量；路径穿越整包拒绝；符号链接跳过；IO 失败中止、
保留已解出文件、不回滚。
"""
import logging
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Optional

from fastapi import APIRouter, Depends

from doclens.config import data_dirname
from doclens.index_manager import IndexManager
from doclens.web_v2.api._archive_ext import archive_ext, archive_kind, is_zip_ext, target_dir_name
from doclens.web_v2.api.errors import CortexAPIError
from doclens.web_v2.api.files import posix_rel, trigger_reindex_safely
from doclens.web_v2.api.files_browse import assert_writable_scope
from doclens.web_v2.deps import get_index_manager
from doclens.web_v2.models.files import (
    ArchiveScanResponse,
    ExtractRequest,
    ExtractResponse,
)
from doclens.web_v2.path_safety import RESERVED_WIN_NAMES, safe_resolve, validate_name

logger = logging.getLogger(__name__)
router = APIRouter()

# 复用 skills_installer 的 zip bomb 三上限（AP-38）——全仓同一组数字
_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024   # 解压后总字节上限
_MAX_ARCHIVE_ENTRIES = 5000                    # 条目数上限


def _is_illegal_name(name: str) -> bool:
    """条目文件名在本系统是否非法——与单文件上传同一口径（validate_name），
    另加「保留名带扩展名」（``CON.md`` ``NUL.txt``）——Windows 对带扩展名的
    保留名同样拒建，validate_name 只比对整名所以漏掉，这里补上。

    只检**文件名部分**（条目路径最后一段），目录段另算。控制字符 / 非法
    字符 / Windows 保留名都算。返回 bool 不抛，供清点阶段累计。
    """
    try:
        validate_name(name)
    except CortexAPIError:
        return True
    if name.split(".", 1)[0].strip().upper() in RESERVED_WIN_NAMES:
        return True
    # 尾部空格或点：Windows 会静默剥掉，导致解出的名字与包内不一致
    if name != name.rstrip(" ."):
        return True
    return False


def _check_entry_path(rel: str) -> Optional[str]:
    """条目路径安全判定。返回拒绝原因（整包拒）或 None。

    - 以 ``/`` 开头或含盘符 → 绝对路径
    - 任一段为 ``..`` → 路径穿越
    - 含 ``\\`` 或 NUL → 分隔符/控制字符注入
    """
    if not rel or "\x00" in rel:
        return "含空名或 NUL 字符"
    norm = rel.replace("\\", "/")
    if norm.startswith("/"):
        return "含绝对路径条目"
    if len(norm) >= 2 and norm[1] == ":":
        return "含盘符绝对路径条目"
    parts = norm.split("/")
    if any(p == ".." for p in parts):
        return "含路径穿越条目（..）"
    return None


class _Entry:
    """清点后的单个条目（scan 与 extract 共用）。

    ``src`` = 包内原始路径（解压时按它找成员）；``rel`` = 落点内相对路径
    （单一顶层目录被剥掉后可能与 ``src`` 不同）。
    """

    __slots__ = ("rel", "size", "is_dir", "skip_reason", "src")

    def __init__(self, rel: str, size: int, is_dir: bool, skip_reason: Optional[str],
                 src: Optional[str] = None):
        self.rel = rel
        self.size = size
        self.is_dir = is_dir
        self.skip_reason = skip_reason  # None | "illegal_name" | "symlink"
        self.src = src if src is not None else rel


def _scan_zip(path: Path) -> list[_Entry]:
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as e:
        raise CortexAPIError(400, "BAD_ARCHIVE", f"不是有效的 zip 文件: {e}") from e
    except (OSError, zipfile.LargeZipFile) as e:
        raise CortexAPIError(400, "BAD_ARCHIVE", f"无法读取 zip 文件: {e}") from e
    if len(infos) > _MAX_ARCHIVE_ENTRIES:
        raise CortexAPIError(
            413, "ARCHIVE_TOO_LARGE",
            f"压缩包条目数 {len(infos)} 超过上限 {_MAX_ARCHIVE_ENTRIES}",
        )
    out: list[_Entry] = []
    for info in infos:
        rel = info.filename
        # Windows 下 zipfile 已把反斜杠归一；保险起见再归一一次
        rel = rel.replace("\\", "/")
        bad = _check_entry_path(rel)
        if bad:
            raise CortexAPIError(400, "UNSAFE_ARCHIVE", bad)
        is_dir = rel.endswith("/") or info.is_dir()
        name = rel.rstrip("/").rsplit("/", 1)[-1]
        skip: Optional[str] = None
        if not is_dir:
            # zip 的 symlink 判定：外部属性高 16 位是 Unix mode，S_IFLNK=0o120000
            mode = (info.external_attr >> 16) & 0xFFFF
            if (mode & 0o170000) == 0o120000:
                skip = "symlink"
            elif _is_illegal_name(name):
                skip = "illegal_name"
        out.append(_Entry(rel.rstrip("/"), info.file_size, is_dir, skip))
    return out


def _scan_tar(path: Path) -> list[_Entry]:
    try:
        with tarfile.open(path) as tf:
            members = tf.getmembers()
    except tarfile.ReadError as e:
        raise CortexAPIError(400, "BAD_ARCHIVE", f"不是有效的 tar 文件: {e}") from e
    except (OSError, EOFError) as e:
        raise CortexAPIError(400, "BAD_ARCHIVE", f"无法读取 tar 文件: {e}") from e
    if len(members) > _MAX_ARCHIVE_ENTRIES:
        raise CortexAPIError(
            413, "ARCHIVE_TOO_LARGE",
            f"压缩包条目数 {len(members)} 超过上限 {_MAX_ARCHIVE_ENTRIES}",
        )
    out: list[_Entry] = []
    for m in members:
        rel = m.name.replace("\\", "/")
        bad = _check_entry_path(rel)
        if bad:
            raise CortexAPIError(400, "UNSAFE_ARCHIVE", bad)
        is_dir = m.isdir()
        skip: Optional[str] = None
        if m.issym() or m.islnk():
            skip = "symlink"
        elif not is_dir and _is_illegal_name(rel.rstrip("/").rsplit("/", 1)[-1]):
            skip = "illegal_name"
        out.append(_Entry(rel.rstrip("/"), m.size, is_dir, skip))
    return out


def scan_entries(path: Path) -> list[_Entry]:
    """按后缀分派读取条目清单（只读，不解压数据），并剥掉「单一顶层目录」。"""
    if is_zip_ext(archive_ext(path.name) or ""):
        return _strip_single_top_dir(_scan_zip(path))
    return _strip_single_top_dir(_scan_tar(path))


def _strip_single_top_dir(entries: list[_Entry]) -> list[_Entry]:
    """包内所有条目都在同一个顶层目录下时，剥掉这一层（ADR-0137 §3 修订）。

    归档工具常把整个文件夹打进去：``box/doclens.com.cn_nginx/{csr,key,crt}``。
    落点已是同名子目录，再套一层就成了两层同名目录。剥掉后四个文件直接落在
    落点根下，与 macOS Finder / Windows 右键解压对这类包的行为一致。

    判定：非空 ∧ 所有条目 ``rel`` 的首段相同 ∧ 至少有一个条目更深（即首段
    确实是目录而非单个顶层文件）。多顶层项（``a.md`` + ``src/``）不剥。
    顶层目录条目本身剥完为空 → 丢弃（落点目录由 extract 创建）。
    """
    real = [e for e in entries if e.rel]
    if not real:
        return entries
    tops = {e.rel.split("/", 1)[0] for e in real}
    if len(tops) != 1:
        return entries
    top = next(iter(tops))
    # 唯一首段必须真的是目录（有更深的条目），否则是单个顶层文件，不剥
    if not any("/" in e.rel for e in real):
        return entries
    prefix = top + "/"
    out: list[_Entry] = []
    for e in entries:
        if not e.rel:
            out.append(e)
            continue
        rest = e.rel[len(prefix):] if e.rel.startswith(prefix) else ""
        if not rest:
            continue  # 顶层目录条目本身
        out.append(_Entry(rest, e.size, e.is_dir, e.skip_reason, src=e.src))
    return out


def _pick_target(parent: Path, stem: str) -> Path:
    """落点算名：``stem`` 不存在用它；否则 ``stem(1)``、``stem(2)``…（永不覆盖）。"""
    candidate = parent / stem
    n = 1
    while candidate.exists():
        candidate = parent / f"{stem}({n})"
        n += 1
    return candidate


def _summarize(entries: list[_Entry]) -> dict:
    files = [e for e in entries if not e.is_dir]
    kept = [e for e in files if e.skip_reason is None]
    return {
        "file_count": len(kept),
        "total_bytes": sum(e.size for e in kept),
        "skipped_illegal": sum(1 for e in files if e.skip_reason == "illegal_name"),
        "skipped_symlink": sum(1 for e in files if e.skip_reason == "symlink"),
    }


def _resolve_archive(idx: IndexManager, path: str) -> Path:
    """解析压缩包路径（相对 workdir，写闸门 + 存在性 + 后缀）。"""
    assert_writable_scope(path)
    base = Path(idx.search_path)
    full = safe_resolve(base, path)
    if not full.is_file():
        raise CortexAPIError(404, "FILE_NOT_FOUND", f"压缩包不存在: {path}")
    if archive_ext(full.name) is None:
        raise CortexAPIError(400, "NOT_ARCHIVE", f"不是可解压的压缩包: {path}")
    return full


def _plan(entries: list[_Entry], full: Path, base: Path) -> dict:
    """scan 与 extract 共用的清点 + 落点算名（**不写盘**）。"""
    summary = _summarize(entries)
    if summary["file_count"] == 0:
        raise CortexAPIError(
            400, "ARCHIVE_EMPTY",
            "压缩包内没有可解压的文件"
            + ("（全部条目将被跳过）" if entries else ""),
        )
    if summary["total_bytes"] > _MAX_UNCOMPRESSED_BYTES:
        raise CortexAPIError(
            413, "ARCHIVE_TOO_LARGE",
            f"解压后体积 {summary['total_bytes'] // 1024 // 1024}MB 超过上限 "
            f"{_MAX_UNCOMPRESSED_BYTES // 1024 // 1024}MB",
        )
    parent = full.parent
    # 数据目录内不解压（与写端点同口径）
    data_dir = (base / data_dirname()).resolve()
    try:
        parent.resolve().relative_to(data_dir)
    except ValueError:
        pass
    else:
        raise CortexAPIError(403, "NOT_WRITABLE", "禁止在数据目录内解压")
    target = _pick_target(parent, target_dir_name(full.name))
    summary["target_dir"] = posix_rel(target, base)
    return summary


# --- POST /files/archive/scan ---

@router.post("/files/archive/scan", response_model=ArchiveScanResponse)
def scan_archive(
    req: ExtractRequest,
    idx: IndexManager = Depends(get_index_manager),
) -> ArchiveScanResponse:
    """预解压：只读清点压缩包，报数字与落点目录名，不写盘。"""
    full = _resolve_archive(idx, req.path)
    entries = scan_entries(full)
    plan = _plan(entries, full, Path(idx.search_path))
    return ArchiveScanResponse(
        path=req.path,
        kind=archive_kind(full.name) or "tar",
        file_count=plan["file_count"],
        total_bytes=plan["total_bytes"],
        skipped_illegal=plan["skipped_illegal"],
        skipped_symlink=plan["skipped_symlink"],
        target_dir=plan["target_dir"],
    )


# --- POST /files/extract ---

@router.post("/files/extract", response_model=ExtractResponse)
def extract_archive(
    req: ExtractRequest,
    idx: IndexManager = Depends(get_index_manager),
) -> ExtractResponse:
    """确认后同步解压到落点目录。落点与 scan 一致性由 ``expected_target`` 守住。"""
    full = _resolve_archive(idx, req.path)
    base = Path(idx.search_path)
    entries = scan_entries(full)
    plan = _plan(entries, full, base)
    if req.expected_target and req.expected_target != plan["target_dir"]:
        raise CortexAPIError(
            409, "TARGET_CHANGED",
            f"落点目录已变化（确认时 {req.expected_target}，现在 {plan['target_dir']}），"
            "请重新预解压",
        )
    target = safe_resolve(base, plan["target_dir"])
    # 二次保险：落点必须在 workdir 内且不是数据目录
    if target.exists():
        raise CortexAPIError(409, "TARGET_CHANGED", "落点目录已存在，请重新预解压")
    try:
        target.mkdir(parents=True)
    except OSError as e:
        raise CortexAPIError(500, "WRITE_FAILED", f"创建落点目录失败: {e}") from e

    extracted = 0
    written_bytes = 0
    try:
        if is_zip_ext(archive_ext(full.name) or ""):
            extracted, written_bytes = _extract_zip(full, target, entries)
        else:
            extracted, written_bytes = _extract_tar(full, target, entries)
    except _ExtractAborted as e:
        # 实际写入超上限 / IO 失败：保留现场，报告已解出数量
        if e.too_large:
            raise CortexAPIError(
                413, "ARCHIVE_TOO_LARGE",
                f"实际解压体积超过 {_MAX_UNCOMPRESSED_BYTES // 1024 // 1024}MB 上限，已中止；"
                f"已解出 {e.extracted} 个文件在 {plan['target_dir']}/，压缩包已保留",
            ) from None
        raise CortexAPIError(
            500, "EXTRACT_ABORTED",
            f"解压中止：已解出 {e.extracted} 个文件在 {plan['target_dir']}/，"
            f"压缩包已保留。原因: {e.cause}",
        ) from None
    except CortexAPIError:
        raise
    except Exception as e:  # noqa: BLE001 — 建 mkdir 等前置失败的兜底
        raise _abort_response(target, base, extracted, e) from e

    deleted_archive = False
    if req.delete_archive:
        try:
            full.unlink()
            deleted_archive = True
        except OSError as e:
            logger.warning("delete archive after extract failed: %s", e)

    return ExtractResponse(
        path=req.path,
        target_dir=plan["target_dir"],
        extracted=extracted,
        skipped_illegal=plan["skipped_illegal"],
        skipped_symlink=plan["skipped_symlink"],
        bytes_written=written_bytes,
        deleted_archive=deleted_archive,
        reindex_triggered=trigger_reindex_safely(idx),
    )


class _ExtractAborted(Exception):
    """解压中途失败（IO 错误或实际写入超上限）。携带已解出数量供报告。"""

    def __init__(self, extracted: int, cause: Optional[BaseException] = None, too_large: bool = False):
        super().__init__(str(cause) if cause else "too large")
        self.extracted = extracted
        self.cause = cause
        self.too_large = too_large


def _abort_response(target: Path, base: Path, extracted: int, e: Exception) -> CortexAPIError:
    msg = f"解压中止：已解出 {extracted} 个文件在 {posix_rel(target, base)}/，压缩包已保留。原因: {e}"
    return CortexAPIError(500, "EXTRACT_ABORTED", msg)


def _extract_zip(full: Path, target: Path, entries: list[_Entry]) -> tuple[int, int]:
    # 按包内原始路径建索引：src → 规范化后的落点相对路径（可能已剥掉顶层目录）
    wanted = {e.src: e for e in entries if not e.is_dir and e.skip_reason is None}
    progress = {"count": 0, "written": 0}
    try:
        with zipfile.ZipFile(full) as zf:
            for info in zf.infolist():
                src = info.filename.replace("\\", "/").rstrip("/")
                entry = wanted.get(src)
                if entry is None or info.is_dir():
                    continue
                dest = target / PurePosixPath(entry.rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                # 逐条目流式读写（不 read 整包到内存）；边写边计量
                with zf.open(info) as src_f, _open_dest(dest) as dst:
                    _copy_stream(src_f, dst, progress, target)
                progress["count"] += 1
    except _ExtractAborted:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:
        raise _ExtractAborted(progress["count"], e) from e
    return progress["count"], progress["written"]


def _extract_tar(full: Path, target: Path, entries: list[_Entry]) -> tuple[int, int]:
    wanted = {e.src: e for e in entries if not e.is_dir and e.skip_reason is None}
    progress = {"count": 0, "written": 0}
    try:
        with tarfile.open(full) as tf:
            for m in tf.getmembers():
                src = m.name.replace("\\", "/").rstrip("/")
                entry = wanted.get(src)
                if entry is None or m.isdir():
                    continue
                fobj = tf.extractfile(m)
                if fobj is None:
                    continue
                dest = target / PurePosixPath(entry.rel)
                dest.parent.mkdir(parents=True, exist_ok=True)
                with fobj, _open_dest(dest) as dst:
                    _copy_stream(fobj, dst, progress, target)
                progress["count"] += 1
    except _ExtractAborted:
        raise
    except (OSError, tarfile.TarError, EOFError) as e:
        raise _ExtractAborted(progress["count"], e) from e
    return progress["count"], progress["written"]


def _copy_stream(src, dst, progress: dict, target: Path) -> None:
    """1MB 分块拷贝 + 实际写入字节计量；超上限立即抛 _ExtractAborted（保留现场）。"""
    while True:
        chunk = src.read(1024 * 1024)
        if not chunk:
            break
        try:
            dst.write(chunk)
        except OSError as e:
            raise _ExtractAborted(progress["count"], e) from e
        progress["written"] += len(chunk)
        if progress["written"] > _MAX_UNCOMPRESSED_BYTES:
            raise _ExtractAborted(progress["count"], too_large=True)


def _open_dest(dest: Path):
    """打开目标文件写句柄（模块级间接，测试可 monkeypatch 模拟磁盘满）。"""
    return open(dest, "wb")
