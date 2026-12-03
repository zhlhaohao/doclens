"""历史会话搜索（ADR-0062）：会话级过滤、范围二分、只匹配字符串叶子值。

范围 TEXT = 对话正文（message_user/ai.content），不含 tool_calls；
范围 ALL  = 正文 + 过程产物（tool_calls / raw_messages / tool_trace），
            排除 compacted / skill_context / usage；
不判 rewind 边界（死段照常命中）；整串子串、不区分大小写；键名不命中。
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from doclens.web_v2.api.sessions import clear_sessions, list_sessions
from doclens.web_v2.sessions_store import (
    SessionSearchScope,
    SessionSummary,
    SessionType,
    SessionsStore,
)


@pytest.fixture()
def store(tmp_path):
    return SessionsStore(tmp_path / "sessions.db")


def _mk(st: SessionsStore, sid: str, title: str, ago_min: int = 0, starred: bool = False):
    now = datetime.now(timezone.utc) - timedelta(minutes=ago_min)
    st.create(SessionSummary(
        id=sid, type=SessionType.CHAT, title=title, preview="p",
        created_at=now, updated_at=now,
    ))
    if starred:
        st.set_starred(sid, True)


def _ids(items):
    return sorted(s.id for s in items)


@pytest.fixture()
def seeded(store):
    """A: 正文命中；B: 仅 tool_calls 命中；C: 仅 raw_messages 命中；D: 仅 compacted 命中；
    E: 仅 skill_context 命中；F: 仅键名「role」；G: 仅 images base64 命中；H: 不相关。"""
    _mk(store, "A", "正文会话", 10)
    store.ensure_message_user("A", "帮我查一下 pytest 超时怎么修")
    store.append_message_ai("A", "用 -x --timeout=30", [])

    _mk(store, "B", "工具会话", 20)
    store.ensure_message_user("B", "随便问问")
    store.append_message_ai("B", "好的", [{"name": "grep", "input": {"p": "timeout_"}, "output": "N/A"}])

    _mk(store, "C", "原始会话", 30)
    store.ensure_message_user("C", "问题")
    store.append_message_ai("C", "答", [])
    store.append_raw_messages("C", [
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "x", "input": {"q": "timeout_"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]},
    ])

    _mk(store, "D", "压缩会话", 40)
    store.ensure_message_user("D", "新问题")
    store.append_message_ai("D", "答", [])
    store.append_compacted("D", [{"role": "user", "content": "旧对话提到 timeout_"}], 1)

    _mk(store, "E", "技能会话", 50)
    store.ensure_message_user("E", "问题")
    store.append_message_ai("E", "答", [])
    store._append_item("E", "skill_context", {"name": "kb", "content": "skill body timeout_"})

    _mk(store, "F", "键名会话", 60)
    store.ensure_message_user("F", "无关内容")
    store.append_message_ai("F", "无关回答", [])

    _mk(store, "G", "图片会话", 70)
    store.ensure_message_user("G", "看这张图", images=[{"data": "timeout_BASE64", "media_type": "image/png"}])
    store.append_message_ai("G", "看到了", [])

    _mk(store, "H", "不相关", 5)
    store.ensure_message_user("H", "完全无关")
    store.append_message_ai("H", "无关", [])
    return store


class TestScopeText:
    def test_matches_content_only(self, seeded):
        items, matched = seeded.search(SessionType.CHAT, "pytest 超时")
        assert _ids(items) == ["A"] and matched == 1

    def test_tool_calls_not_searched(self, seeded):
        items, matched = seeded.search(SessionType.CHAT, "timeout_")
        assert items == [] and matched == 0

    def test_case_insensitive(self, seeded):
        items, _ = seeded.search(SessionType.CHAT, "PYTEST")
        assert _ids(items) == ["A"]

    def test_ai_content_also_matches(self, seeded):
        items, _ = seeded.search(SessionType.CHAT, "--timeout=30")
        assert _ids(items) == ["A"]

    def test_whole_substring_no_word_split(self, seeded):
        """整串子串：词序颠倒 / 中间多空格不命中。"""
        assert seeded.search(SessionType.CHAT, "超时 pytest")[0] == []
        assert seeded.search(SessionType.CHAT, "pytest  超时")[0] == []

    def test_strips_outer_whitespace(self, seeded):
        assert _ids(seeded.search(SessionType.CHAT, "  pytest  ")[0]) == ["A"]

    def test_blank_query_no_match(self, seeded):
        assert seeded.search(SessionType.CHAT, "   ") == ([], 0)

    def test_sorting_follows_normal_rules(self, store):
        """命中结果 starred DESC, updated_at DESC，与普通列表一致。"""
        _mk(store, "old", "旧", 30, starred=True)
        _mk(store, "new", "新", 5)
        _mk(store, "mid", "中", 15)
        for sid in ("old", "new", "mid"):
            store.ensure_message_user(sid, "hit")
        items, _ = store.search(SessionType.CHAT, "hit")
        assert [s.id for s in items] == ["old", "new", "mid"]

    def test_pagination_over_hits(self, store):
        for i in range(5):
            _mk(store, f"s{i}", f"s{i}", i)
            store.ensure_message_user(f"s{i}", "hit")
        p1, matched = store.search(SessionType.CHAT, "hit", limit=2, offset=0)
        p2, _ = store.search(SessionType.CHAT, "hit", limit=2, offset=2)
        assert matched == 5 and len(p1) == 2 and len(p2) == 2
        assert {s.id for s in p1}.isdisjoint({s.id for s in p2})

    def test_dead_segment_after_rewind_still_matches(self, store):
        """不判 rewind 边界：回退掉的死段照常命中。"""
        _mk(store, "R", "回退会话")
        store.ensure_message_user("R", "被回退的旧问题 deadword")
        store.append_message_ai("R", "旧答案", [])
        store.append_rewound("R", 0, [], [])
        store.ensure_message_user("R", "新问题")
        store.append_message_ai("R", "新答案", [])
        items, _ = store.search(SessionType.CHAT, "deadword")
        assert _ids(items) == ["R"]


class TestScopeAll:
    def test_tool_calls_searched(self, seeded):
        items, _ = seeded.search(SessionType.CHAT, "timeout_", scope=SessionSearchScope.ALL)
        assert "B" in _ids(items)

    def test_raw_messages_searched(self, seeded):
        items, _ = seeded.search(SessionType.CHAT, "timeout_", scope=SessionSearchScope.ALL)
        assert "C" in _ids(items)

    def test_compacted_excluded(self, seeded):
        assert "D" not in _ids(seeded.search(SessionType.CHAT, "timeout_", scope=SessionSearchScope.ALL)[0])

    def test_skill_context_excluded(self, seeded):
        assert "E" not in _ids(seeded.search(SessionType.CHAT, "timeout_", scope=SessionSearchScope.ALL)[0])

    def test_exact_hit_set(self, seeded):
        items, matched = seeded.search(SessionType.CHAT, "timeout_", scope=SessionSearchScope.ALL)
        assert _ids(items) == ["B", "C"] and matched == 2

    def test_images_skipped(self, seeded):
        """对话图片 base64 不进匹配（既慢又污染）。"""
        assert seeded.search(SessionType.CHAT, "timeout_BASE64", scope=SessionSearchScope.ALL) == ([], 0)


class TestJsonKeysNotMatched:
    def test_key_name_role_does_not_match(self, seeded):
        """键名（role/content/name/input）不算——否则「搜全部」命中全部会话。"""
        assert seeded.search(SessionType.CHAT, "role", scope=SessionSearchScope.ALL) == ([], 0)

    def test_key_name_tool_use_id_does_not_match(self, seeded):
        assert seeded.search(SessionType.CHAT, "tool_use_id", scope=SessionSearchScope.ALL) == ([], 0)


class TestLiteralMatching:
    def test_percent_is_literal(self, store):
        """``%`` 走字面子串，不是 LIKE 通配符：搜「100%」不命中「100x」。"""
        _mk(store, "P", "百分号")
        store.ensure_message_user("P", "进度 100x 完成")
        _mk(store, "Q", "真百分号")
        store.ensure_message_user("Q", "真的 100% 完成")
        assert _ids(store.search(SessionType.CHAT, "100%")[0]) == ["Q"]

    def test_underscore_is_literal(self, seeded):
        """``timeout_`` 命中「timeout_」也命中「timeout_abc」（子串），但不把 _ 当单字符通配。"""
        _mk(seeded, "U", "下划线")
        seeded.ensure_message_user("U", "timeoutX 后缀")
        assert "U" not in _ids(seeded.search(SessionType.CHAT, "timeout_")[0])


class TestClearLimitedToHits:
    def test_clear_only_deletes_hit_unstarred(self, seeded):
        """搜索态清空：只删命中的非星标会话，其余不动。"""
        deleted, skipped, ids = seeded.delete_by_type(
            SessionType.CHAT, q="timeout_", scope=SessionSearchScope.ALL,
        )
        assert deleted == 2 and set(ids) == {"B", "C"}
        remaining = {s.id for s in seeded.list(SessionType.CHAT)}
        assert remaining == {"A", "D", "E", "F", "G", "H"}

    def test_starred_in_hits_skipped_and_counted(self, seeded):
        seeded.set_starred("B", True)
        deleted, skipped, ids = seeded.delete_by_type(
            SessionType.CHAT, q="timeout_", scope=SessionSearchScope.ALL,
        )
        assert deleted == 1 and skipped == 1 and ids == ["C"]
        assert seeded.get("B") is not None

    def test_no_hits_deletes_nothing(self, seeded):
        assert seeded.delete_by_type(SessionType.CHAT, q="zzz_none") == (0, 0, [])

    def test_no_q_keeps_legacy_behavior(self, seeded):
        """不给 q = 原行为：删全部非星标。"""
        deleted, _, _ = seeded.delete_by_type(SessionType.CHAT)
        assert deleted == 8


class TestEndpoint:
    def test_list_with_q_and_scope(self, seeded, monkeypatch):
        monkeypatch.setattr("doclens.web_v2.api.sessions._get_store", lambda: seeded)
        res = asyncio.run(list_sessions(SessionType.CHAT, 50, 0, "timeout_", SessionSearchScope.ALL))
        assert _ids(res.sessions) == ["B", "C"] and res.matched == 2 and res.returned == 2

    def test_list_without_q_matched_is_none(self, seeded, monkeypatch):
        monkeypatch.setattr("doclens.web_v2.api.sessions._get_store", lambda: seeded)
        res = asyncio.run(list_sessions(SessionType.CHAT, 50, 0))
        assert res.matched is None and len(res.sessions) == 8

    def test_list_q_default_scope_is_text(self, seeded, monkeypatch):
        """scope 缺省 = text：默认不搜工具往返。"""
        monkeypatch.setattr("doclens.web_v2.api.sessions._get_store", lambda: seeded)
        res = asyncio.run(list_sessions(SessionType.CHAT, 50, 0, "timeout_"))
        assert res.sessions == [] and res.matched == 0

    def test_clear_with_q(self, seeded, monkeypatch):
        monkeypatch.setattr("doclens.web_v2.api.sessions._get_store", lambda: seeded)
        monkeypatch.setattr("doclens.web_v2.api.sessions.cleanup_all_tmp", lambda *_: None)
        monkeypatch.setattr("doclens.web_v2.api.sessions.grant_clear_all", lambda: None)
        monkeypatch.setattr("doclens.web_v2.chat_runner.running_sessions", lambda: ())
        monkeypatch.setattr(
            "doclens.web_v2.deps.get_rewind_tracker",
            lambda: type("T", (), {"purge": staticmethod(lambda *_: None)})(),
        )
        res = asyncio.run(clear_sessions(SessionType.CHAT, "timeout_", SessionSearchScope.ALL))
        assert res == {"ok": True, "deleted_count": 2, "skipped_starred": 0}
        assert {s.id for s in seeded.list(SessionType.CHAT)} == {"A", "D", "E", "F", "G", "H"}
