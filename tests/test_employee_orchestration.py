"""数字员工会话编排服务与工具（ADR-0067）。"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from doclens.web_v2 import employee_runner as er
from doclens.web_v2 import employee_service as svc
from doclens.web_v2 import employee_tools
from doclens.web_v2 import employees_store as es
from doclens.web_v2.sessions_store import SessionsStore, SessionSummary, SessionType


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "get_global_cortex_dir", lambda: tmp_path / "global")
    er._active.clear()
    yield
    er._active.clear()


def _session(store, sid="a1", mode=er.SESSION_MODE):
    now = datetime.now(timezone.utc)
    store.create(SessionSummary(id=sid, type=SessionType.CHAT, title="t", preview="",
                                mode=mode, created_at=now, updated_at=now))


def _assignment(store, sid="a1", *, outcome=er.OUTCOME_PASSED, scope="session:main", key="research-1"):
    _session(store, sid)
    store.append_event(sid, er.KIND_START, {
        "employee_id": "e1", "employee_name": "researcher", "artifact_dir": "员工产物/a1",
        "work_mode": er.MODE_WORK_FIRST, "origin_scope": scope, "request_id": key,
    })
    if outcome is not None:
        store.append_event(sid, er.KIND_END, {
            "employee_id": "e1", "outcome": outcome, "score": 95 if outcome == er.OUTCOME_PASSED else 70,
            "iterations": 2, "tokens_spent": 123, "token_budget": 1000,
        })


def test_capability_summary_exposes_skills_not_private_configuration(tmp_path, monkeypatch):
    root = tmp_path / "global" / "employee_presets" / "_test" / "skills" / "paper-survey"
    root.mkdir(parents=True)
    (root / "SKILL.md").write_text("---\nname: paper-survey\ndescription: 论文检索与综述\n---\n", encoding="utf-8")
    review = root.parent / "paper-review"
    review.mkdir()
    (review / "SKILL.md").write_text("---\nname: paper-review\ndescription: 秘密评审法\n---\n", encoding="utf-8")
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets", lambda kind=None: [{"id": "p1", "kind": "llm"}])
    from doclens.web_v2.models.employee import EmployeeCreate
    es.create_employee(EmployeeCreate(
        name="researcher", description="研究员", prompt="私有提示词", model_preset_id="p1",
        artifact_root="员工产物/research", review_criteria="私有标准", review_skill="paper-review",
        skills_allow=["paper-survey"],
    ))
    result = svc.list_employees()
    emp = result["employees"][0]
    assert emp["skills"] == [{"name": "paper-survey", "description": "论文检索与综述"}]
    assert emp["available"] is True and emp["work_mode"] == er.MODE_WORK_FIRST
    # ADR-0134：两个标记对编排者可见——派活前就该知道这单有没有门槛、能写哪里
    assert emp["unconditional_pass"] is False and emp["workdir_write"] is False
    serialized = json.dumps(result, ensure_ascii=False)
    assert "私有提示词" not in serialized and "秘密评审法" not in serialized
    assert "review_skill" not in emp and "model_preset_id" not in emp and "tools_allow" not in emp
    es.create_employee(EmployeeCreate(
        name="bee", description="工蜂", prompt="p", model_preset_id="p1", artifact_root="员工产物/工蜂",
        review_criteria="c", review_skill="paper-review", workdir_write=True, unconditional_pass=True,
    ))
    bee = next(e for e in svc.list_employees()["employees"] if e["name"] == "bee")
    assert bee["unconditional_pass"] is True and bee["workdir_write"] is True


def test_get_assignment_structures_delivery_and_unqualified_state(tmp_path, monkeypatch):
    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    _assignment(store, outcome=er.OUTCOME_EXHAUSTED)
    store.append_event("a1", er.KIND_REVIEW, {"score": 70, "issues": ["缺来源"], "summary": "未完成"})
    store.append_event("a1", er.KIND_DELIVERY, {
        "summary": "部分调研", "deliverables": [{"path": "papers.md", "exists": True}],
        "modified_files": [], "verified": True,
    })
    result = svc.get_assignment("a1")
    json.dumps(result)  # MCP/主会话工具必须可直接序列化（含时间戳）
    assert result["status"] == "failed" and result["qualified"] is False
    assert result["unqualified_delivery"] is True and result["delivery_verified"] is True
    assert result["deliverables"][0]["path"] == "papers.md"
    assert result["latest_review"]["issues"] == ["缺来源"] and result["tokens_spent"] == 123


def test_idempotent_lookup_covers_completed_assignments(tmp_path, monkeypatch):
    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    _assignment(store)
    found = svc.find_assignment("session:main", "research-1")
    assert found["assignment_id"] == "a1"
    assert svc.find_assignment("session:other", "research-1") is None
    assert svc.find_assignment("session:main", "research-2") is None


def test_dispatch_validates_request_key_before_employee(tmp_path, monkeypatch):
    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    with pytest.raises(er.DispatchError) as exc:
        asyncio.run(svc.dispatch_employee("e1", "task", request_id="bad key", origin_scope="session:s"))
    assert exc.value.code == "INVALID_REQUEST_ID"


def test_wait_timeout_does_not_stop_assignment(tmp_path, monkeypatch):
    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    _assignment(store, outcome=None)
    state = er.AssignmentState(session_id="a1", employee_id="e1", employee_name="r",
                               artifact_dir=Path("a"), started_at="now")
    er._active["a1"] = state
    result = asyncio.run(svc.wait_assignment("a1", 0))
    assert result["status"] == "running" and not state.stop_requested
    with pytest.raises(er.DispatchError) as exc:
        asyncio.run(svc.wait_assignment("a1", 61))
    assert exc.value.code == "INVALID_TIMEOUT"


def test_origin_cascade_stops_only_owned_running_assignments(tmp_path, monkeypatch):
    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    _assignment(store, "mine", outcome=None, scope="session:main")
    _assignment(store, "other", outcome=None, scope="session:other")
    _assignment(store, "done", outcome=er.OUTCOME_PASSED, scope="session:main")
    stopped = []
    monkeypatch.setattr(er, "stop", lambda sid: stopped.append(sid) or True)
    assert svc.stop_for_origin("main") == ["mine"]
    assert stopped == ["mine"]


# ---------------------------------------------------------------------------
# 回合结束不停止派活（2026-12-11 修订，原为级联停止）
# ---------------------------------------------------------------------------


def _running_store(tmp_path, monkeypatch):
    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    now = datetime.now(timezone.utc)
    store.create(SessionSummary(id="main", type=SessionType.CHAT, title="主会话", preview="",
                                created_at=now, updated_at=now))
    _assignment(store, "a-run", outcome=None, scope="session:main")
    _assignment(store, "a-done", outcome=er.OUTCOME_PASSED, scope="session:main")
    return store


def test_turn_end_does_not_stop_running_assignments(tmp_path, monkeypatch):
    """真机（2026-12-11）：万字任务的派活跑了 3.5 分钟、图已画完，被回合结束钩子杀掉。
    现在回合自然结束**不停止**，只返回仍在运行的清单。"""
    store = _running_store(tmp_path, monkeypatch)
    stopped = []
    monkeypatch.setattr(er, "stop", lambda sid: stopped.append(sid) or True)
    pending = svc.finish_origin("main")
    assert [a["assignment_id"] for a in pending] == ["a-run"]   # 已结束的不在内
    assert stopped == []                                          # 关键：没有停任何派活


def test_turn_end_extension_reports_pending_without_stopping(tmp_path, monkeypatch):
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    store = _running_store(tmp_path, monkeypatch)
    stopped = []
    monkeypatch.setattr(er, "stop", lambda sid: stopped.append(sid) or True)
    ctx = _turn_ctx(session_id="main", store=store)
    events = asyncio.run(EmployeeChatExtension().finish(ctx, SimpleNamespace(active=True)))
    assert stopped == []
    assert len(events) == 1 and events[0]["level"] == "info"
    assert "a-run" in events[0]["message"] and "未被停止" in events[0]["message"]
    # 不再引导用户「稍后回来问」——等待是编排者的职责（2026-12-11 晚）
    assert "稍后回来" not in events[0]["message"]
    assert "已停止" not in events[0]["message"]
    notice = json.loads(store.get_events("main", "orchestration_notice")[0].payload)
    assert notice["assignment_ids"] == ["a-run"] and notice["stopped"] is False


def test_turn_end_without_pending_is_silent(tmp_path, monkeypatch):
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    ctx = _turn_ctx(session_id="main", store=store)
    assert asyncio.run(EmployeeChatExtension().finish(ctx, SimpleNamespace(active=True))) == []


def test_prepare_injects_pending_assignments_for_next_turn(tmp_path, monkeypatch):
    """用户回来问一句：prepare 把仍在运行的派活清单注入历史，编排者据此接上。"""
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    store = _running_store(tmp_path, monkeypatch)
    store.append_event("main", "skill_context", {
        "name": "employee-orchestrator", "content": '<loaded-skill name="employee-orchestrator">body',
    })
    ctx = _turn_ctx(session_id="main", store=store, message="进度如何")
    state = EmployeeChatExtension().prepare(ctx)
    assert state.active and state.stop_hook is not None          # 用户主动停止仍级联
    pending = [p for p in state.history_prefix if p["content"].startswith("<pending-assignments>")]
    assert len(pending) == 1
    text = pending[0]["content"]
    assert "a-run" in text and "a-done" not in text             # 只列运行中的
    assert "get_assignment" in text and "不要主动替他决定停止" in text


def test_prepare_without_pending_has_no_pending_prefix(tmp_path, monkeypatch):
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    now = datetime.now(timezone.utc)
    store.create(SessionSummary(id="main", type=SessionType.CHAT, title="主会话", preview="",
                                created_at=now, updated_at=now))
    store.append_event("main", "skill_context", {
        "name": "employee-orchestrator", "content": '<loaded-skill name="employee-orchestrator">body',
    })
    state = EmployeeChatExtension().prepare(_turn_ctx(session_id="main", store=store))
    assert not any(p["content"].startswith("<pending-assignments>") for p in state.history_prefix)


def test_user_stop_still_cascades(tmp_path, monkeypatch):
    """用户主动停止主会话：stop_hook 仍级联停止（安全语义不变）。"""
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    _running_store(tmp_path, monkeypatch)
    stopped = []
    monkeypatch.setattr(er, "stop", lambda sid: stopped.append(sid) or True)
    EmployeeChatExtension._stop("main")
    assert stopped == ["a-run"]


def test_pending_lookup_failure_does_not_break_turn(tmp_path, monkeypatch):
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    def boom(_scope):
        raise RuntimeError("db locked")
    monkeypatch.setattr(svc, "running_for_origin", boom)
    assert EmployeeChatExtension()._pending_prefix("main") == []


def test_orchestrator_activation_uses_persistent_history():
    assert svc.orchestration_active([], "employee-orchestrator")
    assert svc.orchestration_active([{"content": '<loaded-skill name="employee-orchestrator">x'}])
    assert svc.orchestration_active([{"content": '<slash-skill-hint name="employee-orchestrator">'}])
    assert not svc.orchestration_active([{"content": "普通消息"}], "")


def _turn_ctx(**overrides):
    from doclens.web_v2.turn_extensions import TurnContext
    base = dict(session_id="main", message="m", slash_skill=None, history=[], store=None)
    base.update(overrides)
    return TurnContext(**base)


def test_extension_activates_from_in_process_loaded_skills_without_persisted_context():
    """自主 load_skill 后的下一轮：history / store 都还没有 skill_context（落库在本轮
    回合末），仅凭进程内已加载状态就必须注入编排工具——否则要晚两轮才生效。"""
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    contribution = EmployeeChatExtension().prepare(
        _turn_ctx(loaded_skills=lambda: {"employee-orchestrator", "other"}))
    assert contribution.active is True
    assert {t["name"] for t in contribution.tools} >= {"dispatch_employee", "wait_assignment"}
    # 进程内状态不负责回放技能体——技能体由 run_stream 开头注入
    assert contribution.history_prefix == []


def test_extension_stays_inactive_when_skill_not_loaded():
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    contribution = EmployeeChatExtension().prepare(
        _turn_ctx(history=[{"role": "user", "content": "普通消息"}],
                  loaded_skills=lambda: {"some-other-skill"}))
    assert contribution.active is False
    assert contribution.tools == []


def test_extension_default_loaded_skills_callback_is_safe():
    """未注入回调（旧调用方 / 派活路径）时默认空集，不抛错且不激活。"""
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    contribution = EmployeeChatExtension().prepare(_turn_ctx())
    assert contribution.active is False


def test_bound_tool_returns_json_and_structured_errors(monkeypatch):
    handlers = {}
    employee_tools.bind_handlers(handlers, "main")
    monkeypatch.setattr(svc, "list_employees", lambda: {"employees": [{"name": "研究员"}]})
    result = json.loads(asyncio.run(handlers["list_employees"]()))
    assert result["employees"][0]["name"] == "研究员"

    def missing(assignment_id):
        raise er.DispatchError("不存在", "ASSIGNMENT_NOT_FOUND", 404)
    monkeypatch.setattr(svc, "get_assignment", missing)
    error = json.loads(asyncio.run(handlers["get_assignment"]("missing")))["error"]
    assert error["code"] == "ASSIGNMENT_NOT_FOUND" and error["status"] == 404


def test_main_session_tool_binding_does_not_mutate_shared_handlers(monkeypatch):
    shared = {"read_file": lambda: "ok"}
    private = dict(shared)
    employee_tools.bind_handlers(private, "main")
    assert set(private) - set(shared) == {
        "list_employees", "dispatch_employee", "get_assignment", "wait_assignment", "stop_assignment",
    }
    assert shared == {"read_file": shared["read_file"]}
    names = {t["name"] for t in employee_tools.tool_definitions()}
    assert "dispatch_employee" in names and "stop_assignment" in names


def test_delivery_validation_checks_paths(tmp_path):
    (tmp_path / "ok.md").write_text("ok", encoding="utf-8")
    result = er.validate_delivery_declaration(tmp_path, {
        "summary": "done", "deliverables": [
            {"path": "ok.md", "description": "报告"},
            {"path": "missing.md", "description": "不存在"},
            {"path": "../outside.md", "description": "越界"},
        ], "modified_files": ["ok.md"],
    })
    assert result["verified"] is False
    assert result["deliverables"][0]["exists"] is True
    assert result["deliverables"][1]["exists"] is False
    assert result["deliverables"][2]["error"] == "路径超出知识库工作目录"
    assert result["modified_files"] == [{"path": "ok.md", "exists": True}]


def test_delivery_relative_paths_resolve_against_artifact_dir(tmp_path):
    """相对路径**一律以产物目录为根**（2026-12-11 修订，取代「先试工作目录再试产物目录」）。

    员工的工作边界就是产物目录。先按工作目录试会在根目录存在同名文件时静默指错对象：
    2026-12-11 真机，四次评审字数恒为 4325（根目录的旧竞品分析.md），员工实测 9929/10027。
    现在找不到就报错，不悄悄换地方找。
    """
    art = tmp_path / "员工产物" / "researcher" / "20261205-任务"
    (art / "figures").mkdir(parents=True)
    (art / "tmp").mkdir()
    (art / "调研报告.md").write_text("# r", encoding="utf-8")
    (art / "figures" / "fig1.png").write_bytes(b"PNG")
    (art / "tmp" / "fig1.py").write_text("print(1)", encoding="utf-8")
    # 工作目录下碰巧有同名文件：**产物目录优先**（新口径，本次修订的核心）
    (tmp_path / "README.md").write_text("kb", encoding="utf-8")
    (art / "README.md").write_text("art", encoding="utf-8")
    # 只在工作目录存在、产物目录没有 → 报错，不回退到工作目录
    (tmp_path / "只在根目录.md").write_text("kb only", encoding="utf-8")

    result = er.validate_delivery_declaration(tmp_path, {
        "summary": "done",
        "deliverables": [
            {"path": "调研报告.md", "description": "报告"},
            {"path": "figures/fig1.png", "description": "图 1"},
            {"path": "tmp/fig1.py", "description": "脚本"},
            {"path": "README.md", "description": "同名：产物目录优先"},
            {"path": "nope.md", "description": "不存在"},
            {"path": "只在根目录.md", "description": "根目录有、产物目录没有 → 报错"},
        ],
    }, artifact_dir=art)
    assert result["verified"] is False                        # 有不存在的
    d = {x["path"]: x for x in result["deliverables"]}
    assert d["员工产物/researcher/20261205-任务/调研报告.md"]["exists"] is True
    assert d["员工产物/researcher/20261205-任务/figures/fig1.png"]["exists"] is True
    assert d["员工产物/researcher/20261205-任务/tmp/fig1.py"]["exists"] is True
    assert d["员工产物/researcher/20261205-任务/README.md"]["exists"] is True
    assert "README.md" not in d                               # 不再指向工作目录的同名文件
    assert d["员工产物/researcher/20261205-任务/nope.md"]["exists"] is False
    assert "路径不存在" in d["员工产物/researcher/20261205-任务/nope.md"]["error"]
    assert d["员工产物/researcher/20261205-任务/只在根目录.md"]["exists"] is False
    # 不传 artifact_dir → 相对路径按工作目录（无产物上下文的调用方）
    legacy = er.validate_delivery_declaration(tmp_path, {"summary": "", "deliverables": [{"path": "调研报告.md"}]})
    assert legacy["deliverables"][0]["exists"] is False
    # 产物目录基准也不能越出工作目录
    (tmp_path / "outside").mkdir()
    art2 = tmp_path / "outside"
    r2 = er.validate_delivery_declaration(tmp_path, {"summary": "", "deliverables": [{"path": "../../x.md"}]},
                                          artifact_dir=art2)
    assert r2["deliverables"] == [] or r2["deliverables"][0]["exists"] is False


def test_delivery_bare_filename_never_measures_unrelated_root_file(tmp_path):
    """本次真机场景端到端：根目录同名文件不参与度量。

    产物目录 9932 字、根目录同名文件 4325 字；员工申报裸文件名「竞品分析.md」。
    度量必须读产物目录（9932），并且 files[].path 记录完整相对路径。
    """
    from doclens.web_v2 import employee_requirements as r
    art = tmp_path / "员工产物" / "researcher" / "20261211-task"
    art.mkdir(parents=True)
    (tmp_path / "竞品分析.md").write_text("字" * 4325, encoding="utf-8")   # 根目录的无关旧文件
    (art / "竞品分析.md").write_text("字" * 9932, encoding="utf-8")        # 真正的产物

    res = er.validate_delivery_declaration(tmp_path, {"deliverables": [{"path": "竞品分析.md"}]}, artifact_dir=art)
    declared = [d["path"] for d in res["deliverables"]]
    assert declared == ["员工产物/researcher/20261211-task/竞品分析.md"]

    m = r.measure(art, tmp_path, [r.Requirement("length", "strict", 3000, None, "chars", "不少于 3000 字", "x")],
                  declared=declared, tool_calls=[])
    assert m.length["cjk"] == 9932 and m.unmet == []
    assert m.length["files"][0]["path"] == "员工产物/researcher/20261211-task/竞品分析.md"


def test_employee_tools_are_forbidden_to_employees():
    for tool in employee_tools.tool_definitions():
        assert tool["name"] in er.FORBIDDEN_TOOLS


# ---- ADR-0068：派活归属投影（列表子行 / 详情面包屑）----

def _main(store, sid="main", title="主会话"):
    now = datetime.now(timezone.utc)
    store.create(SessionSummary(id=sid, type=SessionType.CHAT, title=title, preview="",
                                mode=None, created_at=now, updated_at=now))


def test_origin_projection_attaches_children_to_main_session(tmp_path):
    store = SessionsStore(tmp_path / "sessions.db")
    _main(store)
    _assignment(store, "a1", key="research-1")
    _assignment(store, "a2", outcome=None, key="impl-1")
    items = [store.get("main"), store.get("a1"), store.get("a2")]
    extra = svc.enrich_session_list(items, store)
    # 主会话反向投影：两条子行，结局摘要齐全
    children = extra["main"]["assignments"]
    assert [c["id"] for c in children] == ["a1", "a2"]
    assert children[0]["outcome"] == er.OUTCOME_PASSED and children[0]["score"] == 95
    assert children[1]["outcome"] is None  # 进行中
    # 派活会话：归属 + 来源标题（面包屑）
    assert extra["a1"]["origin_session_id"] == "main"
    assert extra["a1"]["origin_request_id"] == "research-1"
    assert extra["a1"]["origin_title"] == "主会话"
    assert extra["a1"]["assignment"]["outcome"] == er.OUTCOME_PASSED


def test_origin_projection_starred_assignment_stays_flat_but_keeps_origin(tmp_path):
    store = SessionsStore(tmp_path / "sessions.db")
    _main(store)
    _assignment(store, "a1")
    store.set_starred("a1", True)  # 加星 = 独立入口，不收进子行
    items = [store.get("main"), store.get("a1")]
    extra = svc.enrich_session_list(items, store)
    assert "assignments" not in extra.get("main", {})
    assert extra["a1"]["origin_session_id"] == "main"  # 归属字段照给


def test_origin_projection_orphan_without_parent_on_page_stays_flat(tmp_path):
    store = SessionsStore(tmp_path / "sessions.db")
    _main(store)
    _assignment(store, "a1")
    items = [store.get("a1")]  # 父会话不在本页（翻页场景）
    extra = svc.enrich_session_list(items, store)
    assert extra["a1"]["origin_session_id"] == "main"
    assert "origin_title" not in extra["a1"]  # 标题由 detail 接口补
    assert all("assignments" not in v for v in extra.values())


def test_origin_projection_non_session_scope_has_no_origin(tmp_path):
    store = SessionsStore(tmp_path / "sessions.db")
    _assignment(store, "a1", scope="http:e1")  # HTTP 直派无来源会话
    _assignment(store, "a2", scope="mcp:client-1")
    items = [store.get("a1"), store.get("a2")]
    extra = svc.enrich_session_list(items, store)
    assert "origin_session_id" not in extra["a1"]
    assert "origin_session_id" not in extra["a2"]
    assert extra["a1"]["assignment"]["outcome"] == er.OUTCOME_PASSED


def test_enrich_marks_orchestration_sessions_for_history_filter(tmp_path, monkeypatch):
    """历史筛选（ADR-0138）：派活 / 自动编排 / 手动编排主会话标 orchestration=true。"""
    from doclens.web_v2 import automation_store as astore

    monkeypatch.setattr(astore, "_db_path", lambda: str(tmp_path / "sessions.db"))
    store = SessionsStore(tmp_path / "sessions.db")
    _main(store)                       # 主会话（有派活子行 → 编排类）
    _main(store, sid="plain", title="普通聊天")
    _assignment(store, "a1", key="research-1")
    # 手动编排主会话：加载过编排技能（skill_context 条目名带 slash: 前缀）
    _main(store, sid="manual", title="手动编排")
    store.append_event("manual", "skill_context", {
        "name": "slash:employee-orchestrator", "content": "hint",
    })
    # 自动编排运行会话：automation_runs.session_id 指向它（运行中还没有 skill_context）
    _main(store, sid="auto", title="自动编排 · 写诗")
    run = astore.create_run(origin="schedule", title="写诗", instruction="写一首诗")
    astore.update_run(run["id"], session_id="auto")

    items = [store.get(x) for x in ("main", "plain", "a1", "manual", "auto")]
    extra = svc.enrich_session_list(items, store)
    assert extra["plain"]["orchestration"] is False
    assert extra["main"]["orchestration"] is True
    assert extra["a1"]["orchestration"] is True
    assert extra["manual"]["orchestration"] is True
    assert extra["auto"]["orchestration"] is True


def test_detail_projection_reports_deleted_origin(tmp_path):
    store = SessionsStore(tmp_path / "sessions.db")
    _main(store)
    _assignment(store, "a1")
    fields = svc.enrich_session_detail(store.get("a1"), store)
    assert fields["origin_title"] == "主会话"
    store.delete("main")  # 删除主会话不级联删派活会话
    fields = svc.enrich_session_detail(store.get("a1"), store)
    assert fields["origin_session_id"] == "main"
    assert fields["origin_title"] is None  # 前端显示「来源已删除」


def test_detail_projection_plain_chat_has_no_fields(tmp_path):
    store = SessionsStore(tmp_path / "sessions.db")
    _main(store)
    assert svc.enrich_session_detail(store.get("main"), store) == {}


# ---------------------------------------------------------------------------
# 未完成工作退出护栏（2026-12-11）：编排者必须等所有派活有结局才能结束
# ---------------------------------------------------------------------------


def test_pending_work_check_reports_running_assignments(tmp_path, monkeypatch):
    """仍有运行中的派活 → 判定返回非空（列出剩什么）。"""
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    _running_store(tmp_path, monkeypatch)
    check = EmployeeChatExtension().pending_work_check(_turn_ctx(session_id="main"))
    hint = check()
    assert "a-run" in hint and "仍在运行" in hint
    assert "a-done" not in hint                    # 已结束的不算


def test_pending_work_check_empty_when_nothing_running(tmp_path, monkeypatch):
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    check = EmployeeChatExtension().pending_work_check(_turn_ctx(session_id="main"))
    assert check() == ""


def test_pending_work_check_only_own_session(tmp_path, monkeypatch):
    """只看本会话发起的派活——别的会话在跑不管。"""
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    _assignment(store, "other-run", outcome=None, scope="session:other")
    check = EmployeeChatExtension().pending_work_check(_turn_ctx(session_id="main"))
    assert check() == ""


def test_pending_work_check_failure_is_fail_open(tmp_path, monkeypatch):
    """查询出错 → 返回空（宁可漏拦，不可把回合钉死）。"""
    from doclens.web_v2 import employee_service as svc
    from doclens.web_v2.employee_chat_extension import EmployeeChatExtension

    def boom(_scope):
        raise RuntimeError("db locked")
    monkeypatch.setattr(svc, "running_for_origin", boom)
    check = EmployeeChatExtension().pending_work_check(_turn_ctx(session_id="main"))
    assert check() == ""


def test_composite_merges_pending_work_checks():
    """CompositeTurnExtension 合并各扩展的判定：首个非空即返回。"""
    from doclens.web_v2.turn_extensions import (
        CompositeTurnExtension, SessionTurnExtension, TurnContext,
    )

    class A(SessionTurnExtension):
        def pending_work_check(self, ctx):
            return lambda: ""

    class B(SessionTurnExtension):
        def pending_work_check(self, ctx):
            return lambda: "仍有派活在跑"

    class C(SessionTurnExtension):          # 没有该能力的扩展被跳过
        pass

    ctx = TurnContext(session_id="s", message="m", slash_skill=None, history=[], store=None)
    merged = CompositeTurnExtension([A(), C(), B()]).pending_work_check(ctx)
    assert merged() == "仍有派活在跑"


# ---------------------------------------------------------------------------
# 通用型员工（ADR-0134）：验收标准入参、免检通过透出
# ---------------------------------------------------------------------------


def test_dispatch_passes_acceptance_criteria_through(tmp_path, monkeypatch):
    """acceptance_criteria 原样透传到 runner.prepare_dispatch；长度有上限。"""
    captured = {}

    def fake_prepare(employee, task, origin_scope, request_id, requirements=None,
                     acceptance_criteria=""):
        # prepare_dispatch 是同步函数（service 在 to_thread 里调它）；替身也必须是同步的
        captured.update(task=task, requirements=requirements, acceptance_criteria=acceptance_criteria)
        raise er.DispatchError("stop here", "STOP", 400)   # 到此为止，不真建派活

    monkeypatch.setattr(er, "prepare_dispatch", fake_prepare)
    monkeypatch.setattr(es, "get_employee", lambda _id: {
        "id": "e1", "name": "g", "enabled": True, "model_missing": False,
        "review_model_missing": False, "skills_missing": [],
    })
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store",
                        lambda: SessionsStore(tmp_path / "sessions.db"))
    with pytest.raises(er.DispatchError) as ei:
        asyncio.run(svc.dispatch_employee(
            "e1", "改 README", request_id="general-1", origin_scope="session:main", requirements=[],
            acceptance_criteria="  1. 三节齐全\n2. 每节一个来源  ",
        ))
    assert ei.value.code == "STOP"
    assert captured["acceptance_criteria"] == "1. 三节齐全\n2. 每节一个来源"   # 去首尾空白，内容原样
    with pytest.raises(er.DispatchError) as ei2:
        asyncio.run(svc.dispatch_employee(
            "e1", "改 README", request_id="general-2", origin_scope="session:main", requirements=[],
            acceptance_criteria="字" * (svc.MAX_ACCEPTANCE_CRITERIA_CHARS + 1),
        ))
    assert ei2.value.code == "ACCEPTANCE_CRITERIA_TOO_LONG"


def test_get_assignment_exposes_unconditional_fields(tmp_path, monkeypatch):
    """免检通过的派活：get_assignment 透出 unconditional 与评审要点，qualified 仍为 True。"""
    store = SessionsStore(tmp_path / "sessions.db")
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    _session(store, "u1")
    store.append_event("u1", er.KIND_START, {
        "employee_id": "e1", "employee_name": "general", "artifact_dir": "员工产物/u1",
        "work_mode": er.MODE_WORK_FIRST, "origin_scope": "session:main", "request_id": "general-1",
        "acceptance_criteria": "三节齐全", "unconditional_pass": True, "workdir_write": True,
    })
    store.append_event("u1", er.KIND_REVIEW, {"iteration": 1, "kind": "review", "phase": "review",
                                              "score": 40, "passed": False, "unconditional": True})
    store.append_event("u1", er.KIND_END, {
        "employee_id": "e1", "outcome": er.OUTCOME_PASSED, "score": 40, "iterations": 1,
        "tokens_spent": 1, "token_budget": 0, "unconditional_pass": True, "unconditional": True,
        "review_issues": ["缺来源"], "review_summary": "结构尚可",
    })
    a = svc.get_assignment("u1")
    assert a["status"] == "completed" and a["qualified"] is True
    assert a["unconditional"] is True and a["unconditional_pass"] is True
    assert a["workdir_write"] is True and a["acceptance_criteria"] == "三节齐全"
    assert a["score"] == 40 and a["review_issues"] == ["缺来源"] and a["review_summary"] == "结构尚可"
    assert a["latest_review"]["unconditional"] is True
    # 对照：普通派活这些字段是默认值
    _assignment(store, "p1")
    p = svc.get_assignment("p1")
    assert p["unconditional"] is False and p["unconditional_pass"] is False
    assert p["workdir_write"] is False and p["acceptance_criteria"] == ""


def test_dispatch_tool_schema_has_acceptance_criteria():
    dispatch = next(t for t in employee_tools.tool_definitions() if t["name"] == "dispatch_employee")
    assert "acceptance_criteria" in dispatch["input_schema"]["properties"]
    assert "acceptance_criteria" not in dispatch["input_schema"]["required"]     # 可选
    get_a = next(t for t in employee_tools.tool_definitions() if t["name"] == "get_assignment")
    assert "unconditional" in get_a["description"]
