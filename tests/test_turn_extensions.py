"""通用会话回合扩展的边界与行为。"""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from doclens.web_v2.employee_chat_extension import EmployeeChatExtension
from doclens.web_v2.sessions_store import SessionsStore, SessionSummary, SessionType
from doclens.web_v2.turn_extensions import (
    CompositeTurnExtension, SessionTurnExtension, TurnContext, TurnContribution,
)


def _store(tmp_path):
    store = SessionsStore(tmp_path / "s.db")
    store.create(SessionSummary(
        id="s1", type=SessionType.CHAT, title="t", preview="",
        created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
    ))
    return store


def test_plain_session_has_no_employee_tools_or_stop_hook(tmp_path):
    ctx = TurnContext(session_id="s1", message="hello", slash_skill=None, history=[], store=_store(tmp_path))
    state = EmployeeChatExtension().prepare(ctx)
    assert not state.active and not state.tools and state.stop_hook is None
    assert not state.parallel_safe_tools


def test_persistent_skill_context_restores_employee_tools(tmp_path):
    store = _store(tmp_path)
    store.append_event("s1", "skill_context", {
        "name": "employee-orchestrator", "content": '<loaded-skill name="employee-orchestrator">body',
    })
    ctx = TurnContext(session_id="s1", message="继续", slash_skill=None, history=[], store=store)
    state = EmployeeChatExtension().prepare(ctx)
    assert state.active and len(state.tools) == 5 and state.stop_hook is not None
    assert state.parallel_safe_tools == frozenset({"get_assignment", "wait_assignment"})
    assert state.history_prefix[0]["content"].endswith("body")


def test_composite_merges_parallel_policy_from_active_extension():
    class Ext(SessionTurnExtension):
        def prepare(self, ctx):
            return TurnContribution(active=True, parallel_safe_tools=frozenset({"wait_custom"}))

    ctx = TurnContext(session_id="s", message="x", slash_skill=None, history=[])
    state = CompositeTurnExtension([EmployeeChatExtension(), Ext()]).prepare(ctx)
    assert state.parallel_safe_tools == frozenset({"wait_custom"})


def test_neutral_event_queries_do_not_expose_domain_projection(tmp_path):
    store = _store(tmp_path)
    store.append_event("s1", "start", {"owner": "main", "key": "one", "score": 999})
    sid = store.find_event_by_payload("start", {"owner": "main", "key": "one"})
    assert sid == "s1"
    assert store.find_event_by_payload("start", {"owner": "other", "key": "one"}) is None
    store.append_event("s1", "end", {"result": "ok", "score": 90})
    assert store.latest_event_payload("s1", "end") == {"result": "ok", "score": 90}
    facts = store.open_event_payloads_for(["s1"], "start", "end")
    assert facts == {"s1": {
        "start": {"owner": "main", "key": "one", "score": 999},
        "end": {"result": "ok", "score": 90},
    }}


def test_session_enrichment_returns_extra_fields_without_mutating_model(tmp_path):
    from doclens.web_v2 import employee_service as svc
    store = _store(tmp_path)
    summary = store.get("s1")
    summary.mode = "employee"
    store.append_event("s1", "assignment_start", {"employee_id": "e"})
    store.append_event("s1", "assignment_end", {"outcome": "passed", "score": 95, "iterations": 2})
    extra = svc.enrich_session_list([summary], store)
    # unconditional（ADR-0134）：免检通过的 passed 不代表过阈值，投影须能分辨；普通派活为 False
    # orchestration（ADR-0138）：派活会话属「编排类会话」，历史列表类别筛选据此投影
    assert extra["s1"]["assignment"] == {"outcome": "passed", "score": 95, "iterations": 2,
                                         "unconditional": False}
    assert extra["s1"]["orchestration"] is True
    assert set(extra["s1"]) == {"assignment", "orchestration"}
    assert not hasattr(summary, "assignment")
    # 免检通过的结束条 → 投影带 True，历史徽标据此显示「免检通过」而非「✓」
    now = datetime.now(timezone.utc)
    store.create(SessionSummary(id="s2", type=SessionType.CHAT, title="t", preview="",
                                created_at=now, updated_at=now))
    store.append_event("s2", "assignment_start", {"employee_id": "e"})
    store.append_event("s2", "assignment_end", {"outcome": "passed", "score": 40, "iterations": 1,
                                                "unconditional": True})
    s2 = store.get("s2")
    s2.mode = "employee"
    extra2 = svc.enrich_session_list([s2], store)
    assert extra2["s2"]["assignment"] == {"outcome": "passed", "score": 40, "iterations": 1,
                                          "unconditional": True}


def _plan(store, sql, params=()):
    with store._conn() as conn:
        return " | ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params))


def test_origin_lookup_queries_use_indexes_not_full_scan(tmp_path):
    """派活归属反查走索引，不随 session_items 增长退化为全表扫描（ADR-0068）。

    find_event_by_payload = 幂等查找（每次 dispatch）；sessions_with_open_event
    = 未结束派活（每个主会话回合结束 / 停止 / 删会话 / 清空历史都调）。
    守的是**查询计划**而非索引存在——SQL 改写或 schema 漂移让优化器放弃
    索引时在此失败，而不是等库变大后变慢才被发现。
    """
    store = _store(tmp_path)
    find_sql = (
        "SELECT session_id FROM session_items WHERE kind = ? AND "
        "json_extract(payload, '$.origin_scope') = ? AND "
        "json_extract(payload, '$.request_id') = ? ORDER BY seq ASC LIMIT 1"
    )
    find_plan = _plan(store, find_sql, ("assignment_start", "session:s1", "r1"))
    assert "SCAN session_items" not in find_plan, find_plan
    assert "idx_items_origin" in find_plan, find_plan

    open_sql = (
        "SELECT DISTINCT s.session_id FROM session_items s WHERE s.kind = ? "
        "AND NOT EXISTS (SELECT 1 FROM session_items e "
        "WHERE e.session_id = s.session_id AND e.kind = ?)"
    )
    open_plan = _plan(store, open_sql, ("assignment_start", "assignment_end"))
    assert "SCAN session_items" not in open_plan, open_plan
    assert "idx_items_kind" in open_plan, open_plan


def test_inactive_extension_finish_is_noop(tmp_path):
    extension = EmployeeChatExtension()
    ctx = TurnContext(session_id="s1", message="x", slash_skill=None, history=[], store=_store(tmp_path))
    state = extension.prepare(ctx)
    assert asyncio.run(extension.finish(ctx, state)) == []
