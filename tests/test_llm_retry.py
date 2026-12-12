# -*- coding: utf-8 -*-
"""主代理 LLM 调用瞬时 429/5xx 退避重试测试（2026-11-01 P2 修复）。

事故形态（debug_20261027.log:698）：tools=68 轮的长任务在循环 #66 撞
Kimi "engine is currently overloaded" 429——anthropic SDK 内建 2 次重试
耗尽后异常直穿 run_stream 的 except，emit_error 收场，68 轮成果整轮报废。
子代理早有 _chat_with_retry，主代理 StreamingAgent 缺同构机制。

修复契约：
1. retryable 异常（429 RateLimitError / APIConnectionError / 5xx）在
   **未发射任何字节**前按指数退避重试（默认 4 次尝试）；
2. 重试成功 → 正常产出，不丢轮；
3. 非retryable（如 401）不重试立即上抛；
4. 已发射字节后（首文本已 emit_text）不重试——防正文重复。
"""
import asyncio
import logging
from types import SimpleNamespace

import pytest

from planify.streaming.runner import StreamingAgent, is_retryable_llm_error
from planify.streaming.types import StreamingConfig


class _FakeRateLimitError(Exception):
    """仿 anthropic.RateLimitError（SDK 类名判别路径）。"""

    def __init__(self, msg="429 overloaded"):
        super().__init__(msg)


_FakeRateLimitError.__name__ = "RateLimitError"


class _FakeAuthError(Exception):
    pass


_FakeAuthError.__name__ = "AuthenticationError"


class _ScriptedProvider:
    """按脚本逐次产出 astream 行为（astream 为真 async 生成器函数，
    与真实 provider 同形——异常在迭代首个事件时抛出，而非调用时）。

    事件对象用 SimpleNamespace（runner 按鸭子类型读字段，同
    tests/test_stream_usage._UsageProvider 约定）。
    script 元素：{"fail": exc} 或 {"text": "..."}（流式事件后结束）。
    """

    def __init__(self, script):
        self.script = script
        self.calls = 0

    def _ev(self, **kw):
        base = dict(
            usage=None, block_index=None, block_type=None, tool_use_id=None,
            tool_name=None, text_delta=None, thinking_delta=None,
            input_json_delta=None, stop_reason=None,
        )
        base.update(kw)
        return SimpleNamespace(**base)

    async def astream(self, **kw):
        self.calls += 1
        step = self.script[min(self.calls - 1, len(self.script) - 1)]
        if "fail" in step:
            raise step["fail"]
        yield self._ev(type="content_block_delta", block_index=0,
                       text_delta=step.get("text", ""))
        yield self._ev(type="message_delta", stop_reason="end_turn")
        yield self._ev(type="message_stop")


class _CountingEmitter:
    """记 emit_text 次数的空 emitter。"""

    def __init__(self):
        self.texts = []
        self.errors = []
        self.usages = []

    async def emit_text(self, text, is_end=False):
        self.texts.append(text)

    async def emit_thinking(self, delta):
        pass

    async def emit_tool_call(self, tool_use_id, name, input_data, is_complete=False):
        pass

    async def emit_tool_result(self, tool_use_id, name, output, is_error=False):
        pass

    async def emit_done(self, session_id, summary=None, reason=None):
        pass

    async def emit_error(self, error, code=None):
        self.errors.append(str(error))

    async def emit_usage(self, usage):
        self.usages.append(usage)


def _make_agent(provider, emitter=None):
    tmp = SimpleNamespace(
        config=SimpleNamespace(workdir=".", assets_dir=None),
        skill_access_state=None,
    )
    return StreamingAgent(
        client=provider,
        model="mock",
        tools=[],
        tool_handlers={},
        emitter=emitter or _CountingEmitter(),
        config=StreamingConfig(compact_threshold=10**9),
        skills_loader=None,
        runtime=tmp,
    )


class TestRetryableClassification:
    def test_sdk_rate_limit_retryable(self):
        assert is_retryable_llm_error(_FakeRateLimitError())

    def test_sdk_5xx_retryable(self):
        e = _FakeAuthError()
        e.status_code = 503
        assert is_retryable_llm_error(e)

    def test_auth_not_retryable(self):
        assert not is_retryable_llm_error(_FakeAuthError())

    def test_4xx_not_retryable(self):
        e = _FakeAuthError()
        e.status_code = 400
        assert not is_retryable_llm_error(e)

    def test_planify_retryable_flag(self):
        from planify.core.llm.errors import LLMNetworkError

        assert is_retryable_llm_error(LLMNetworkError("x"))

    def test_glm_quota_exhausted_not_retryable(self):
        """GLM 1308（5 小时 / 每周使用上限）以 SDK RateLimitError 下发。

        2026-12-11 真机：类名白名单先短路成「可重试」，退避 3/6/12 秒共 4 次
        全部 429（额度窗口 1.5 小时后才重置），派活 31 秒报「模型服务暂时不可用」
        而模型其实可用。额度判定必须前移到类名白名单之前。
        """
        import httpx
        import anthropic
        from planify.core.llm.provider_context import mark_provider_error

        body = {"type": "error", "error": {
            "type": "rate_limit_error", "code": "1308",
            "message": "[1308][已达到 5 小时的使用上限。您的限额将在 2026-12-11 20:12:43 重置。]",
        }}
        req = httpx.Request("POST", "https://open.bigmodel.cn/api/anthropic/v1/messages")
        exc = anthropic.RateLimitError("429", response=httpx.Response(429, request=req, json=body), body=body)
        mark_provider_error(exc, "glm")
        assert not is_retryable_llm_error(exc)
        # 文案带重置时刻，且不再说「模型服务暂时不可用」
        from planify.core.llm.retry_policy import user_facing_llm_error

        msg = user_facing_llm_error(exc)
        assert "额度已用完" in msg and "2026-12-11 20:12:43" in msg
        assert "模型服务暂时不可用" not in msg

    def test_glm_real_rate_limit_still_retryable(self):
        """GLM 真限流（1302 并发过高）仍应可重试——额度判定不能把限流也吞掉。"""
        import httpx
        import anthropic
        from planify.core.llm.provider_context import mark_provider_error

        body = {"type": "error", "error": {
            "type": "rate_limit_error", "code": "1302", "message": "[1302][并发数过高]"}}
        req = httpx.Request("POST", "https://open.bigmodel.cn/api/anthropic/v1/messages")
        exc = anthropic.RateLimitError("429", response=httpx.Response(429, request=req, json=body), body=body)
        mark_provider_error(exc, "glm")
        assert is_retryable_llm_error(exc)

    def test_provider_marked_on_stream_entry_error(self):
        """provider 层必须在 ``__aenter__`` 异常上贴标记，否则分类器认不出是哪家。

        2026-12-11 真机：429 在 `async with client.messages.stream()` 的
        `__aenter__` 抛出，而它原本在 try 之外，异常上没有 _planify_provider，
        业务码表查不到，额度耗尽退化成可重试的通用 429。
        """
        from planify.core.llm.anthropic_provider import AnthropicProvider
        from planify.core.llm.provider_context import provider_of

        class _Boom:
            def __init__(self, exc):
                self._exc = exc

            def __enter__(self):
                raise self._exc

            def __exit__(self, *a):
                return False

            async def __aenter__(self):
                raise self._exc

            async def __aexit__(self, *a):
                return False

        err = RuntimeError("429 quota")
        provider = AnthropicProvider.__new__(AnthropicProvider)
        provider.base_url = "https://open.bigmodel.cn/api/anthropic"
        provider.model = "glm-5.4"
        provider.thinking_depth = "auto"

        class _Client:
            class messages:  # noqa: N801
                @staticmethod
                def stream(**kw):
                    return _Boom(err)

        provider._client = _Client()
        provider._async_client = _Client()
        provider._ensure_async_client = lambda: _Client()

        with pytest.raises(RuntimeError):
            list(provider.stream([{"role": "user", "content": "x"}], "", []))
        assert provider_of(err) == "glm"


class Test429Retry:
    def test_transient_429_retried_then_success(self, monkeypatch, caplog):
        """前两次 429、第三次成功 → 正常产出，不 emit_error。"""
        monkeypatch.setattr(asyncio, "sleep", lambda s: _instant_sleep(s))
        provider = _ScriptedProvider([
            {"fail": _FakeRateLimitError()},
            {"fail": _FakeRateLimitError()},
            {"text": "成功了"},
        ])
        emitter = _CountingEmitter()
        sa = _make_agent(provider, emitter)
        with caplog.at_level(logging.INFO, logger="planify.streaming.runner"):
            asyncio.run(sa.run_stream([], "问题", "sid"))
        assert provider.calls == 3, "两次 429 后第三次应成功"
        assert "".join(emitter.texts).startswith("成功了")
        assert not emitter.errors
        warns = [r.getMessage() for r in caplog.records if "可重试失败" in r.getMessage()]
        assert len(warns) == 2, f"应有两条退避 WARNING，实际: {warns}"

    def test_non_retryable_raises_immediately(self, caplog):
        provider = _ScriptedProvider([{"fail": _FakeAuthError()}])
        emitter = _CountingEmitter()
        sa = _make_agent(provider, emitter)
        with caplog.at_level(logging.INFO, logger="planify.streaming.runner"):
            asyncio.run(sa.run_stream([], "问题", "sid"))
        assert provider.calls == 1, "401 不应重试"
        assert emitter.errors, "非重试异常应 emit_error 收场"

    def test_exhausted_retries_fail_round(self, monkeypatch):
        monkeypatch.setattr(asyncio, "sleep", lambda s: _instant_sleep(s))
        provider = _ScriptedProvider([{"fail": _FakeRateLimitError("持续过载")}])
        emitter = _CountingEmitter()
        sa = _make_agent(provider, emitter)
        asyncio.run(sa.run_stream([], "问题", "sid"))
        assert provider.calls == 4, "默认 4 次尝试全耗尽"
        assert emitter.errors


async def _instant_sleep(s):
    """测试内 sleep 立即返回（退避不真等）。"""
    return None


def _instant_sleep_sync(s):
    return None


class TestPendingWorkGuard:
    """未完成工作退出护栏（2026-12-11）：编排者必须等所有派活有结局才能结束。

    真机：派活后编排者立刻输出「派活在后台运行，你回来说一句进度如何」并结束回合，
    等待被转嫁给用户。技能文档改了，但提示词不是保证——这里测机制。
    """

    def _run(self, provider, check, emitter=None):
        agent = _make_agent(provider, emitter=emitter)
        agent.pending_work_check = check
        return asyncio.run(agent.run_stream(
            [{"role": "user", "content": "做竞品分析"}], "做竞品分析", "sess-pw"))

    def test_turn_pulled_back_when_work_pending(self):
        """首次纯文字终答被拉回；第二次仍想结束——护栏继续拦（不限次）。"""
        provider = _ScriptedProvider([
            {"text": "已派发，后台运行中"},     # 第 1 次：想结束 → 被拉回
            {"text": "仍在等"},                 # 第 2 次：还想结束 → 再拉回
        ])
        state = {"n": 0}

        def check():
            state["n"] += 1
            return "仍在运行的派活：研究员（a1）" if state["n"] <= 2 else ""

        emitter = _CountingEmitter()
        self._run(provider, check, emitter=emitter)
        # 两次终答都被拉回 → 模型被再次调用
        assert provider.calls >= 2
        assert state["n"] >= 2

    def test_turn_ends_when_nothing_pending(self):
        """无未完成项 → 一次终答即结束，不多调模型。"""
        provider = _ScriptedProvider([{"text": "完成"}])
        self._run(provider, lambda: "")
        assert provider.calls == 1

    def test_work_completes_then_turn_ends(self):
        """拉回后派活结束（判定转空）→ 允许结束。"""
        provider = _ScriptedProvider([
            {"text": "还在跑"}, {"text": "核验完毕，交付如下"},
        ])
        state = {"n": 0}

        def check():
            state["n"] += 1
            return "仍在运行" if state["n"] == 1 else ""

        self._run(provider, check)
        assert provider.calls == 2

    def test_check_exception_is_fail_open(self):
        """判定器抛错 → 放行（宁可漏拦，不可把回合钉死）。"""
        provider = _ScriptedProvider([{"text": "完成"}])

        def boom():
            raise RuntimeError("db locked")

        self._run(provider, boom)
        assert provider.calls == 1

    def test_none_check_keeps_old_behavior(self):
        """未注入判定（CLI/TUI 等未接线宿主）→ 行为不变。"""
        provider = _ScriptedProvider([{"text": "完成"}])
        agent = _make_agent(provider)
        agent.pending_work_check = None
        asyncio.run(agent.run_stream([{"role": "user", "content": "x"}], "x", "s"))
        assert provider.calls == 1
