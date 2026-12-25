"""模型预设存储层 + 物化映射测试（ADR-0009）。

每个用例用独立临时目录隔离 model_presets.json，互不污染真实配置。
"""
from pathlib import Path

import pytest

from doclens.web_v2 import presets_store
from doclens.web_v2.api.presets import materialize_preset


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path, monkeypatch):
    """把全局预设目录重定向到临时目录。"""
    monkeypatch.setattr(presets_store, "get_global_cortex_dir", lambda: Path(tmp_path))
    yield


def _llm(**over):
    base = {
        "name": "MiniMax",
        "kind": "llm",
        "protocol": "openai_compat",
        "base_url": "https://x",
        "model_id": "M1",
        "api_key": "sk-1",
        "context_window": 200000,
    }
    base.update(over)
    return base


def _vision(**over):
    base = {
        "name": "vl",
        "kind": "vision",
        "protocol": "openai_compat",
        "base_url": "https://u",
        "model_id": "vl-max",
        "api_key": "sk-v",
    }
    base.update(over)
    return base


def test_create_masks_api_key():
    p = presets_store.create_preset(_llm())
    assert p["api_key"] == "***"
    assert presets_store.get_preset_raw(p["id"])["api_key"] == "sk-1"


def test_list_filter_by_kind():
    presets_store.create_preset(_llm())
    presets_store.create_preset(_vision())
    assert len(presets_store.list_presets()) == 2
    assert len(presets_store.list_presets("llm")) == 1
    assert len(presets_store.list_presets("vision")) == 1


def test_dup_name_case_insensitive_conflict():
    presets_store.create_preset(_llm(name="MiniMax"))
    with pytest.raises(presets_store.PresetError):
        presets_store.create_preset(_llm(name="minimax"))


def test_same_name_different_kind_ok():
    presets_store.create_preset(_llm(name="Main"))
    p2 = presets_store.create_preset(_vision(name="Main"))
    assert p2["id"]


def test_update_mask_keeps_key():
    p = presets_store.create_preset(_llm())
    u = presets_store.update_preset(p["id"], {"model_id": "M2", "api_key": "***"})
    assert u["model_id"] == "M2"
    assert presets_store.get_preset_raw(p["id"])["api_key"] == "sk-1"


def test_update_change_key():
    p = presets_store.create_preset(_llm())
    presets_store.update_preset(p["id"], {"api_key": "sk-new"})
    assert presets_store.get_preset_raw(p["id"])["api_key"] == "sk-new"


def test_update_rename_conflict():
    p1 = presets_store.create_preset(_llm(name="A"))
    presets_store.create_preset(_llm(name="B"))
    with pytest.raises(presets_store.PresetError):
        presets_store.update_preset(p1["id"], {"name": "b"})


def test_update_nonexistent_raises():
    with pytest.raises(presets_store.PresetError):
        presets_store.update_preset("nope", {"name": "x"})


def test_delete_idempotent():
    p = presets_store.create_preset(_llm())
    assert presets_store.delete_preset(p["id"]) is True
    assert presets_store.delete_preset(p["id"]) is False


def test_materialize_llm():
    out = materialize_preset({
        "kind": "llm",
        "protocol": "openai_compat",
        "base_url": "https://x",
        "model_id": "M1",
        "api_key": "sk",
        "name": "N",
        "context_window": 128000,
    })
    assert out["PLANIFY_PROTOCOL"] == "openai_compat"
    assert out["PLANIFY_API_KEY"] == "sk"
    assert out["PLANIFY_CONTEXT_WINDOW"] == "128000"
    assert out["CORTEX_ACTIVE_LLM_PRESET"] == "N"


def test_materialize_vision_openai_compat_writes_protocol():
    out = materialize_preset({
        "kind": "vision",
        "protocol": "openai_compat",
        "base_url": "https://x",
        "model_id": "vl",
        "api_key": "sk",
        "name": "N",
    })
    # 协议直接写原值（空串=删除键会丢协议；vision_worker 对 openai_compat
    # 与空都走 OpenAI 兼容分支，行为一致）
    assert out["VISION_PROTOCOL"] == "openai_compat"
    assert out["VISION_MODEL"] == "vl"
    assert out["CORTEX_ACTIVE_VISION_PRESET"] == "N"
    assert "PLANIFY_CONTEXT_WINDOW" not in out


def test_materialize_vision_anthropic():
    out = materialize_preset({
        "kind": "vision",
        "protocol": "anthropic",
        "base_url": "https://x",
        "model_id": "vl",
        "api_key": "sk",
        "name": "N",
    })
    assert out["VISION_PROTOCOL"] == "anthropic"


def test_materialize_llm_without_context_window_omits_key():
    out = materialize_preset({
        "kind": "llm",
        "protocol": "anthropic",
        "base_url": "",
        "model_id": "M",
        "api_key": "sk",
        "name": "N",
        "context_window": None,
    })
    assert "PLANIFY_CONTEXT_WINDOW" not in out


# ---- 思考深度（预设优先于全局 PLANIFY_THINKING_DEPTH）----


def test_materialize_llm_thinking_depth_overrides_global():
    """预设声明档位 → 激活时物化覆盖 PLANIFY_THINKING_DEPTH。"""
    out = materialize_preset(_llm(thinking_depth="high"))
    assert out["PLANIFY_THINKING_DEPTH"] == "high"


def test_materialize_llm_thinking_depth_unset_keeps_global():
    """预设未声明 → 不写该键，沿用全局设置页的值（与 context_window 同语义）。"""
    out = materialize_preset(_llm())
    assert "PLANIFY_THINKING_DEPTH" not in out


def test_store_persists_thinking_depth():
    p = presets_store.create_preset(_llm(thinking_depth="low"))
    assert p["thinking_depth"] == "low"
    fetched = presets_store.get_preset(p["id"])
    assert fetched["thinking_depth"] == "low"


def test_store_update_thinking_depth_clear_with_empty_string():
    """更新传空串 = 清除档位（回到「未声明」，JSON 里不残留 null）。"""
    p = presets_store.create_preset(_llm(thinking_depth="medium"))
    out = presets_store.update_preset(p["id"], {"thinking_depth": ""})
    assert "thinking_depth" not in out
    raw = presets_store.get_preset_raw(p["id"])
    assert "thinking_depth" not in raw


def test_store_vision_preset_ignores_thinking_depth_on_materialize():
    """thinking_depth 仅 kind=llm 生效；vision 预设物化不碰 PLANIFY_THINKING_DEPTH。"""
    out = materialize_preset({**_vision(), "thinking_depth": "high"})
    assert "PLANIFY_THINKING_DEPTH" not in out


def test_materialize_search():
    out = materialize_preset({
        "kind": "search",
        "name": "精准",
        "max_results": 30,
        "min_score_threshold": 0.5,
        "max_span": 40,
        "search_context_before": 150,
        "search_context_after": 450,
        "weight_keyword_match": 5.0,
        "weight_file_name_match": 2.0,
        "weight_fts_score": 1.0,
        "weight_title_match": 3.0,
        "weight_proximity_match": 1.0,
    })
    assert out["CORTEX_MAX_RESULTS"] == "30"
    assert out["CORTEX_MIN_SCORE_THRESHOLD"] == "0.5"
    assert out["CORTEX_SEARCH_CONTEXT_BEFORE"] == "150"
    assert out["CORTEX_SEARCH_CONTEXT_AFTER"] == "450"
    assert out["CORTEX_WEIGHT_KEYWORD_MATCH"] == "5.0"
    assert out["CORTEX_ACTIVE_SEARCH_PRESET"] == "精准"
    assert "PLANIFY_PROTOCOL" not in out  # search 不碰模型键


def test_materialize_search_skips_none_fields():
    out = materialize_preset({"kind": "search", "name": "N", "max_results": 30})
    assert out["CORTEX_MAX_RESULTS"] == "30"
    assert "CORTEX_MIN_SCORE_THRESHOLD" not in out  # None 字段跳过
    assert out["CORTEX_ACTIVE_SEARCH_PRESET"] == "N"


# ---- HTTP 层回归（路由函数直接调用会绕过 response 校验，端点必过 TestClient）----


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from doclens.web_v2.api.errors import register_error_handlers
    from doclens.web_v2.api.presets import router

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router, prefix="/api")
    return TestClient(app)


def test_http_create_update_read_thinking_depth():
    """thinking_depth 走完整 HTTP 往返：创建落库 → 更新改档 → 空串清除 → GET 回显。"""
    c = _client()
    r = c.post("/api/presets", json={
        "name": "T", "kind": "llm", "protocol": "openai_compat",
        "base_url": "https://x", "model_id": "M", "api_key": "k",
        "thinking_depth": "high",
    })
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert r.json()["thinking_depth"] == "high"

    r = c.put(f"/api/presets/{pid}", json={"thinking_depth": "low"})
    assert r.status_code == 200, r.text
    assert r.json()["thinking_depth"] == "low"

    r = c.put(f"/api/presets/{pid}", json={"thinking_depth": ""})
    assert r.status_code == 200, r.text
    assert r.json()["thinking_depth"] is None

    r = c.get("/api/presets")
    assert r.status_code == 200
    assert next(p for p in r.json()["presets"] if p["id"] == pid)["thinking_depth"] is None


def test_http_rejects_invalid_thinking_depth():
    """非法档位 422（Literal 约束在 HTTP 层生效）。"""
    c = _client()
    r = c.post("/api/presets", json={
        "name": "T", "kind": "llm", "protocol": "openai_compat",
        "base_url": "https://x", "model_id": "M", "api_key": "k",
        "thinking_depth": "xhigh",
    })
    assert r.status_code == 422, r.text
