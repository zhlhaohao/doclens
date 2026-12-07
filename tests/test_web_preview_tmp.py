"""GET /api/preview/tmp：AI 会话临时目录图像专用端点（2026-12-07）。

背景：AI 写脚本出图落在 `<数据目录>/tmp/<session>/`，气泡用 markdown 引用。
该目录被 raw 端点的常规解析与点文件保护双重拦截，本端点开范围锁死的侧门。

安全面：解析后必须在 tmp/ 子树内；仅图像扩展名；不匹配一律 404。
"""

from pathlib import Path

import pytest

from doclens.config import data_dirname
from doclens.web_v2.api import preview_assets as preview_assets_api
from doclens.web_v2.api.errors import CortexAPIError


@pytest.fixture()
def idx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """最小 IndexManager stub（同 test_web_files_browse）：workdir = tmp_path/kb，
    数据目录下预置 tmp/<sid>/fig.png 与 index.db（穿越靶）。"""
    from doclens.config import CortexConfig
    from doclens.index_manager import IndexManager
    import threading

    kb = tmp_path / "kb"
    kb.mkdir()
    data = kb / data_dirname()
    (data / "tmp" / "01SID").mkdir(parents=True)
    (data / "tmp" / "01SID" / "fig.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (data / "tmp" / "other.png").write_bytes(b"\x89PNGother")
    (data / "index.db").write_bytes(b"sqlite")

    mgr = IndexManager.__new__(IndexManager)
    mgr.search_path = str(kb)
    mgr.index_path = str(tmp_path / "index.db")
    mgr._config = CortexConfig()
    mgr._ts = None
    mgr._path_map = {}
    mgr._build_cond = threading.Condition()
    mgr._reindex_lock = threading.Lock()
    monkeypatch.setattr(preview_assets_api, "get_index_manager", lambda: mgr)
    return mgr


def _get(path: str):
    return preview_assets_api.preview_tmp(path=path, idx=preview_assets_api.get_index_manager())


def test_serves_image_inside_session_tmp(idx):
    resp = _get("01SID/fig.png")
    assert Path(resp.path).read_bytes().startswith(b"\x89PNG")
    assert resp.media_type == "image/png"


def test_serves_image_in_tmp_root(idx):
    """tmp 根下直接放图（无会话子目录）也放行——仍在 tmp/ 子树内。"""
    resp = _get("other.png")
    assert Path(resp.path).name == "other.png"


def test_traversal_to_index_db_rejected(idx):
    with pytest.raises(CortexAPIError) as ei:
        _get("../index.db")
    assert ei.value.status == 404


def test_traversal_outside_workdir_rejected(idx, tmp_path: Path):
    (tmp_path / "secret.png").write_bytes(b"x")
    with pytest.raises(CortexAPIError):
        _get("../../../secret.png")


def test_non_image_extension_400(idx):
    p = Path(idx.search_path) / data_dirname() / "tmp" / "01SID" / "script.py"
    p.write_text("print(1)", encoding="utf-8")
    with pytest.raises(CortexAPIError) as ei:
        _get("01SID/script.py")
    assert ei.value.status == 400


def test_missing_file_404(idx):
    with pytest.raises(CortexAPIError) as ei:
        _get("01SID/nope.png")
    assert ei.value.status == 404


def test_absolute_path_rejected(idx):
    """绝对路径形式（含盘符）不是相对 tmp 的路径——safe_resolve 拼到 tmp_root
    下不存在，404；不会越出 tmp_root。"""
    with pytest.raises(CortexAPIError):
        _get("C:/Windows/win.ini")


def test_raw_endpoint_also_reaches_tmp_images_but_loosely(idx):
    """既有行为记录：raw 端点的 resolve_path 只做 safe_resolve（不查点目录），
    所以数据目录内的图像它本来就能读。tmp 端点的价值不是「开门」而是
    **收紧**：范围锁死在 tmp/ 子树 + 仅图像——不依赖 raw 的宽松解析，
    将来 raw 收紧（AP-32 点文件保护延伸）也不影响气泡出图。"""
    from doclens.web_v2.api import preview_assets as pa

    resp = pa.preview_raw(path=f"{data_dirname()}/tmp/01SID/fig.png", idx=idx)
    assert Path(resp.path).name == "fig.png"
    # 非图像（index.db）raw 仍拒：扩展名白名单
    with pytest.raises(CortexAPIError):
        pa.preview_raw(path=f"{data_dirname()}/index.db", idx=idx)
