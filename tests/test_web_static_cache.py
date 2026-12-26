# -*- coding: utf-8 -*-
"""前端静态资源缓存头契约（2026-12-26）。

背景：线上部署新版后浏览器仍显示旧页面——``/``、``/sw.js``、manifest 等
入口文档只有 ETag/Last-Modified 而无 Cache-Control，浏览器按启发式
freshness 缓存旧 index.html → 引用旧 hash bundle。

契约：
1. 入口文档（``/``、SPA 路由、``/sw.js``、``/manifest.webmanifest``）
   ``Cache-Control: no-cache`` + 带 If-None-Match 命中返 304（空体）；
2. ``/assets/*`` 带 hash 产物 ``public, max-age=31536000, immutable``；
3. ``/jsbridge.js`` 不落 SPA fallback（text/html）——独立既有契约，顺带守。
"""
import pytest
from fastapi.testclient import TestClient

from doclens.web_v2 import deps
from doclens.web_v2.app import STATIC_DIR, create_app


class _FakeCfg:
    def __init__(self, search_path, tmp):
        self.search_path = str(search_path)
        self.index_path = str(search_path / "index.db")
        self._tmp = tmp

    def get_data_dir(self):
        return self._tmp


@pytest.fixture()
def client(monkeypatch, tmp_path):
    from doclens.web_v2 import auth_credentials

    monkeypatch.setattr(auth_credentials, "_env_path", lambda: tmp_path / "auth.env")
    monkeypatch.setattr(deps, "get_config", lambda: _FakeCfg(tmp_path, tmp_path))
    with TestClient(create_app()) as c:
        yield c


needs_build = pytest.mark.skipif(
    not (STATIC_DIR / "index.html").exists(), reason="前端未构建"
)


@needs_build
def test_index_html_no_cache_and_304(client):
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    etag = r.headers["etag"]
    assert etag
    r2 = client.get("/", headers={"If-None-Match": etag})
    assert r2.status_code == 304
    assert r2.content == b""
    assert r2.headers["cache-control"] == "no-cache"


@needs_build
def test_spa_route_no_cache(client):
    """SPA fallback 深链（如 /#/settings 的路径部分）同样协商缓存。"""
    r = client.get("/some/deep/link")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["content-type"].startswith("text/html")


@needs_build
def test_sw_js_no_cache_and_304(client):
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    r2 = client.get("/sw.js", headers={"If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304


@needs_build
def test_manifest_no_cache(client):
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"


@needs_build
def test_sw_cache_version_bumped_by_build():
    """构建后置脚本 bump-sw-version.mjs 必须已跑：CACHE_VERSION 不得停留手改值。

    ADR-0126：public/sw.js 静态源里是 "doclens-v5"，产物 static/sw.js 应被
    替换为 doclens-<githash>-<ts>。停留 v5 = 产物不是完整 npm run build 生成，
    SW 字节不变 → 浏览器不触发 activate 清旧缓存。
    """
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "doclens/web_v2/static/sw.js"
    text = src.read_text(encoding="utf-8")
    assert 'const CACHE_VERSION = "doclens-v5"' not in text, (
        "static/sw.js 的 CACHE_VERSION 仍是手改值 doclens-v5——请用完整 "
        "npm run build（三步）重新生成前端产物"
    )


def test_sw_upgrade_contract():
    """ADR-0126 §8：install 零预缓存；activate 只清自身缓存并接管，不刷新页面。

    守源文件 public/sw.js（产物的 CACHE_VERSION 被 bump，其余字节与源一致）。
    新 SW 安装时不依赖网络；激活不得 navigate 所有 client，否则多标签的草稿和
    进行中请求会被无差别打断。固定名称的 app_icon.svg 不走 cache-first。
    """
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "doclens/web_v2/frontend/public/sw.js"
    text = src.read_text(encoding="utf-8")
    parts = text.split("self.addEventListener(")
    section = {"install": "", "activate": "", "fetch": ""}
    for p in parts[1:]:
        for name in section:
            if p.startswith(f'"{name}"'):
                section[name] = p
    install_body, activate_body = section["install"], section["activate"]
    assert install_body and activate_body, "sw.js 缺少 install / activate 监听器"
    assert "addAll" not in install_body, "install 保持零预缓存，不依赖后端可用性"
    assert "skipWaiting" in install_body
    assert "clients.claim" in activate_body
    assert "clients.matchAll" not in activate_body
    assert ".navigate" not in activate_body
    assert 'k.startsWith(CACHE_PREFIX)' in activate_body
    assert 'url.pathname !== "/assets/app_icon.svg"' in section["fetch"]


def test_assets_immutable(client):
    assets = STATIC_DIR / "assets"
    if not assets.exists():
        pytest.skip("前端未构建")
    js = next(iter(sorted(assets.glob("index.*.js"))), None)
    if js is None:
        pytest.skip("无 index.*.js 产物")
    r = client.get(f"/assets/{js.name}", headers={"Accept-Encoding": "identity"})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"


@needs_build
def test_static_app_icon_is_not_immutable(client):
    """public/ 拷贝的固定 URL 文件会换内容不换名字，禁止永久缓存。"""
    r = client.get("/assets/app_icon.svg", headers={"Accept-Encoding": "identity"})
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"


@needs_build
def test_jsbridge_is_javascript(client):
    p = STATIC_DIR / "jsbridge.js"
    if not p.exists():
        pytest.skip("无 jsbridge.js")
    r = client.get("/jsbridge.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/javascript")
