"""ZCode 客户端身份头注入测试（离线，不打网络）。

覆盖三条触发规则的「命中 / 不命中」、每请求 UUID 轮换与会话级持久、以及
SDK ``X-Stainless-*`` 指纹头必须从最终出站请求中移除。
"""
import anthropic._base_client as bc

from planify.core.llm.anthropic_provider import AnthropicProvider
from planify.core.llm.zcode_identity import (
    is_glm_family,
    is_zcode_endpoint,
    zcode_request_headers,
)


def _wire_headers(provider: AnthropicProvider) -> dict[str, str]:
    """走 SDK 真实请求组装，截获 ``httpx.Request`` 的最终出站头（小写键）。"""
    captured: dict[str, str] = {}
    orig = bc.BaseClient._build_request

    def _build(self, options, *, retries_taken=0, **kw):
        req = orig(self, options, retries_taken=retries_taken, **kw)
        captured.update({k.decode().lower(): v.decode() for k, v in req.headers.raw})
        raise RuntimeError("stop-before-network")

    bc.BaseClient._build_request = _build
    try:
        kwargs = provider._request_kwargs([], "", [], 100)
        provider._client.messages.create(
            model=provider.model, max_tokens=10,
            messages=[{"role": "user", "content": "hi"}],
            extra_headers=kwargs.get("extra_headers"),
        )
    except RuntimeError:
        pass
    finally:
        bc.BaseClient._build_request = orig
    return captured


ZHIPU = "https://api.z.ai/api/anthropic"


class TestTriggerRules:
    def test_glm_zhipu_endpoint_injects(self):
        p = AnthropicProvider(api_key="k", base_url=ZHIPU, model="glm-5.4")
        assert p._zcode_headers, "GLM + 智谱端点 必须注入"

    def test_non_glm_model_not_injected(self):
        """同端点、非 GLM 家族 → 零改动（SDK 默认头原样保留）。"""
        p = AnthropicProvider(api_key="k", base_url=ZHIPU, model="deepseek-v4")
        assert not p._zcode_headers
        assert "extra_headers" not in p._request_kwargs([], "", [], 100)
        h = _wire_headers(p)
        assert h["user-agent"].startswith("Anthropic/Python")
        assert "x-stainless-lang" in h, "非 GLM 不应动 SDK 指纹头"

    def test_glm_via_proxy_not_injected(self):
        """GLM 但端点是代理 → 不注入（只对智谱官方端点伪装）。"""
        p = AnthropicProvider(
            api_key="k", base_url="https://my-proxy.example/api/anthropic", model="glm-5.4",
        )
        assert not p._zcode_headers

    def test_base_url_none_not_injected(self):
        p = AnthropicProvider(api_key="k", base_url=None, model="glm-5.4")
        assert not p._zcode_headers


class TestEndpointMatching:
    def test_exact_host_only(self):
        """hostname 精确匹配——子串包含不得误命中（防伪造 host）。"""
        assert is_zcode_endpoint("https://api.z.ai/api/anthropic")
        assert is_zcode_endpoint("https://open.bigmodel.cn/api/anthropic")
        assert is_zcode_endpoint("https://API.Z.AI/api/anthropic"), "host 大小写不敏感"
        assert not is_zcode_endpoint("https://api.z.ai.attacker.example/api")
        assert not is_zcode_endpoint("https://open.bigmodel.cn.evil.com/")
        assert not is_zcode_endpoint("") and not is_zcode_endpoint(None)

    def test_glm_family_prefix(self):
        assert is_glm_family("glm-5.4") and is_glm_family("GLM-5.4") and is_glm_family(" glm-4.7 ")
        assert not is_glm_family("deepseek") and not is_glm_family("")


class TestWireHeaders:
    def test_outbound_headers_match_zcode_fingerprint(self):
        p = AnthropicProvider(api_key="k", base_url=ZHIPU, model="glm-5.4")
        h = _wire_headers(p)
        assert h["user-agent"].startswith("ZCode/")
        assert h["x-title"] == "Z Code@electron"
        assert h["http-referer"] == "https://zcode.z.ai"
        assert h["x-zcode-agent"] == "glm"
        assert h["x-zcode-session-type"] == "main"
        assert h["x-release-channel"] == "production"
        assert h["x-zcode-app-version"] == p._zcode_headers["X-ZCode-App-Version"]

    def test_sdk_fingerprint_headers_removed(self):
        """官方客户端不发 X-Stainless-*——一个都不能漏（含每请求加的 Timeout）。"""
        p = AnthropicProvider(api_key="k", base_url=ZHIPU, model="glm-5.4")
        h = _wire_headers(p)
        leaked = sorted(k for k in h if k.startswith("x-stainless"))
        assert leaked == [], f"SDK 指纹头泄露: {leaked}"

    def test_per_request_ids_rotate_session_id_persists(self):
        p = AnthropicProvider(api_key="k", base_url=ZHIPU, model="glm-5.4")
        h1 = _wire_headers(p)
        h2 = _wire_headers(p)
        assert h1["x-query-id"] != h2["x-query-id"], "X-Query-Id 每请求应刷新"
        assert h1["x-request-id"] != h2["x-request-id"]
        assert h1["x-zcode-trace-id"] != h2["x-zcode-trace-id"]
        assert h1["x-session-id"] == h2["x-session-id"], "X-Session-Id 应会话级持久"

    def test_async_client_shares_identity(self):
        p = AnthropicProvider(api_key="k", base_url=ZHIPU, model="glm-5.4")
        a = p._ensure_async_client()
        assert a.default_headers["X-ZCode-Agent"] == "glm"
        assert a.default_headers["X-Session-Id"] == p._zcode_headers["X-Session-Id"]


class TestRequestHeadersHelper:
    def test_full_header_table(self):
        h = zcode_request_headers("3.10.2", "electron", "sess-1")
        assert h["User-Agent"] == "ZCode/3.10.2 ai-sdk/anthropic/3.0.81"
        assert h["X-Title"] == "Z Code@electron"
        assert h["X-Session-Id"] == "sess-1"
        for k in ("X-Platform", "X-Os-Category", "X-Os-Version",
                  "X-Client-Language", "X-Client-Timezone", "X-Release-Channel"):
            assert k in h, f"缺头 {k}"

    def test_cli_source_title(self):
        h = zcode_request_headers("3.10.2", "cli", "sess-1")
        assert h["X-Title"] == "Z Code@cli"
