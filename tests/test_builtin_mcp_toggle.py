"""内置 MCP server 开关（CORTEX_DISABLED_BUILTIN_MCP，2026-12-04）。

三层：
- config：逗号分隔黑名单解析
- mcp_client.builtin_server_configs：停用项保留但 enabled=False
- api/mcp：GET /mcp/builtin + PATCH /mcp/builtin/{name}/enabled（写全局 .env + 同步 env）
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from doclens.config import CortexConfig
from doclens.web_v2 import mcp_servers_store

# 内置开关只依赖全局 .env：把 resolve_env_path 全部指到 tmp，不碰真实 ~/.doclens
@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    monkeypatch.setattr(mcp_servers_store, "get_global_cortex_dir", lambda: tmp_path)
    monkeypatch.setattr("doclens.web_v2.config_store.resolve_env_path",
                        lambda scope: env_path)
    monkeypatch.setattr("doclens.web_v2.config_store.get_global_cortex_dir",
                        lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    for k in ("CORTEX_DISABLED_BUILTIN_MCP", "JIMENG_API_KEY", "SMTP_HOST"):
        monkeypatch.delenv(k, raising=False)
    # CortexConfig.load() 读 .env 文件（开发机全局 .env 配了真实 key）——
    # 重定向到 tmp 的空 .env，让 key 判定只受本测试 env 控制
    monkeypatch.setattr(CortexConfig, "_init_first_run", classmethod(lambda cls: None))
    monkeypatch.setattr(CortexConfig, "load", classmethod(
        lambda cls: cls(_env_file=str(env_path) if env_path.exists() else None)))
    yield env_path
    monkeypatch.delenv("CORTEX_DISABLED_BUILTIN_MCP", raising=False)


def _client():
    from doclens.web_v2.api.errors import register_error_handlers
    from doclens.web_v2.api.mcp import router

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router, prefix="/api")
    return TestClient(app)


def _set_keys(monkeypatch, **keys):
    """让 CortexConfig.load() 返回给定 key 的配置（env > .env，直接塞 env）。"""
    for k, v in keys.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


# ---------- config：黑名单解析 ----------

def test_config_parses_disabled_list():
    cfg = CortexConfig(CORTEX_DISABLED_BUILTIN_MCP="arxiv, Jimeng ,mailer")
    assert cfg.disabled_builtin_mcp == ["arxiv", "jimeng", "mailer"]


def test_config_default_empty():
    assert CortexConfig(_env_file=None).disabled_builtin_mcp == []


# ---------- builtin_server_configs：停用 = 保留 + enabled=False ----------

def test_disabled_keeps_entry_but_disabled(monkeypatch):
    from doclens import mcp_client

    monkeypatch.setenv("CORTEX_DISABLED_BUILTIN_MCP", "arxiv")
    cfgs = {c["name"]: c for c in mcp_client.builtin_server_configs()}
    assert "arxiv" in cfgs, "停用项必须保留在快照里（消失会被 reconcile 当删除反复收割）"
    assert cfgs["arxiv"]["enabled"] is False


def test_disabled_only_affects_named(monkeypatch):
    from doclens import mcp_client

    _set_keys(monkeypatch, JIMENG_API_KEY="k", SMTP_HOST="h")
    monkeypatch.setenv("CORTEX_DISABLED_BUILTIN_MCP", "jimeng")
    cfgs = {c["name"]: c for c in mcp_client.builtin_server_configs()}
    assert cfgs["jimeng"]["enabled"] is False
    assert cfgs["mailer"]["enabled"] is True
    assert cfgs["arxiv"]["enabled"] is True


def test_disabled_unknown_name_is_inert(monkeypatch):
    """黑名单里写错名字不报错、不影响其他项。"""
    from doclens import mcp_client

    monkeypatch.setenv("CORTEX_DISABLED_BUILTIN_MCP", "nonexistent,ARXIV")
    cfgs = {c["name"]: c for c in mcp_client.builtin_server_configs()}
    assert cfgs["arxiv"]["enabled"] is False, "名字比较应大小写不敏感"


def test_config_load_failure_leaves_all_enabled(monkeypatch):
    from doclens import mcp_client

    def boom(cls):
        raise RuntimeError("broken")
    monkeypatch.setattr(CortexConfig, "load", classmethod(boom))
    monkeypatch.setenv("CORTEX_DISABLED_BUILTIN_MCP", "arxiv")
    cfgs = {c["name"]: c for c in mcp_client.builtin_server_configs()}
    assert cfgs["arxiv"]["enabled"] is True, "load 失败 = 空名单，不被陈旧 env 拖累"


# ---------- API ----------

def test_list_builtin_default_all_enabled():
    r = _client().get("/api/mcp/builtin")
    assert r.status_code == 200
    d = r.json()
    assert d["disabled_key"] == "CORTEX_DISABLED_BUILTIN_MCP"
    by = {s["name"]: s for s in d["servers"]}
    assert set(by) == {"arxiv", "jimeng", "mailer"}
    assert by["arxiv"]["available"] is True and by["arxiv"]["enabled"] is True
    assert by["jimeng"]["available"] is False and by["jimeng"]["requires"] == "JIMENG_API_KEY"
    assert by["mailer"]["available"] is False and by["mailer"]["requires"] == "SMTP_HOST"


def test_list_builtin_available_when_key_set(monkeypatch):
    _set_keys(monkeypatch, JIMENG_API_KEY="k")
    by = {s["name"]: s for s in _client().get("/api/mcp/builtin").json()["servers"]}
    assert by["jimeng"]["available"] is True


def test_patch_disable_writes_env_and_syncs_environ():
    c = _client()
    r = c.patch("/api/mcp/builtin/arxiv/enabled", json={"enabled": False})
    assert r.status_code == 200
    by = {s["name"]: s for s in r.json()["servers"]}
    assert by["arxiv"]["enabled"] is False
    # 全局 .env 落盘
    text = Path(mcp_servers_store.get_global_cortex_dir(), ".env").read_text(encoding="utf-8")
    assert "CORTEX_DISABLED_BUILTIN_MCP=arxiv" in text
    # 进程 env 同步（pydantic-settings env 优先，不同步则 reconcile 读旧值）
    assert os.environ.get("CORTEX_DISABLED_BUILTIN_MCP") == "arxiv"


def test_patch_enable_last_one_removes_key():
    c = _client()
    c.patch("/api/mcp/builtin/arxiv/enabled", json={"enabled": False})
    r = c.patch("/api/mcp/builtin/arxiv/enabled", json={"enabled": True})
    by = {s["name"]: s for s in r.json()["servers"]}
    assert by["arxiv"]["enabled"] is True
    text = Path(mcp_servers_store.get_global_cortex_dir(), ".env").read_text(encoding="utf-8")
    assert "CORTEX_DISABLED_BUILTIN_MCP" not in text, "空名单应删键而非留空值"
    assert "CORTEX_DISABLED_BUILTIN_MCP" not in os.environ


def test_patch_accumulates_multiple_names():
    c = _client()
    c.patch("/api/mcp/builtin/arxiv/enabled", json={"enabled": False})
    c.patch("/api/mcp/builtin/jimeng/enabled", json={"enabled": False})
    assert os.environ["CORTEX_DISABLED_BUILTIN_MCP"] == "arxiv,jimeng"
    # 再开 arxiv：只摘 arxiv，jimeng 保留
    c.patch("/api/mcp/builtin/arxiv/enabled", json={"enabled": True})
    assert os.environ["CORTEX_DISABLED_BUILTIN_MCP"] == "jimeng"


def test_patch_enable_unavailable_is_accepted(monkeypatch):
    """未配 key 的项也接受关闭：开关是用户意愿，先关后配 key 仍保持关闭。"""
    c = _client()
    r = c.patch("/api/mcp/builtin/jimeng/enabled", json={"enabled": False})
    assert r.status_code == 200
    by = {s["name"]: s for s in r.json()["servers"]}
    assert by["jimeng"]["available"] is False and by["jimeng"]["enabled"] is False
    # 之后配 key：available 变 True，但 enabled 仍 False（先关后配保持关闭）
    _set_keys(monkeypatch, JIMENG_API_KEY="k")
    by = {s["name"]: s for s in c.get("/api/mcp/builtin").json()["servers"]}
    assert by["jimeng"]["available"] is True and by["jimeng"]["enabled"] is False


def test_patch_reads_disk_not_stale_environ(monkeypatch):
    """读-改-写以磁盘为准：env 里有陈旧值也不以它为底，防两次快速切换互相覆盖。"""
    monkeypatch.setenv("CORTEX_DISABLED_BUILTIN_MCP", "stale-stale")
    c = _client()
    c.patch("/api/mcp/builtin/arxiv/enabled", json={"enabled": False})
    assert os.environ["CORTEX_DISABLED_BUILTIN_MCP"] == "arxiv"


def test_patch_unknown_name_404():
    r = _client().patch("/api/mcp/builtin/nonexistent/enabled", json={"enabled": False})
    assert r.status_code == 404
    assert r.json()["code"] == "BUILTIN_MCP_NOT_FOUND"


def test_patch_does_not_touch_mcp_servers_json():
    """内置开关只写 .env，不往 mcp_servers.json 塞条目。"""
    c = _client()
    c.patch("/api/mcp/builtin/arxiv/enabled", json={"enabled": False})
    assert mcp_servers_store.list_servers() == []
