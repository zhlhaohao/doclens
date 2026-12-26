# -*- coding: utf-8 -*-
"""项目图标（Project Icon）：``GET /favicon.ico`` 按约定文件动态服务。

约定：``<工作目录>/<数据目录名>/favicon.svg`` 存在即原字节直出；不存在
直接返回内置 SVG，不经过固定 URL 的静态资源重定向。每次请求实时解析当前工作目录，
热切换后下一请求自动跟随；缓存 no-cache + ETag 协商（命中 304）。
不在 /api/ 下 → auth/swap 中间件天然放行（登录页也有图标）。
"""
import pytest
from fastapi.testclient import TestClient

from doclens import config as cfgmod
from doclens.web_v2 import deps
from doclens.web_v2.app import STATIC_DIR, create_app


class _FakeCfg:
    def __init__(self, search_path):
        self.search_path = str(search_path)
        self.index_path = str(search_path / "index.db")


@pytest.fixture()
def client(monkeypatch, tmp_path):
    # 隔离登录闸门：本地 .cortex/.env 可能真设了密码，TestClient 来源非环回
    # 会触发 401——指到空路径让 has_password() 恒 False，测试不依赖环境。
    from doclens.web_v2 import auth_credentials

    monkeypatch.setattr(auth_credentials, "_env_path", lambda: tmp_path / "auth.env")
    monkeypatch.setattr(deps, "get_config", lambda: _FakeCfg(tmp_path))
    monkeypatch.setattr(cfgmod, "data_dirname", lambda: ".cortex")
    with TestClient(create_app()) as c:
        yield c


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"><rect width="1" height="1"/></svg>'


def test_favicon_without_file_serves_builtin(client):
    r = client.get("/favicon.ico", follow_redirects=False)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert r.headers["cache-control"] == "no-cache"
    assert r.content == (STATIC_DIR / "assets" / "app_icon.svg").read_bytes()


def test_favicon_with_file_served_verbatim(client, tmp_path):
    d = tmp_path / ".cortex"
    d.mkdir()
    (d / "favicon.svg").write_bytes(SVG)
    r = client.get("/favicon.ico")
    assert r.status_code == 200
    assert r.content == SVG
    assert r.headers["content-type"].startswith("image/svg+xml")
    assert r.headers["cache-control"] == "no-cache"
    assert "etag" in r.headers


def test_favicon_conditional_get_returns_304(client, tmp_path):
    d = tmp_path / ".cortex"
    d.mkdir()
    (d / "favicon.svg").write_bytes(SVG)
    r1 = client.get("/favicon.ico")
    r2 = client.get("/favicon.ico", headers={"If-None-Match": r1.headers["etag"]})
    assert r2.status_code == 304
    assert r2.content == b""


def test_favicon_follows_workdir_hot_swap(monkeypatch, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    (b / ".cortex").mkdir(parents=True)
    (b / ".cortex" / "favicon.svg").write_bytes(SVG)
    monkeypatch.setattr(cfgmod, "data_dirname", lambda: ".cortex")

    box = {"dir": a}
    monkeypatch.setattr(deps, "get_config", lambda: _FakeCfg(box["dir"]))
    with TestClient(create_app()) as c:
        assert c.get("/favicon.ico", follow_redirects=False).status_code == 200
        box["dir"] = b  # 模拟热切换：config 指向新目录，无需重启
        r = c.get("/favicon.ico")
        assert r.status_code == 200 and r.content == SVG


def test_favicon_not_gated_by_auth(monkeypatch, tmp_path):
    """闸门生效（已设密码）+ 非环回来源 → /favicon.ico 仍 200（与静态资源同待遇）。"""
    from doclens.web_v2 import auth_credentials

    monkeypatch.setattr(auth_credentials, "_env_path", lambda: tmp_path / ".env")
    auth_credentials.set_password("123456")
    try:
        monkeypatch.setattr(cfgmod, "data_dirname", lambda: ".cortex")
        monkeypatch.setattr(deps, "get_config", lambda: _FakeCfg(tmp_path))
        (tmp_path / ".cortex").mkdir()
        (tmp_path / ".cortex" / "favicon.svg").write_bytes(SVG)
        with TestClient(create_app()) as c:
            assert c.get("/favicon.ico").status_code == 200
            assert c.get("/api/search").status_code == 401
    finally:
        auth_credentials.clear_password()


def test_favicon_survives_swap_window(monkeypatch, tmp_path):
    """切换窗口内 /api/* 一律 503，/favicon.ico 不受影响。"""
    from doclens.web_v2 import auth_credentials

    monkeypatch.setattr(auth_credentials, "_env_path", lambda: tmp_path / "auth.env")  # 闸门关，防 401 抢先
    monkeypatch.setattr(deps, "_swap_state", deps._SwapState(swapping=True, target="D:/x"))
    monkeypatch.setattr(cfgmod, "data_dirname", lambda: ".cortex")
    monkeypatch.setattr(deps, "get_config", lambda: _FakeCfg(tmp_path))
    with TestClient(create_app()) as c:
        r = c.get("/favicon.ico", follow_redirects=False)
        assert r.status_code == 200 and r.content
        assert c.get("/api/search").status_code == 503


def test_index_html_points_to_dynamic_favicon():
    """构建产物 index.html 必须指向动态路由（否则自定义图标永不生效）。"""
    from doclens.web_v2.app import STATIC_DIR

    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'rel="icon" href="/favicon.ico"' in html
    assert 'href="/assets/app_icon.svg"' not in html
