"""压缩包后缀判定（ADR-0137）——零依赖，供 files.py（upload 标记）与
archive.py（scan / extract）共用，避免两模块互相 import。

可解压 = ``.zip .tar .tgz .tar.gz .tar.bz2 .tar.xz``，**按后缀认定**（不看
内容魔数）；rar / 7z 不是压缩包，只是普通文件。
"""
from typing import Optional

ARCHIVE_EXTENSIONS = frozenset({
    ".zip", ".tar", ".tgz", ".tar.gz", ".tar.bz2", ".tar.xz",
})
_ZIP_EXTS = frozenset({".zip"})


def archive_ext(name: str) -> Optional[str]:
    """文件名命中的压缩后缀（**最长**已知后缀），非压缩包返回 None。

    ``a.tar.gz`` → ``.tar.gz``；``a.zip`` → ``.zip``；``a.rar`` → None。
    """
    low = name.lower()
    for ext in sorted(ARCHIVE_EXTENSIONS, key=len, reverse=True):
        if low.endswith(ext):
            return ext
    return None


def archive_kind(name: str) -> Optional[str]:
    """``"zip"`` / ``"tar"`` / None——upload 响应的只读标记用。"""
    ext = archive_ext(name)
    if ext is None:
        return None
    return "zip" if ext in _ZIP_EXTS else "tar"


def is_zip_ext(ext: str) -> bool:
    return ext in _ZIP_EXTS


def target_dir_name(filename: str) -> str:
    """压缩包文件名 → 落点子目录名（剥最长已知压缩后缀）。

    ``资料.tar.gz`` → ``资料``；``photo.tgz`` → ``photo``；``data.zip`` → ``data``。
    剥完为空（文件名就是 ``.zip``）→ 用原文件名当目录名，不产生空名。
    """
    ext = archive_ext(filename)
    assert ext is not None, f"not an archive: {filename}"
    stem = filename[: -len(ext)]
    return stem or filename
