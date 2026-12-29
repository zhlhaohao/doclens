"""思考内容全文（thinking）持久化与展示层契约测试（2026-12-29）。

契约：
- emitter 全程累积 thinking_delta 到 get_thinking_full()（不受 4K 尾部滑窗缓冲截断）；
- persist_round 将 thinking 写进 message_ai payload（正文为空但有思考也落库）；
- thinking 不进入 content、不被会话搜索命中、不进 LLM 回放；
- 经 TestClient 走 GET /api/sessions/{id} 验证 HTTP 层原样返回 thinking。
"""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from doclens.web_v2.api._chat_emitter import ChatEventEmitter
from doclens.web_v2.api.errors import register_error_handlers
from doclens.web_v2.api import sessions as sessions_api
from doclens.web_v2.sessions_store import SessionSummary, SessionType, SessionsStore
from planify.streaming.types import StreamEvent, StreamEventType


@pytest.fixture()
def store(tmp_path):
    st = SessionsStore(tmp_path / "sessions.db")
    now = datetime.now(timezone.utc)
    st.create(SessionSummary(
        id="S1", type=SessionType.CHAT, title="思考", preview="",
        created_at=now, updated_at=now,
    ))
    st.ensure_message_user("S1", "问题")
    return st


def _feed_thinking(em: ChatEventEmitter, chunks: list[str]) -> None:
    async def _run():
        for c in chunks:
            await em.emit(StreamEvent(event_type=StreamEventType.THINKING, data={"delta": c}))
        await em.emit(StreamEvent(event_type=StreamEventType.TEXT, data={"text": "最终正文", "is_end": True}))

    asyncio.run(_run())


def test_emitter_thinking_full_not_capped_by_tail(store):
    em = ChatEventEmitter(None)
    long_a = "甲" * 3000
    long_b = "乙" * 3000
    _feed_thinking(em, [long_a, long_b])
    full = em.get_thinking_full()
    assert full == long_a + long_b  # 6000 字符全文保留
    assert em.get_thinking_tail() == long_b  # 4K 尾部缓冲仍截到 4096
    assert len(em.get_thinking_tail()) <= em.THINKING_TAIL_CHARS


def _persist(store, em: ChatEventEmitter):
    from doclens.web_v2.round_finalizer import persist_round
    agent = SimpleNamespace(round_start_index=1, last_compaction=None, round_cleared_tool_use_ids=[])
    return persist_round(
        store, "S1", history=[{"role": "user", "content": "问题"}], message="问题",
        agent=agent, emitter=em, round_start=0, loaded_skill_marker="__SKILL__",
        display_text="策展正文",
    )


def test_persist_round_and_http_detail_returns_thinking_isolated(store, monkeypatch):
    em = ChatEventEmitter(None)
    _feed_thinking(em, ["第一段推理\n\n", "第二段推理"])
    outcome = _persist(store, em)
    assert outcome.text == "策展正文"

    items = store.get_detail("S1")
    ai = [i for i in items if i.kind == "message_ai"]
    assert len(ai) == 1
    payload = json.loads(ai[0].payload)
    assert payload["content"] == "策展正文"
    assert payload["thinking"] == "第一段推理\n\n第二段推理"

    # 会话搜索（TEXT 与 ALL）均不因 thinking 命中
    found_text, _ = store.search(SessionType.CHAT, "第二段推理")
    assert len(found_text) == 0
    from doclens.web_v2.sessions_store import SessionSearchScope
    found_all, _ = store.search(SessionType.CHAT, "第二段推理", scope=SessionSearchScope.ALL)
    assert len(found_all) == 0

    # LLM 上下文回放不含 thinking
    history = store.get_chat_history("S1")
    assert "第一段推理" not in json.dumps(history, ensure_ascii=False)

    # HTTP 层 TestClient 验证会话详情返回 thinking
    monkeypatch.setattr(sessions_api, "_get_store", lambda: store)
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(sessions_api.router, prefix="/api")
    with TestClient(app) as client:
        r = client.get("/api/sessions/S1")
        assert r.status_code == 200
        detail_items = r.json()["items"]
        ai_items = [it for it in detail_items if it["kind"] == "message_ai"]
        assert len(ai_items) == 1
        assert json.loads(ai_items[0]["payload"])["thinking"] == "第一段推理\n\n第二段推理"


def test_persist_round_empty_thinking_keeps_legacy_shape(store):
    em = ChatEventEmitter(None)
    _feed_thinking(em, [])
    _persist(store, em)
    ai = [i for i in store.get_detail("S1") if i.kind == "message_ai"][0]
    payload = json.loads(ai.payload)
    assert "thinking" not in payload


def test_thinking_segments_separated_by_blank_line_across_tools():
    em = ChatEventEmitter(None)

    async def _run():
        # 第 1 段思考拆成多个流式增量（段内不加分隔）
        await em.emit(StreamEvent(event_type=StreamEventType.THINKING, data={"delta": "Let's run batch "}))
        await em.emit(StreamEvent(event_type=StreamEventType.THINKING, data={"delta": "search."}))
        # 工具调用 + 工具结果打断思考
        await em.emit(StreamEvent(event_type=StreamEventType.TOOL_CALL, data={"is_complete": True, "tool_use_id": "t1", "name": "batch_search", "input": {}}))
        await em.emit(StreamEvent(event_type=StreamEventType.TOOL_RESULT, data={"tool_use_id": "t1", "output": "ok"}))
        # 第 2 段思考开头应自动补 \n\n，且 SSE 增量同样带分隔
        await em.emit(StreamEvent(event_type=StreamEventType.THINKING, data={"delta": "Search results show"}))
        # progress 心跳不应切断正在进行的思考段
        await em.emit(StreamEvent(event_type=StreamEventType.PROGRESS, data={}))
        await em.emit(StreamEvent(event_type=StreamEventType.THINKING, data={"delta": " weird."}))

    asyncio.run(_run())
    assert em.get_thinking_full() == "Let's run batch search.\n\nSearch results show weird."
