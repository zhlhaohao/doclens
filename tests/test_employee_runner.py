"""数字员工：存储层 + 派活纯函数 + 派活循环状态机（ADR-0070/0063/0065）。

三层：
1. employees_store CRUD（临时目录隔离；内部技能缺失派生标记）；
2. employee_runner 纯函数：工具授权、提示词拼装、评审指令 / 返工指令 / 预算预警、
   submit_review 入参解析、load_skill 白名单 handler、写入边界、工具目录；
3. _loop 状态机：FakeSA 区分工作/评审回合（评审回合调 submit_review handler），
   覆盖达标 / 轮数耗尽 / 评审失败（未提交 / 工作回合失败）/ 预算耗尽 / 用户停止
   五种结局与状态留档条目、重启补记中断。
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from doclens.web_v2 import employee_runner as er
from doclens.web_v2 import employee_service as svc
from doclens.web_v2 import employees_store as es
from doclens.web_v2.models.employee import EmployeeCreate, EmployeeUpdate
from doclens.web_v2.sessions_store import SessionsStore, SessionSummary, SessionType


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "get_global_cortex_dir", lambda: Path(tmp_path) / "global")
    er._active.clear()
    yield
    er._active.clear()


def _now():
    return datetime.now(timezone.utc)


def _mk_internal_skills(tmp_path: Path, *names: str) -> None:
    root = tmp_path / "global" / "employee_presets" / "_test" / "skills"
    for n in names:
        d = root / n
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {n}\ndescription: {n} 技能\n---\n\n# {n}\n正文", encoding="utf-8",
        )


def _emp(**over) -> dict:
    base = dict(
        id="e1", name="tom", description="周报撰写员",
        prompt="你是周报撰写员。", tools_allow=[], tools_deny=[], skills_allow=["work-a"],
        review_skill="rev-a", model_preset_id="p-work", review_model_presets=[],
        thinking_depth="auto", artifact_root="周报", template_path=None,
        review_criteria="三节齐全", score_threshold=90, max_iterations=3,
        token_budget=0, max_tool_rounds=0, review_tool_rounds=0, created_at="t", updated_at="t",
    )
    base.update(over)
    return base


def _store(tmp_path: Path) -> SessionsStore:
    return SessionsStore(tmp_path / "sessions.db")


def _skill_names_in(loader) -> list[str]:
    """从 descriptions() 文本里解析技能名（行形如 ``  - name: desc``）。"""
    import re as _re

    return sorted(_re.findall(r"^\s*-\s+([^\s:]+):", loader.descriptions(), flags=_re.M))


def _fake_world(tmp_path: Path, monkeypatch, *, score_plan: list, usage_per_turn: int = 0,
                review_submits: bool = True, session_id: str = "sess-test",
                fallback_review_submits: bool = True):
    """装配 _loop 需要的最小依赖。

    FakeSA：按 user 消息类型区分回合——
    - 首条（<assignment>）与 <rework-order> → 工作回合：追加 assistant 文本
    - <review-order> → 评审回合：调 handlers["submit_review"]（按 score_plan），
      review_submits=False 时模拟「忘了调」只输出文字；<review-submission-required>
      独立交卷消息由 fallback_review_submits 控制是否补交。
    usage_per_turn：每个回合模拟的 token 消耗。
    """
    workdir = tmp_path / "kb"
    workdir.mkdir(parents=True, exist_ok=True)
    store = _store(tmp_path)
    _mk_internal_skills(tmp_path, "work-a", "rev-a")
    loader = er.internal_skill_loader()
    assert loader is not None and set(loader.skills) == {"work-a", "rev-a"}

    runtime = SimpleNamespace(
        tools=[{"name": n} for n in ("read_file", "write_file", "edit_file", "grep", "bash",
                                     "ask_user_question", "task", "load_skill", "mcp__x__y")],
        tool_handlers={
            n: (lambda *a, **k: "ok") for n in
            ("read_file", "write_file", "edit_file", "grep", "bash", "ask_user_question", "task", "mcp__x__y")
        },
        skills=None, logger=None,
        config=SimpleNamespace(planify_context_window=128_000, planify_max_tokens=4000),
    )
    agent = SimpleNamespace(runtime=runtime, workdir=str(workdir))
    monkeypatch.setattr("doclens.web_v2.deps.get_agent", lambda: agent)
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: store)
    monkeypatch.setattr("doclens.web_v2.employee_llm.preset_or_none", lambda pid: {
        "protocol": "openai_compat", "base_url": "https://x", "model_id": f"m-{pid}", "api_key": "k",
        "context_window": 128_000, "vision": False,
    } if pid else None)
    monkeypatch.setattr("doclens.web_v2.employee_llm.make_provider", lambda preset, depth: SimpleNamespace(model=preset["model_id"]))
    seen = {"turns": [], "review_idx": 0}

    class _FakeSA:
        def __init__(self, **kw):
            self.kwargs = kw
            self.round_start_index = 0
            self.last_compaction = None
            self.round_cleared_tool_use_ids = None

        async def run_stream(self, history, message, session_id, images=None):
            ev = self.kwargs["interrupt_event"]
            await asyncio.sleep(0.005)
            if ev.is_set():
                return
            kind = ("review_submit" if message.startswith("<review-submission-required") else
                    "review" if message.startswith(("<review-order", "<pre-review-order")) else
                    "work" if message.startswith(("<assignment", "<rework-order", "<fix-order")) else "other")
            seen["turns"].append({
                "kind": kind, "model": self.kwargs["model"],
                "keep_on_force": self.kwargs["config"].force_answer_keep_tools,
                "force_rounds": self.kwargs["config"].force_answer_rounds,
                "tools": sorted(t["name"] for t in self.kwargs["tools"]),
                "has_submit": "submit_review" in self.kwargs["tool_handlers"],
                "required_tool": self.kwargs["config"].required_terminal_tool,
                "skills": _skill_names_in(self.kwargs["skills_loader"]) if self.kwargs["skills_loader"] else [],
            })
            history.append({"role": "user", "content": message})
            text = f"完成（{kind}）"
            if kind in ("review", "review_submit"):
                h = self.kwargs["tool_handlers"].get("submit_review")
                should_submit = review_submits if kind == "review" else fallback_review_submits
                if h is not None and should_submit:
                    if seen["review_idx"] < len(score_plan):
                        s = score_plan[seen["review_idx"]]
                    else:
                        s = score_plan[-1]
                    seen["review_idx"] += 1
                    if s is None:
                        h(score=0, issues=["评审内部错误"])  # 提交但分数无效 → 不会发生；None 用于「未提交」场景见下
                    else:
                        h(score=s, passed=s >= 90, issues=["补来源"] if s < 90 else [],
                          summary="ok", checks=[{"name": "结构", "value": "齐全", "pass": True}])
                        text = "已提交评审"
                else:
                    text = "我觉得写得不错，大概 85 分吧。"   # 未调用 submit_review
            history.append({"role": "assistant", "content": text})

    class _FakeEmitter:
        def __init__(self, queue=None, context_window=0):
            self.tool_calls = []
            self.usages = ([{"input_tokens": usage_per_turn, "cache_read_input_tokens": 0,
                             "cache_creation_input_tokens": 0, "output_tokens": 0}] if usage_per_turn else [])
            self.error = None

        def get_full_text(self):
            return "完成"

        async def emit(self, event):
            pass

    monkeypatch.setattr("planify.streaming.runner.StreamingAgent", _FakeSA)
    monkeypatch.setattr("doclens.web_v2.conversation_turn.StreamingAgent", _FakeSA)
    monkeypatch.setattr("doclens.web_v2.api._chat_emitter.ChatEventEmitter", _FakeEmitter)
    monkeypatch.setattr("doclens.web_v2.conversation_turn.persist_round", lambda *a, **k: SimpleNamespace(error=None))
    monkeypatch.setattr("planify.core.llm.trace.LLMTracer.create", lambda **k: None)
    monkeypatch.setattr("planify.streaming.waiter.get_global_waiter",
                        lambda: SimpleNamespace(interrupt_session=lambda s: None))
    # 内部 load_skill handler 依赖 access_state；桩掉
    monkeypatch.setattr(er, "_internal_load_skill_handler",
                        lambda loader_, runtime_: (lambda name: f"<skill>{name}</skill>"))

    artifact_dir = workdir / "周报" / "20260101-任务"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    state = er.AssignmentState(
        session_id=session_id, employee_id="e1", employee_name="tom",
        artifact_dir=artifact_dir, started_at="now",
    )
    store.create(SessionSummary(id=session_id, type=SessionType.CHAT, title="t", preview="",
                                mode=er.SESSION_MODE, created_at=_now(), updated_at=_now()))
    return SimpleNamespace(store=store, state=state, artifact_dir=artifact_dir, workdir=workdir, seen=seen)


async def _run_loop(world, cfg, task="写周报", requirements=None, acceptance_criteria=""):
    brief = er.build_brief(task, world.artifact_dir, False, 90, "三节齐全", 3)
    world.store.ensure_message_user(world.state.session_id, brief)
    reqs = er.reqs.validate_requirements(requirements if requirements is not None else [])
    extra = er.build_system_extra("你是周报撰写员。", world.workdir, world.artifact_dir, ["work-a"],
                                  requirements=reqs)
    await er._loop(world.state, cfg, task, brief, extra, requirements=reqs,
                   acceptance_criteria=acceptance_criteria)


def _events(store, sid, kind):
    return [json.loads(i.payload) for i in store.get_events(sid, kind)]


CFG = dict(model_preset_id="p-work", review_model_presets=[], thinking_depth="auto",
           score_threshold=90, max_iterations=3, review_criteria="三节齐全",
           tools_allow=[], tools_deny=[], skills_allow=["work-a"], review_skill="rev-a",
           token_budget=0, max_tool_rounds=0, review_tool_rounds=0)


# ---------------------------------------------------------------------------
# 1. 存储层
# ---------------------------------------------------------------------------


def _create_payload(**over):
    base = dict(name="tom", prompt="你是调研员。", model_preset_id="p1", artifact_root="调研",
                review_criteria="有来源", tools_allow=["read_file"], review_skill="rev-a")
    base.update(over)
    return EmployeeCreate(**base)


def test_store_create_get_list_roundtrip(tmp_path):
    _mk_internal_skills(tmp_path, "rev-a")
    created = es.create_employee(_create_payload())
    assert created["name"] == "tom" and created["id"]
    assert created["review_model_presets"] == [] and created["token_budget"] == 2_000_000
    assert es.get_employee(created["id"])["prompt"] == "你是调研员。"
    assert [e["name"] for e in es.list_employees()] == ["tom"]
    assert es.get_employee_by_name("tom")["id"] == created["id"]
    assert created["skills_missing"] == []


def test_store_name_unique_and_update(tmp_path):
    _mk_internal_skills(tmp_path, "rev-a")
    es.create_employee(_create_payload(name="tom"))
    with pytest.raises(es.EmployeeError) as ei:
        es.create_employee(_create_payload(name="  TOM "))
    assert ei.value.code == "NAME_CONFLICT"
    a = es.create_employee(_create_payload(name="a"))
    upd = es.update_employee(a["id"], EmployeeUpdate(review_model_presets=["p1", "p2"], token_budget=0).model_dump(exclude_unset=True))
    assert upd["review_model_presets"] == ["p1", "p2"] and upd["token_budget"] == 0
    with pytest.raises(es.EmployeeError):
        es.update_employee(a["id"], {"name": "tom"})
    with pytest.raises(es.EmployeeError):
        es.delete_employee("nope")


def test_store_model_and_skill_missing_derived(tmp_path, monkeypatch):
    from doclens.web_v2 import presets_store

    monkeypatch.setattr(presets_store, "list_presets", lambda kind=None: [{"id": "p1", "kind": "llm"}])
    _mk_internal_skills(tmp_path, "rev-a", "work-x")
    e = es.create_employee(_create_payload(model_preset_id="p1", review_model_presets=["p1", "gone"],
                                           skills_allow=["work-x", "ghost"]))
    assert e["model_missing"] is False and e["review_model_missing"] is True
    assert e["skills_missing"] == ["ghost"]
    e2 = es.create_employee(_create_payload(name="x", model_preset_id="nope", review_skill="nope"))
    assert e2["model_missing"] is True and e2["skills_missing"] == ["nope"]


# ---------------------------------------------------------------------------
# 2. 纯函数
# ---------------------------------------------------------------------------


def test_resolve_tools_allow_deny_forbidden():
    tools = [{"name": n} for n in ("read_file", "write_file", "bash", "task", "ask_user_question", "load_skill")]
    # 空白名单 = 全部已注册 − 禁用。inspect_image 已全局注册（2026-12-21），
    # 走常规路径；INJECTED_TOOLS 为空，不再额外放行任何名字。
    assert er.resolve_tools(tools, [], []) == ["read_file", "write_file", "bash", "load_skill"]
    assert er.resolve_tools(tools, ["read_file", "bash", "task"], []) == ["read_file", "bash"]
    assert er.resolve_tools(tools, [], ["bash", "load_skill"]) == ["read_file", "write_file"]
    # 黑名单照常能禁已注册的 inspect_image
    tools_v = tools + [{"name": "inspect_image"}]
    assert er.resolve_tools(tools_v, [], ["inspect_image"]) == ["read_file", "write_file", "bash", "load_skill"]
    assert "load_skill" not in er.FORBIDDEN_TOOLS


def test_assignment_dir_hash_and_collision(tmp_path):
    """目录名 = YYYYMMDD-<sha1 前 6 位>：定长、纯 ASCII、无标点（2026-12-11）。"""
    d1 = er.assignment_dir(tmp_path, "调研", "搜索最新的 agent 技术")
    assert d1.parent == tmp_path / "调研"
    stamp, digest = d1.name.split("-")
    assert stamp.isdigit() and len(stamp) == 8
    assert len(digest) == er.HASH_LEN and all(c in "0123456789abcdef" for c in digest)
    # 稳定：同任务同日期 → 同名；碰撞时追加序号
    d1.mkdir(parents=True)
    assert er.assignment_dir(tmp_path, "调研", "搜索最新的 agent 技术").name == f"{d1.name}-2"
    # 不同任务 → 不同哈希
    assert er.assignment_dir(tmp_path, "调研", "另一个任务").name != d1.name
    # 中文标点不再进目录名
    weird = er.assignment_dir(tmp_path, "调研", "任务：写「竞品分析」（含：标点，与。句号）")
    assert all(c in "0123456789abcdef" for c in weird.name.split("-")[1])
    assert er.slugify("a/b:c*?") == "a-b-c"          # 仍可用于人读短名


def test_assignment_dir_pipeline_layout_by_session(tmp_path):
    """主会话来源 → 员工产物/<会话id后6位>/<员工名>/<request_id>/（ADR-0140，2026-12-28）。

    同一主会话里各员工产物并列在会话目录下，下游只需「会话 id + 员工名 + request_id」定位。
    """
    scope = "session:01MAVT5Y2DG89XTCN5FW74N3G4"
    d = er.assignment_dir(tmp_path, "员工产物/market-analyst", "task", now=datetime(2026, 12, 28),
                          employee_name="竞品分析师", request_id="mvp-n1-market", origin_scope=scope)
    # 根固定为 workdir/员工产物，与员工的 artifact_root 无关
    # 会话目录 = ULID **后** 6 位（随机段），不是前 6 位（时间戳段，同 4.4 分钟内全同）
    assert d == tmp_path / "员工产物" / "74N3G4" / "竞品分析师" / "mvp-n1-market"
    assert len(d.parents[1].name) == er.PIPELINE_SESSION_DIR_LEN
    assert d.parents[1].name == scope.split(":")[1][-6:]
    d_other_root = er.assignment_dir(tmp_path, "完全不同的根", "task", now=datetime(2026, 12, 28),
                                     employee_name="竞品分析师", request_id="mvp-n1-market", origin_scope=scope)
    assert d_other_root == d
    # 同会话不同员工 → 同一会话目录下不同员工段（员工名段相同，request_id 区分）
    d2 = er.assignment_dir(tmp_path, "员工产物/market-analyst", "task", now=datetime(2026, 12, 28),
                           employee_name="竞品分析师", request_id="mvp-n1-market-2", origin_scope=scope)
    assert d2.parent == d.parent and d2.name == "mvp-n1-market-2"
    # 碰撞（同 request_id 重派同员工）→ 追加序号
    d.mkdir(parents=True)
    d3 = er.assignment_dir(tmp_path, "员工产物/market-analyst", "task", now=datetime(2026, 12, 28),
                           employee_name="竞品分析师", request_id="mvp-n1-market", origin_scope=scope)
    assert d3.name == "mvp-n1-market-2"


def test_assignment_dir_pipeline_fallbacks(tmp_path):
    """流水线形态的两个回落：无 request_id → 日期哈希；非 session 来源 → 旧形态。"""
    now = datetime(2026, 12, 28)
    # 有会话无 request_id → request_id 段回落日期哈希
    d = er.assignment_dir(tmp_path, "产物", "任务", now=now, employee_name="工蜂-1",
                          request_id="", origin_scope="session:ABC")
    assert d.parent == tmp_path / "员工产物/ABC/工蜂-1"     # 短于 6 位的 id 整体取用
    assert d.name == f"20261228-{er._task_hash('任务')}"
    # request_id 清洗后为空（全非法字符）→ 同样回落
    d2 = er.assignment_dir(tmp_path, "产物", "任务", now=now, employee_name="工蜂-1",
                           request_id="///", origin_scope="session:ABC")
    assert d2.parent == d.parent and d2.name.startswith("20261228-")
    # http / mcp / 空来源 → 旧形态（不进 _pipelines）
    for scope in ("http:emp1", "mcp:client", "", "session:"):
        d3 = er.assignment_dir(tmp_path, "产物", "任务", now=now, employee_name="x",
                               request_id="r1", origin_scope=scope)
        assert d3.parent == tmp_path / "产物" and d3.name.startswith("20261228-"), scope


def test_assignment_dir_sanitizes_segments(tmp_path):
    """员工名 / request_id / 会话 id 都做目录安全清洗，防路径穿越。"""
    now = datetime(2026, 12, 28)
    # 员工名含路径分隔符与 ..
    d = er.assignment_dir(tmp_path, "产物", "t", now=now, employee_name="../etc/passwd",
                          request_id="r", origin_scope="session:S")
    assert ".." not in d.parts and d.parent.name == "etc-passwd"
    # request_id 含 .. 与分隔符
    d2 = er.assignment_dir(tmp_path, "产物", "t", now=now, employee_name="e",
                           request_id="../../x", origin_scope="session:S")
    assert ".." not in d2.parts and d2.name == "x"
    # request_id 是纯 .. → 回落日期哈希
    d3 = er.assignment_dir(tmp_path, "产物", "t", now=now, employee_name="e",
                           request_id="..", origin_scope="session:S")
    assert d3.name.startswith("20261228-")
    # 会话 id 含非法字符 → 当作无会话，走旧形态
    d4 = er.assignment_dir(tmp_path, "产物", "t", now=now, employee_name="e",
                           request_id="r", origin_scope="session:../evil")
    assert "员工产物" not in d4.parts or d4.parent == tmp_path / "产物"
    # 员工名清洗后为空 → employee
    d5 = er.assignment_dir(tmp_path, "产物", "t", now=now, employee_name="///",
                           request_id="r", origin_scope="session:S")
    assert d5.parent.name == "employee"


def test_origin_session_id():
    assert er.origin_session_id("session:01ABC") == "01ABC"
    assert er.origin_session_id("session:") == ""
    assert er.origin_session_id("http:x") == ""
    assert er.origin_session_id("") == ""
    assert er.origin_session_id("session:../x") == ""     # 非法字符不认


def test_write_task_note_records_original_task(tmp_path):
    """目录名是哈希 → 任务原文落 _task.md（人打开目录能看出这次要做什么）。"""
    d = er.assignment_dir(tmp_path, "员工产物/x", "写一份竞品分析：三家对比")
    d.mkdir(parents=True)
    er.write_task_note(d, task="写一份竞品分析：三家对比",
                       employee={"name": "研究员", "id": "e1"},
                       request_id="competitive-1", origin_scope="session:s1")
    note = (d / er.TASK_NOTE).read_text(encoding="utf-8")
    assert "写一份竞品分析：三家对比" in note
    assert "研究员" in note and "competitive-1" in note and "session:s1" in note
    # 写失败不抛（目录只读等）——不得阻断派活
    er.write_task_note(tmp_path / "nope", task="t", employee={}, request_id="r",
                       origin_scope="s")


def test_build_brief_rework_review_order():
    brief = er.build_brief("写周报", Path("/k/a"), True, 90, "三节齐全", 5)
    assert brief.startswith("<assignment>") and brief.rstrip().endswith("写周报") and "模板拷贝" in brief
    ro = er.build_rework_order(er.ReviewResult(75, False, issues=["缺来源"], suggestions=["补案例"]), 90, Path("/k/a"))
    assert ro.startswith('<rework-order score="75" threshold="90">') and "1. 缺来源" in ro
    vo = er.build_review_order("rev-a", Path("/k/a"), "写周报", "三节齐全", 90)
    assert vo.startswith('<review-order skill="rev-a" threshold="90">')
    assert "load_skill" in vo and "submit_review" in vo and "三节齐全" in vo and "/k/a" in vo
    assert "工具调用上限" not in vo                       # 0 = 不明示
    vo2 = er.build_review_order("rev-a", Path("/k/a"), "写周报", "三节齐全", 90, tool_rounds=15)
    assert "最多 15 次工具调用" in vo2 and "抽查不是审计" in vo2
    # review_scope 对所有员工都存在，不得据此把普通产物评审写成 review_first。
    wf = er.build_review_order(
        "rev-a", Path("/k/a"), "写报告", "来源齐全", 90,
        review_scope="/k", work_mode=er.MODE_WORK_FIRST,
    )
    assert "评审本次产物" in wf and "产物目录：/k/a" in wf
    assert "复审修复后的既有对象" not in wf and "核实改动面" not in wf
    rf = er.build_review_order(
        "rev-a", Path("/k/wb"), "修代码", "无缺陷", 90,
        review_scope="/k", work_mode=er.MODE_REVIEW_FIRST,
    )
    assert "复审修复后的既有对象" in rf and "核实改动面" in rf
    assert er.build_budget_warning(850_000, 1_000_000).startswith("⚠️ 预算已用 85%")


def test_build_system_extra_names_work_skills():
    s = er.build_system_extra("你是周报撰写员。", Path("/k"), Path("/k/out/x"), ["work-a", "work-b"])
    assert "# Your role" in s and "`work-a`" in s and "`work-b`" in s and "只能写入产物目录" in s
    # ADR-0072：先做后评告知「首轮写够」；先评后做不做明示要求，不提
    assert "首轮就按要求数量写够" in s
    rf = er.build_system_extra("x", Path("/k"), Path("/k/wb"), [], mode=er.MODE_REVIEW_FIRST, review_scope="/k")
    assert "首轮就按要求数量写够" not in rf


def test_sum_usage_counts_only_new_input_output():
    """只算 input + output；缓存读取/写入不计入消耗。

    2026-12-07 真机：PaperBanana 派活实际新消耗 100 万 token，四字段全算报
    1620 万（cache_read 1520 万被全额计入），会把预算与结局卡数字虚假撑爆。
    """
    assert er.sum_usage([{"input_tokens": 10, "cache_read_input_tokens": 5,
                          "cache_creation_input_tokens": 2, "output_tokens": 3}]) == 13
    # 纯缓存读取不产生消耗
    assert er.sum_usage([{"cache_read_input_tokens": 1_500_000}]) == 0
    assert er.sum_usage([]) == 0 and er.sum_usage([{"junk": 1}, "x"]) == 0


def test_inspect_image_employee_handler_override():
    """inspect_image 全局注册后（2026-12-21，ADR-0073 二次修订），员工侧只覆盖 handler。

    schema 走 ``runtime.tools`` 常规白名单路径；``build_vision_injection`` 只在
    ``allowed`` 含它时返回带 artifact_dir 回退的 handler，不再返回 schema。
    黑名单仍能禁掉。
    """
    runtime_tools = [{"name": n} for n in (
        "read_file", "grep", "glob", "write_file", "bash", "load_skill",
        "search_kb", "read_document", "file_info", "kb_grep", "inspect_image",
    )]
    wd = Path("/k")
    art = Path("/k/wb")

    # 白名单含它 → 覆盖 handler（schema 已在 runtime.tools 里）
    allow = set(er.resolve_tools(runtime_tools, ["read_file", "inspect_image"], []))
    assert "inspect_image" in allow
    tools, handlers = er.build_vision_injection(allow, wd, art)
    assert tools == [] and list(handlers) == ["inspect_image"]

    # 白名单不含 → 拿不到
    other = set(er.resolve_tools(runtime_tools, ["read_file", "write_file"], []))
    assert "inspect_image" not in other
    assert er.build_vision_injection(other, wd, art) == ([], {})

    # 白名单为空（= 全部授权，ADR-0134）→ 已注册工具全在，含 inspect_image
    empty = set(er.resolve_tools(runtime_tools, [], []))
    assert "inspect_image" in empty, "空白名单 = 能给的都给"
    tools, handlers = er.build_vision_injection(empty, wd, art)
    assert list(handlers) == ["inspect_image"]

    # 黑名单能禁掉（白名单非空 / 为空两条路径都要禁得住）
    denied = set(er.resolve_tools(runtime_tools, ["inspect_image"], ["inspect_image"]))
    assert "inspect_image" not in denied
    assert er.build_vision_injection(denied, wd, art) == ([], {})
    denied_empty = set(er.resolve_tools(runtime_tools, [], ["inspect_image"]))
    assert "inspect_image" not in denied_empty
    assert er.build_vision_injection(denied_empty, wd, art) == ([], {})


def test_injected_tools_empty_after_global_registration():
    """INJECTED_TOOLS 已清空：inspect_image 全局注册后不再需要注入放行分支。

    回归守卫：若有人往 INJECTED_TOOLS 回填 inspect_image，员工空白名单会在
    runtime.tools 之外多出一个名字，``base_tools`` 过滤后 schema 与 handler 错位。
    """
    assert "inspect_image" not in er.INJECTED_TOOLS


def test_review_result_from_input():
    r = er._review_result_from_input({"score": 93.4, "issues": ["a", " "], "suggestions": ["s"],
                                      "checks": [{"name": "结构", "value": "齐全", "pass": True}, "bad"]}, 90)
    assert r.score == 93 and r.passed and r.issues == ["a"] and len(r.checks) == 1
    r2 = er._review_result_from_input({"score": 50, "issues": []}, 90)
    assert r2.passed is False
    with pytest.raises(ValueError):
        er._review_result_from_input({"score": "x", "issues": []}, 90)
    with pytest.raises(ValueError):
        er._review_result_from_input({"issues": []}, 90)


def test_skill_allowlist_handler():
    calls = []

    def orig(name):
        calls.append(name)
        return f"<skill>{name}</skill>"

    h = er.build_skill_allowlist_handler(orig, {"work-a", "rev-a"})
    assert h(name="work-a") == "<skill>work-a</skill>"
    out = h(name="evil")
    assert out.startswith("Error:") and "白名单" in out and "work-a" in out
    assert calls == ["work-a"]


def test_bind_write_boundary_file_and_shell(tmp_path):
    root = tmp_path / "kb" / "out" / "a"
    wd = tmp_path / "kb"
    root.mkdir(parents=True)
    calls = []

    def write_file(path, content):
        calls.append(path)
        return "written"

    h = er.bind_write_boundary({"write_file": write_file, "bash": lambda command: f"ran:{command}"}, root, wd)
    assert h["write_file"](path="out/a/x.md", content="x") == "written"
    assert "拒绝" in h["write_file"](path="out/x.md", content="x")
    assert "拒绝" in h["write_file"](path=str(wd / "z.md"), content="x")
    assert h["write_file"](str(root / "y.md"), "x") == "written"   # positional 首位是路径
    assert "拒绝" in h["bash"]("echo hi > 调研/x.md")
    assert h["bash"]("echo hi > out/a/ok.md").startswith("ran:")
    assert h["bash"]("python script.py").startswith("ran:")
    assert calls == ["out/a/x.md", str(root / "y.md")]


def test_bind_write_boundary_arxiv_output_dir(tmp_path):
    """arXiv 下载类 MCP：output_dir 缺省/越界 → 强制产物目录下 论文/；在产物目录内则原样放行。"""
    root = tmp_path / "kb" / "out" / "a"
    wd = tmp_path / "kb"
    root.mkdir(parents=True)
    seen = []

    def download(arxiv_id, output_dir=None):
        seen.append(output_dir)
        return "ok"

    h = er.bind_write_boundary({"mcp__arxiv__download": download}, root, wd)
    h["mcp__arxiv__download"]("2601.00001")                                  # 缺省
    h["mcp__arxiv__download"]("2601.00001", output_dir="论文/arXiv")          # 落知识库 → 越界
    h["mcp__arxiv__download"]("2601.00001", output_dir=str(wd / "论文"))     # 绝对但越界
    h["mcp__arxiv__download"]("2601.00001", output_dir="out/a/论文")         # 产物目录内：放行
    h["mcp__arxiv__download"]("2601.00001", output_dir=str(root / "论文"))   # 绝对且在内：放行
    forced = str(root.resolve() / er.ARXIV_PAPERS_SUBDIR)
    assert seen == [forced, forced, forced, "out/a/论文", str(root / "论文")]


def test_bind_write_boundary_arxiv_needs_explicit_allow(tmp_path):
    """不在 handlers 里的 arXiv 工具不被凭空注入（白名单仍由 tools_allow 决定）。"""
    h = er.bind_write_boundary({"write_file": lambda **kw: "x"}, tmp_path / "o", tmp_path)
    assert "mcp__arxiv__download" not in h


def test_tool_catalog_groups():
    cat = er.tool_catalog([{"name": "bash"}, {"name": "search_kb"}, {"name": "mcp__wordcraft__execute"},
                           {"name": "task"}, {"name": "read_file"}, {"name": "load_skill"}])
    by = {c["name"]: c for c in cat}
    assert by["bash"]["group"] == "builtin" and by["bash"]["writable"]
    assert by["search_kb"]["group"] == "kb"
    assert by["mcp__wordcraft__execute"]["server"] == "wordcraft"
    assert by["task"]["forbidden"] and not by["load_skill"]["forbidden"]


# ---------------------------------------------------------------------------
# 3. 循环状态机
# ---------------------------------------------------------------------------


def test_loop_passes_on_second_iteration(tmp_path, monkeypatch):
    w = _fake_world(tmp_path, monkeypatch, score_plan=[70, 95])
    asyncio.run(_run_loop(w, CFG))
    revs = _events(w.store, "sess-test", er.KIND_REVIEW)
    assert [r["score"] for r in revs] == [70, 95] and revs[1]["passed"] is True
    assert revs[0]["checks"] == [{"name": "结构", "value": "齐全", "pass": True}]
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_PASSED and end["score"] == 95 and end["iterations"] == 2
    # 回合序列：工作、评审、工作（返工）、评审
    assert [t["kind"] for t in w.seen["turns"]] == ["work", "review", "work", "review"]
    # 评审回合才有 submit_review；两类回合都有 load_skill；技能清单只列白名单
    for t in w.seen["turns"]:
        assert "load_skill" in t["tools"] and t["skills"] == ["rev-a", "work-a"]
        assert t["has_submit"] == (t["kind"] == "review")
    # 评审回合用独立上限，且强制终答时保留 submit_review（否则模型到上限无法交卷）
    w2 = _fake_world(tmp_path / "second", monkeypatch, score_plan=[95], usage_per_turn=0, session_id="sess-2")
    asyncio.run(_run_loop(w2, {**CFG, "max_tool_rounds": 40, "review_tool_rounds": 15}))
    rt = [t for t in w2.seen["turns"] if t["kind"] == "review"][0]
    wt = [t for t in w2.seen["turns"] if t["kind"] == "work"][0]
    assert rt["force_rounds"] == 15 and rt["keep_on_force"] == ("submit_review",)
    assert wt["force_rounds"] == 40 and wt["keep_on_force"] == ("submit_deliverables",)
    # 消息流：brief、评审指令、返工指令（评审指令以 user 消息落库）
    users = [json.loads(i.payload)["content"] for i in w.store.get_detail("sess-test") if i.kind == "message_user"]
    assert users[0].startswith("<assignment>") and users[1].startswith("<review-order") and users[2].startswith("<rework-order")
    # work_first 即使固定携带 workdir 作为 review_scope，也只能评审本次产物。
    assert "评审本次产物" in users[1] and f"产物目录：{w.artifact_dir.as_posix()}" in users[1]
    assert "复审修复后的既有对象" not in users[1] and "核实改动面" not in users[1]
    assert er.is_assignment("sess-test") is False


def test_loop_exhausted(tmp_path, monkeypatch):
    w = _fake_world(tmp_path, monkeypatch, score_plan=[70, 80])
    asyncio.run(_run_loop(w, CFG))
    assert [r["score"] for r in _events(w.store, "sess-test", er.KIND_REVIEW)] == [70, 80, 80]
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_EXHAUSTED and end["score"] == 80 and end["iterations"] == 3


def test_loop_review_recovers_via_submit_only_turn(tmp_path, monkeypatch):
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95], review_submits=False)
    asyncio.run(_run_loop(w, CFG))
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_PASSED and end["score"] == 95
    submit = [t for t in w.seen["turns"] if t["kind"] == "review_submit"]
    assert len(submit) == 1 and submit[0]["tools"] == ["submit_review"]
    assert submit[0]["required_tool"] == "submit_review" and submit[0]["skills"] == []
    assert _events(w.store, "sess-test", er.KIND_REVIEW)[-1]["recovered_by_submission"] is True


def test_submit_review_rejects_invalid_payload():
    catcher = er._SubmitReviewCatcher()
    with pytest.raises(ValueError, match="score"):
        catcher(score="90", issues=[])
    with pytest.raises(ValueError, match="issues"):
        catcher(score=90, issues="无")
    assert catcher.result is None
    assert catcher(score=90, issues=[]) == "评审结果已提交。评审结束。"
    assert catcher.result == {"score": 90, "issues": []}


def test_loop_review_failed_when_submit_only_turn_also_refuses(tmp_path, monkeypatch):
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95], review_submits=False,
                    fallback_review_submits=False)
    asyncio.run(_run_loop(w, CFG))
    revs = _events(w.store, "sess-test", er.KIND_REVIEW)
    assert revs[-1]["kind"] == "failed" and "未调用 submit_review" in revs[-1]["error"]
    assert _events(w.store, "sess-test", er.KIND_END)[0]["outcome"] == er.OUTCOME_REVIEW_FAILED
    assert len(w.seen["turns"]) == 3   # 工作、调查评审、独立交卷；不无限重试


def test_loop_budget_exhausted(tmp_path, monkeypatch):
    # 每回合 1000 token，预算 1500 → 工作(1000) + 评审(2000) ≥ 1500 → 评审后预算耗尽
    w = _fake_world(tmp_path, monkeypatch, score_plan=[70], usage_per_turn=1000)
    asyncio.run(_run_loop(w, {**CFG, "token_budget": 1500}))
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_BUDGET and end["tokens_spent"] == 2000 and end["token_budget"] == 1500
    assert len(w.seen["turns"]) == 2


def test_loop_budget_warning_prefix_on_rework(tmp_path, monkeypatch):
    # 每回合 300，预算 1000：工作(300)+评审(600) 后 60%<80% → 返工无预警；第二轮后 1200 ≥ 1000 终止。
    # 改为预算 2000：第一轮后 600/2000=30%；第二轮后 1200/2000=60%… 需第三轮 1800/2000=90% 才预警——
    # 用 max_iterations=4 让第四轮工作前触发预警（此时 spent=2400 ≥ 80%*2000=1600）。
    w = _fake_world(tmp_path, monkeypatch, score_plan=[70], usage_per_turn=300)
    asyncio.run(_run_loop(w, {**CFG, "token_budget": 2000, "max_iterations": 4}))
    # 2000 预算在第三轮评审后（1800）未超、第四轮工作后（2100）超 → 第四轮工作消息应带预警
    users = [json.loads(i.payload)["content"] for i in w.store.get_detail("sess-test") if i.kind == "message_user"]
    reworks = [u for u in users if u.startswith("<rework-order") or u.startswith("⚠️")]
    assert any(u.startswith("⚠️ 预算已用") for u in reworks), reworks
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_BUDGET


def test_loop_stopped_by_user(tmp_path, monkeypatch):
    w = _fake_world(tmp_path, monkeypatch, score_plan=[70])

    async def _go():
        brief = er.build_brief("写周报", w.artifact_dir, False, 90, "三节齐全", 3)
        w.store.ensure_message_user(w.state.session_id, brief)
        extra = er.build_system_extra("x", w.workdir, w.artifact_dir, [])
        task = asyncio.create_task(er._loop(w.state, CFG, "写周报", brief, extra))
        await asyncio.sleep(0.002)
        w.state.interrupt.set()
        w.state.stop_requested = True
        await task

    asyncio.run(_go())
    assert _events(w.store, "sess-test", er.KIND_END)[0]["outcome"] == er.OUTCOME_STOPPED


def test_loop_review_preset_list_used_in_review_turn(tmp_path, monkeypatch):
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    asyncio.run(_run_loop(w, {**CFG, "review_model_presets": ["p-review"]}))
    kinds = {t["kind"]: t["model"] for t in w.seen["turns"]}
    assert kinds["work"] == "m-p-work" and kinds["review"] == "m-p-review"


def test_mark_interrupted_on_startup(tmp_path, monkeypatch):
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    _now_ = _now()
    w.store.create(SessionSummary(id="sess-other", type=SessionType.CHAT, title="t", preview="",
                                  mode=er.SESSION_MODE, created_at=_now_, updated_at=_now_))
    w.store.append_event("sess-test", er.KIND_START, {"employee_id": "e1", "employee_name": "tom"})
    w.store.append_event("sess-other", er.KIND_START, {"employee_id": "e2"})
    w.store.append_event("sess-other", er.KIND_END, {"outcome": "passed"})
    assert er.mark_interrupted_on_startup() == 1
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_INTERRUPTED and end["employee_id"] == "e1"
    assert er.mark_interrupted_on_startup() == 0


def test_dispatch_rejects_missing_internal_skill(tmp_path, monkeypatch):
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    with pytest.raises(er.DispatchError) as ei:
        er.dispatch(_emp(skills_allow=["work-a", "ghost"]), "写周报", requirements=[])
    assert ei.value.code == "SKILL_MISSING" and "ghost" in str(ei.value)
    with pytest.raises(er.DispatchError):
        er.dispatch(_emp(review_skill=""), "写周报", requirements=[])


def test_dispatch_requires_confirmed_requirements(tmp_path, monkeypatch):
    """ADR-0133：requirements 必填——缺失 / 结构不合法一律拒绝，且不留副作用。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    root = w.workdir / "周报"
    before_dirs = sorted(p.name for p in root.iterdir()) if root.exists() else []
    before_sessions = {s.id for s in w.store.list(SessionType.CHAT)}

    # 1) 缺失（None）→ REQUIREMENTS_INVALID，不建目录、不建会话、不占员工
    with pytest.raises(er.DispatchError) as ei:
        er.dispatch(_emp(), "写周报")
    assert ei.value.code == "REQUIREMENTS_INVALID" and "requirements" in str(ei.value)
    # 不建产物子目录（fake world 预建了 artifact_root）、不占员工、不建新会话
    assert sorted(p.name for p in root.iterdir()) == before_dirs and er.running_for("e1") is None
    assert {s.id for s in w.store.list(SessionType.CHAT)} == before_sessions

    # 2) 结构不合法 → 整单拒绝
    for bad in ({}, "x", [{"kind": "length", "tier": "strict", "quote": "无边界"}],
                [{"kind": "length", "tier": "strict", "min": 3000}],          # 无 quote
                [{"kind": "words", "tier": "strict", "min": 3, "quote": "x"}]):
        with pytest.raises(er.DispatchError) as ei2:
            er.dispatch(_emp(), "写周报", requirements=bad)
        assert ei2.value.code == "REQUIREMENTS_INVALID", bad
    assert sorted(p.name for p in root.iterdir()) == before_dirs and er.running_for("e1") is None
    assert {s.id for s in w.store.list(SessionType.CHAT)} == before_sessions


def test_dispatch_passes_requirements_to_loop_and_records_them(tmp_path, monkeypatch):
    """已确认的要求随派活落档（assignment_start），并成为度量与出图规则的同一来源。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    reqs_in = [
        {"kind": "length", "tier": "strict", "min": 3000, "quote": "不少于 3000 字"},
        {"kind": "figures", "tier": "strict", "min": 2, "quote": "至少 2 张图"},
    ]
    captured = {}
    real_loop = er._loop

    async def fake_loop(state, cfg, task, first_message, system_extra, pre_review_message="",
                        requirements=None, acceptance_criteria=""):
        captured["requirements"] = requirements
        captured["acceptance_criteria"] = acceptance_criteria
        captured["system_extra"] = system_extra
        store = w.store
        store.append_event(state.session_id, er.KIND_END, {"outcome": er.OUTCOME_STOPPED, "score": None,
                                                           "iterations": 0, "employee_id": state.employee_id,
                                                           "tokens_spent": 0, "token_budget": 0})
        er._active.pop(state.session_id, None)

    monkeypatch.setattr(er, "_loop", fake_loop)

    async def _go():
        out = er.dispatch(_emp(), "写周报", requirements=reqs_in)
        sid = out["session_id"]
        t = er.get_task(sid)
        if t is not None:
            await t
        starts = _events(w.store, sid, er.KIND_START)
        recorded = starts[0]["requirements"]
        assert [(r["kind"], r["min"], r["quote"]) for r in recorded] == [
            ("length", 3000, "不少于 3000 字"), ("figures", 2, "至少 2 张图")]

    asyncio.run(_go())
    assert real_loop is not None
    assert [(r.kind, r.min) for r in captured["requirements"]] == [("length", 3000), ("figures", 2)]
    # 出图规则与度量同源：requirements 里有 figures → 系统提示词注入出图规则
    assert "出图规则" in captured["system_extra"] and "至少 2 张图" in captured["system_extra"]


def test_service_dispatch_rejects_missing_requirements(tmp_path, monkeypatch):
    """服务层同样必填：None → REQUIREMENTS_INVALID，且不触碰员工校验与幂等查找。"""
    from doclens.web_v2 import employee_service as svc
    called = {"find": 0}
    monkeypatch.setattr(svc, "find_assignment", lambda *a, **k: called.__setitem__("find", called["find"] + 1))
    with pytest.raises(er.DispatchError) as ei:
        asyncio.run(svc.dispatch_employee("e1", "task", request_id="r-1", origin_scope="session:s"))
    assert ei.value.code == "REQUIREMENTS_INVALID" and called["find"] == 0


# ---------------------------------------------------------------------------
# 兜底模型（ADR-0061）：员工侧此前完全没接，额度耗尽直接 review_failed
# ---------------------------------------------------------------------------


PRESET_GLM = {"id": "glm", "kind": "llm", "name": "GLM-5.3", "model_id": "glm-5.3-flash",
              "base_url": "https://open.bigmodel.cn/api/anthropic", "protocol": "anthropic",
              "api_key": "k-glm"}
PRESET_DS = {"id": "ds", "kind": "llm", "name": "DeepSeek-Flash", "model_id": "deepseek-flash",
             "base_url": "https://api.deepseek.com/anthropic", "protocol": "anthropic",
             "api_key": "k-ds"}


def test_employee_fallback_disabled_without_order(monkeypatch):
    """兜底清单为空 = 功能未启用 → 不构造解析器，行为与改造前一致。"""
    from doclens.web_v2 import presets_store
    monkeypatch.setattr(presets_store, "get_fallback_order", lambda: [])
    resolver, label = er._employee_fallback(PRESET_GLM, "low")
    assert resolver is None and label == ""


def test_employee_fallback_built_from_employee_preset(monkeypatch):
    """启用后：current 取员工自己的预设（不是主会话的激活预设），带可见名。"""
    from doclens.web_v2 import presets_store
    monkeypatch.setattr(presets_store, "get_fallback_order", lambda: ["ds"])
    monkeypatch.setattr(presets_store, "get_preset_raw",
                        lambda pid: {"ds": PRESET_DS}.get(pid))
    resolver, label = er._employee_fallback(PRESET_GLM, "low")
    assert resolver is not None and resolver.enabled
    assert resolver.current_model_id == "glm-5.3-flash"
    assert resolver.current_base_url == PRESET_GLM["base_url"]
    assert label == "GLM-5.3 · glm-5.3-flash"


def test_employee_fallback_switches_on_quota(monkeypatch):
    """额度耗尽 → 解析器给出另一个预设的 provider（真机：GLM 5h 上限用完）。"""
    from doclens.web_v2 import presets_store
    monkeypatch.setattr(presets_store, "get_fallback_order", lambda: ["ds"])
    monkeypatch.setattr(presets_store, "get_preset_raw",
                        lambda pid: {"ds": PRESET_DS}.get(pid))
    monkeypatch.setattr(
        "doclens.web_v2.fallback_resolver.fetch_quota",
        lambda base, key: (_ for _ in ()).throw(RuntimeError("no quota api")),
    )

    async def go():
        resolver, _ = er._employee_fallback(PRESET_GLM, "low")
        cand = await resolver.resolve(current_model_id="glm-5.3-flash", tried=[], reason="quota")
        return resolver, cand

    resolver, cand = asyncio.run(go())
    assert cand is not None and cand.model_id == "deepseek-flash"
    assert resolver.chosen_preset == PRESET_DS
    assert resolver.chosen_provider is not None


def test_absorb_fallback_updates_next_turn_model(tmp_path, monkeypatch):
    """切换后下回合用新预设/新 provider——否则每回合都从耗尽模型重撞一次。"""
    runner = er._TurnRunner(
        None, "s", runtime=None, workdir=Path("/k"), provider="old", model="glm-5.3-flash",
        tools=[], handlers={}, skills_loader=None, system_extra="", interrupt=None, tracer=None,
        max_rounds=0, review_rounds=0, review_provider="rold", review_model="glm-5.3-flash",
        review_skill="", task="t", criteria="", threshold=90, artifact_dir=Path("/k/a"),
        work_preset=PRESET_GLM, review_preset=PRESET_GLM,
    )
    fake = SimpleNamespace(chosen_preset=PRESET_DS, chosen_provider="new", chosen_label="x")
    runner._absorb_fallback(fake, work=True)
    assert runner.provider == "new" and runner.model == "deepseek-flash"
    assert runner.work_preset is PRESET_DS
    assert runner.review_provider == "rold"          # 评审侧不受影响

    runner._absorb_fallback(fake, work=False)
    assert runner.review_provider == "new" and runner.review_model == "deepseek-flash"
    assert runner.review_preset is PRESET_DS

    # 没发生切换（chosen_preset 为 None）→ 不动
    runner._absorb_fallback(SimpleNamespace(chosen_preset=None), work=True)
    assert runner.model == "deepseek-flash"


def test_pick_review_provider_returns_preset(monkeypatch):
    monkeypatch.setattr("doclens.web_v2.employee_llm.preset_or_none", lambda pid: {"ds": PRESET_DS}.get(pid))
    monkeypatch.setattr("doclens.web_v2.employee_llm.make_provider", lambda p, d: f"provider:{p['model_id']}")
    prov, model, preset = er._pick_review_provider({"review_model_presets": ["ds"]}, "low",
                                                   "wprov", "wmodel", PRESET_GLM)
    assert prov == "provider:deepseek-flash" and model == "deepseek-flash" and preset is PRESET_DS
    # 空清单 = 用工作模型（预设也回落到工作预设）
    prov2, model2, preset2 = er._pick_review_provider({}, "low", "wprov", "wmodel", PRESET_GLM)
    assert (prov2, model2, preset2) == ("wprov", "wmodel", PRESET_GLM)


# ---------------------------------------------------------------------------
# 4. 先评后做（ADR-0071）
# ---------------------------------------------------------------------------


def test_build_brief_review_first():
    b = er.build_brief("审一下这段代码", Path("/k/wb/x"), False, 90, "无空指针", 5,
                       mode=er.MODE_REVIEW_FIRST, review_scope="src/api", is_git_repo=True)
    assert "先评后做" in b and "src/api" in b and "工作台" in b
    assert "写入权限" in b and "不要修改与问题无关的文件" in b and "是 git 仓库" in b
    # 不写「等待预检」——预检指令连续落库、不靠模型自觉
    assert "等待" not in b


def test_build_pre_review_and_re_review_order():
    pre = er.build_review_order("rev-a", Path("/k/wb/x"), "审代码", "无空指针", 90,
                                phase=er.PHASE_PRE_REVIEW, review_scope="src/api")
    assert pre.startswith('<pre-review-order skill="rev-a">')
    assert "src/api" in pre and "不作达标判定" in pre and "修复清单" in pre
    assert "通过阈值" not in pre                      # 预检不带阈值判定语
    assert "threshold=" not in pre
    re = er.build_review_order("rev-a", Path("/k/wb/x"), "审代码", "无空指针", 90,
                               review_scope="src/api", work_mode=er.MODE_REVIEW_FIRST)
    assert re.startswith('<review-order skill="rev-a" threshold="90">')
    assert "核实改动面" in re and "复审" in re and "通过阈值：90" in re


def test_build_fix_order():
    r = er.ReviewResult(60, False, issues=["a.py 空指针", "b.py 缺测试"], suggestions=["加守卫"],
                        summary="整体可用", phase=er.PHASE_PRE_REVIEW)
    fx = er.build_fix_order(r, Path("/k/wb/x"))
    assert fx.startswith("<fix-order>") and "工作清单" in fx
    assert "1. a.py 空指针" in fx and "2. b.py 缺测试" in fx
    assert "请根据以上问题修改既有对象" in fx and "/k/wb/x" in fx
    # 无未达标语义
    assert "未达标" not in fx and "threshold" not in fx


def test_system_extra_review_first_write_scope():
    s = er.build_system_extra("你是审查员", Path("/k"), Path("/k/wb/x"), [],
                              mode=er.MODE_REVIEW_FIRST, review_scope="src/api")
    assert "先评后做" in s and "src/api" in s
    assert "对既有对象的修改" in s and "diff 核实改动面" in s
    assert "只能写入产物目录" not in s


def test_store_work_mode_default_backfill(tmp_path):
    _mk_internal_skills(tmp_path, "rev-a")
    e = es.create_employee(_create_payload())
    assert e["work_mode"] == "work_first" and e["review_scope"] is None
    e2 = es.create_employee(_create_payload(name="rf", work_mode="review_first", review_scope="src"))
    assert e2["work_mode"] == "review_first" and e2["review_scope"] == "src"


def _run_loop_rf(world, cfg, task="审代码"):
    """先评后活派活：模拟 dispatch 的连续落库（brief → 预检指令，中间不跑模型）。"""
    scope = "src/api"
    brief = er.build_brief(task, world.artifact_dir, False, 90, "无空指针", 3,
                           mode=er.MODE_REVIEW_FIRST, review_scope=scope)
    world.store.ensure_message_user(world.state.session_id, brief)
    pre = er.build_review_order("rev-a", world.artifact_dir, task, "无空指针", 90,
                                phase=er.PHASE_PRE_REVIEW, review_scope=scope)
    world.store.ensure_message_user(world.state.session_id, pre)
    extra = er.build_system_extra("审查员", world.workdir, world.artifact_dir, [],
                                  mode=er.MODE_REVIEW_FIRST, review_scope=scope)
    return er._loop(world.state, cfg, task, brief, extra, pre)


async def _drive_rf(world, cfg):
    await _run_loop_rf(world, cfg)


def test_loop_rf_clean_pre_review_passes_immediately(tmp_path, monkeypatch):
    """零 issues 且分数 ≥ 阈值 → 直接达标，不进修复回合、不复审。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    # FakeSA 评审 issues 在 score>=90 时为 [] → 预检零 issues 且 95≥90 → 直接达标
    cfg = {**CFG, "work_mode": "review_first", "review_scope": "src/api"}
    asyncio.run(_drive_rf(w, cfg))
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_PASSED and end["score"] == 95
    assert end["iterations"] == 0                    # 预检不计迭代
    revs = _events(w.store, "sess-test", er.KIND_REVIEW)
    assert len(revs) == 1 and revs[0]["phase"] == "pre_review"
    # 只跑了预检一个回合，没有修复回合
    assert [t["kind"] for t in w.seen["turns"]] == ["review"]


def test_loop_rf_pre_then_fix_then_pass(tmp_path, monkeypatch):
    """预检 70（带 issues）→ 修复 → 复审 95 → 达标；迭代=1。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[70, 95])
    cfg = {**CFG, "work_mode": "review_first", "review_scope": "src/api"}
    asyncio.run(_drive_rf(w, cfg))
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_PASSED and end["score"] == 95 and end["iterations"] == 1
    # 回合序列：预检、修复、复审
    assert [t["kind"] for t in w.seen["turns"]] == ["review", "work", "review"]
    revs = _events(w.store, "sess-test", er.KIND_REVIEW)
    assert [r["phase"] for r in revs] == ["pre_review", "review"]
    assert revs[0]["iteration"] == 0 and revs[1]["iteration"] == 1
    # 消息流：brief → 预检指令 → 修复指令
    users = [json.loads(i.payload)["content"] for i in w.store.get_detail("sess-test") if i.kind == "message_user"]
    assert users[0].startswith("<assignment>")
    assert users[1].startswith("<pre-review-order")
    assert users[2].startswith("<fix-order>")


def test_loop_rf_pre_review_failed(tmp_path, monkeypatch):
    """预检未提交 → 独立交卷恢复；交卷仍拒绝才失败，不降级为先做后评。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95], review_submits=False,
                    fallback_review_submits=False)
    cfg = {**CFG, "work_mode": "review_first", "review_scope": "src/api"}
    asyncio.run(_drive_rf(w, cfg))
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_REVIEW_FAILED
    revs = _events(w.store, "sess-test", er.KIND_REVIEW)
    assert revs[0]["kind"] == "failed" and "预检" in revs[0]["error"]
    assert [t["kind"] for t in w.seen["turns"]] == ["review", "review_submit"]  # 预检 + 交卷，不进入修复


def test_service_dispatch_wait_and_idempotent_replay(tmp_path, monkeypatch):
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])

    async def _go():
        out = await svc.dispatch_employee(
            "e1", "写周报", request_id="weekly-1", origin_scope="session:main", requirements=[],
        )
        sid = out["assignment_id"]
        current = await svc.wait_assignment(sid, 30)
        assert current["status"] == "completed" and current["outcome"] == er.OUTCOME_PASSED
        again = await svc.dispatch_employee(
            "e1", "写周报", request_id="weekly-1", origin_scope="session:main", requirements=[],
        )
        assert again["assignment_id"] == sid and again["idempotent"] is True

    monkeypatch.setattr(es, "get_employee", lambda _id: _emp())
    asyncio.run(_go())


def test_dispatch_rf_scope_fixed_to_workdir(tmp_path, monkeypatch):
    """审查范围固定 = 工作目录（ADR-0071 修订）：员工配置的 review_scope 本期忽略，
    不存在/为空都不报错，指令里的审查范围 = 工作目录绝对路径。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])

    async def _go():
        # review_scope 配了不存在的目录也忽略，不校验、不失败
        out = er.dispatch(_emp(work_mode="review_first", review_scope="no/such/dir"), "审代码", requirements=[])
        sid = out["session_id"]
        users = [json.loads(i.payload)["content"] for i in w.store.get_detail(sid) if i.kind == "message_user"]
        assert users[0].startswith("<assignment>") and "先评后做" in users[0]
        assert users[1].startswith("<pre-review-order")
        # 审查范围 = 工作目录绝对路径，而非配置的 no/such/dir
        assert w.workdir.as_posix() in users[1] and "no/such/dir" not in users[1]
        t = er.get_task(sid)
        if t is not None:
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass

    asyncio.run(_go())


def test_sessions_store_append_event_and_open(tmp_path):
    store = _store(tmp_path)
    sid = store.new_session_id()
    store.create(SessionSummary(id=sid, type=SessionType.CHAT, title="t", preview="", mode=er.SESSION_MODE,
                                created_at=_now(), updated_at=_now()))
    store.append_event(sid, er.KIND_START, {"a": 1})
    store.ensure_message_user(sid, "hi")
    assert store.append_event(sid, er.KIND_REVIEW, {"b": 2}) == 2
    assert [i.kind for i in store.get_events(sid, er.KIND_REVIEW)] == [er.KIND_REVIEW]
    assert store.sessions_with_open_event(er.KIND_START, er.KIND_END) == [sid]
    store.append_event(sid, er.KIND_END, {"outcome": "passed"})
    assert store.sessions_with_open_event(er.KIND_START, er.KIND_END) == []
    assert [m["role"] for m in store.get_chat_history(sid)] == ["user"]


# ---------------------------------------------------------------------------
# ADR-0072 / ADR-0133：任务明示要求——端到端循环
# （要求由编排者提取并经用户确认后传入；宿主不读 task 文本）
# ---------------------------------------------------------------------------


def _write_artifact(w, name: str, body: str) -> None:
    (w.artifact_dir / name).write_text(body, encoding="utf-8")


def _R(kind, tier="strict", lo=None, hi=None, unit=None, quote="q"):
    item = {"kind": kind, "tier": tier, "min": lo, "max": hi, "quote": quote}
    if unit:
        item["unit"] = unit
    return er.reqs.validate_requirements([item])[0]


LEN_3000 = lambda: _R("length", lo=3000, quote="不少于 3000 字")        # noqa: E731
LEN_500 = lambda: _R("length", lo=500, quote="不少于 500 字")            # noqa: E731
FLEX_1000 = lambda: _R("length", "flex", lo=1000, quote="1000 字左右")   # noqa: E731
ARXIV_3 = lambda: _R("sources", lo=3, unit="arxiv", quote="下载 3 篇论文")  # noqa: E731


def test_loop_caps_score_when_explicit_length_unmet(tmp_path, monkeypatch):
    """评审员给 95，但已确认的「不少于 3000 字」实测不达标 → 封顶 89、必返工；
    评审指令带宿主度量、返工指令带实测值与差值。第二轮补足后放行。"""
    task = "写调研报告，不少于 3000 字"
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95, 95])
    _write_artifact(w, "报告.md", "# T\n\n## 甲\n\n" + "字" * 1000)
    cfg = {**CFG, "max_iterations": 3}
    brief = er.build_brief(task, w.artifact_dir, False, 90, "三节齐全", 3)
    w.store.ensure_message_user(w.state.session_id, brief)
    asyncio.run(er._loop(w.state, cfg, task, brief, "x", requirements=[LEN_3000()]))

    revs = _events(w.store, "sess-test", er.KIND_REVIEW)
    assert [r["score"] for r in revs] == [89, 89, 89]        # 三轮都不达标（产物没变）
    assert revs[0]["raw_score"] == 95 and revs[0]["passed"] is False
    assert revs[0]["measures"]["unmet"] == ["不少于 3000 字"]
    assert revs[0]["measures"]["length"]["cjk"] == 1001     # 标题 T 是英文词，甲 1 字 + 1000
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_EXHAUSTED and end["score"] == 89 and end["iterations"] == 3

    users = [json.loads(i.payload)["content"] for i in w.store.get_detail("sess-test")
             if i.kind == "message_user"]
    assert "<host-measures>" in users[1] and "不得判为达标" in users[1]
    assert "字数：1,001 字（周报/20260101-任务/报告.md 1001/1）" in users[1]
    assert "【任务要求】不少于 3000 字：实测 1,001 字，还差 1,999 字，请补足。" in users[2]
    assert "评审员给出 95 分，但任务明示要求未达标，按 89 分计" in users[2]


def test_loop_passes_when_length_met_and_silent_without_requirements(tmp_path, monkeypatch):
    task = "写调研报告，不少于 500 字"
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    _write_artifact(w, "报告.md", "字" * 600)
    brief = er.build_brief(task, w.artifact_dir, False, 90, "三节齐全", 3)
    w.store.ensure_message_user(w.state.session_id, brief)
    asyncio.run(er._loop(w.state, CFG, task, brief, "x", requirements=[LEN_500()]))
    revs = _events(w.store, "sess-test", er.KIND_REVIEW)
    assert revs[0]["score"] == 95 and revs[0]["raw_score"] is None and revs[0]["measures"]["unmet"] == []
    assert _events(w.store, "sess-test", er.KIND_END)[0]["outcome"] == er.OUTCOME_PASSED

    # 用户确认无可数要求（requirements=[]）→ 机制静默：评审指令不带度量，payload measures 为 None
    w2 = _fake_world(tmp_path / "b", monkeypatch, score_plan=[95], session_id="sess-b")
    _write_artifact(w2, "报告.md", "字" * 10)
    brief2 = er.build_brief("写调研报告", w2.artifact_dir, False, 90, "三节齐全", 3)
    w2.store.ensure_message_user(w2.state.session_id, brief2)
    asyncio.run(er._loop(w2.state, CFG, "写调研报告", brief2, "x", requirements=[]))
    users = [json.loads(i.payload)["content"] for i in w2.store.get_detail("sess-b")
             if i.kind == "message_user"]
    assert "<host-measures>" not in users[1]
    assert _events(w2.store, "sess-b", er.KIND_REVIEW)[0]["measures"] is None


def test_loop_ignores_numbers_in_task_text(tmp_path, monkeypatch):
    """宿主不读 task 文本（ADR-0133）：任务里写着「不少于 3000 字」，但用户确认时
    删掉了这条（requirements=[]）→ 不度量、不封顶。确认什么就度量什么。"""
    task = "写周报，不少于 3000 字，至少 5 个章节"
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    _write_artifact(w, "周报.md", "字" * 10)
    brief = er.build_brief(task, w.artifact_dir, False, 90, "三节齐全", 3)
    w.store.ensure_message_user(w.state.session_id, brief)
    asyncio.run(er._loop(w.state, CFG, task, brief, "x", requirements=[]))
    revs = _events(w.store, "sess-test", er.KIND_REVIEW)
    assert revs[0]["score"] == 95 and revs[0]["measures"] is None
    assert _events(w.store, "sess-test", er.KIND_END)[0]["outcome"] == er.OUTCOME_PASSED


def test_loop_sources_counted_across_turns_and_capped(tmp_path, monkeypatch):
    """检索量：工作回合的下载调用被累计；评审员自己下载不计入（评审回合不收集）；
    已确认的要求「下载 3 篇论文」只下了 1 篇 → 封顶。"""
    task = "调研，下载 3 篇论文"
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    _write_artifact(w, "报告.md", "字" * 10)

    # FakeSA 不会触发 emitter 的 TOOL_CALL 事件；改为在 _run_turn 层注入 tool_calls
    real_run_turn = er._run_turn

    async def _fake_run_turn(store, session_id, message, **kw):
        out, em = await real_run_turn(store, session_id, message, **kw)
        if message.startswith("<assignment>"):
            em.tool_calls.extend([
                {"name": "mcp__arxiv__download", "input": {"arxiv_id": "1.1"}},
                {"name": "mcp__arxiv__download", "input": {"arxiv_id": "1.1"}, "is_error": True},
            ])
        elif message.startswith("<review-order"):
            em.tool_calls.append({"name": "mcp__arxiv__download", "input": {"arxiv_id": "9.9"}})
        return out, em

    monkeypatch.setattr("doclens.web_v2.employee_turns.run_turn", _fake_run_turn)
    brief = er.build_brief(task, w.artifact_dir, False, 90, "三节齐全", 3)
    w.store.ensure_message_user(w.state.session_id, brief)
    asyncio.run(er._loop(w.state, CFG, task, brief, "x", requirements=[ARXIV_3()]))

    rev = _events(w.store, "sess-test", er.KIND_REVIEW)[0]
    assert rev["measures"]["sources"]["arxiv"] == 1          # 评审回合的下载不计
    assert rev["measures"]["unmet"] == ["不少于 3 篇论文"]
    assert rev["score"] == 89 and rev["raw_score"] == 95
    users = [json.loads(i.payload)["content"] for i in w.store.get_detail("sess-test")
             if i.kind == "message_user"]
    assert "论文 1 篇" in users[1] and "不要自己去下载资料" in users[1]
    assert "【任务要求】不少于 3 篇论文：实测 1 篇论文，还差 2 篇论文" in users[2]


def test_loop_flex_requirement_never_caps(tmp_path, monkeypatch):
    task = "写 1000 字左右的报告"
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    _write_artifact(w, "报告.md", "字" * 300)              # 远低于 900–1100
    brief = er.build_brief(task, w.artifact_dir, False, 90, "三节齐全", 3)
    w.store.ensure_message_user(w.state.session_id, brief)
    asyncio.run(er._loop(w.state, CFG, task, brief, "x", requirements=[FLEX_1000()]))
    rev = _events(w.store, "sess-test", er.KIND_REVIEW)[0]
    assert rev["score"] == 95 and rev["raw_score"] is None and rev["measures"]["unmet"] == []
    assert _events(w.store, "sess-test", er.KIND_END)[0]["outcome"] == er.OUTCOME_PASSED


def test_loop_review_first_skips_requirements(tmp_path, monkeypatch):
    """先评后做完全不做任务明示要求（ADR-0072 §4）——即使传入了已确认的要求。"""
    task = "修代码，不少于 3000 字，下载 3 篇论文"
    w = _fake_world(tmp_path, monkeypatch, score_plan=[0, 95])
    _write_artifact(w, "note.md", "字" * 10)
    cfg = {**CFG, "work_mode": er.MODE_REVIEW_FIRST}
    pre = er.build_review_order("rev-a", w.artifact_dir, task, "无缺陷", 90,
                                phase=er.PHASE_PRE_REVIEW, review_scope=w.workdir.as_posix())
    brief = er.build_brief(task, w.artifact_dir, False, 90, "无缺陷", 3,
                           mode=er.MODE_REVIEW_FIRST, review_scope=w.workdir.as_posix())
    w.store.ensure_message_user(w.state.session_id, brief)
    w.store.ensure_message_user(w.state.session_id, pre)
    asyncio.run(er._loop(w.state, cfg, task, brief, "x", pre, requirements=[LEN_3000(), ARXIV_3()]))
    revs = _events(w.store, "sess-test", er.KIND_REVIEW)
    assert all(r["measures"] is None for r in revs)
    users = [json.loads(i.payload)["content"] for i in w.store.get_detail("sess-test")
             if i.kind == "message_user"]
    assert not any("<host-measures>" in u for u in users)


# ---------------------------------------------------------------------------
# 4. 派活留档（实验数据）
# ---------------------------------------------------------------------------


def _record(w) -> dict:
    path = w.artifact_dir / er.ASSIGNMENT_RECORD_FILENAME
    assert path.exists(), "派活结束应落盘 assignment_record.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_assignment_record_written_on_pass(tmp_path, monkeypatch):
    """达标结局：留档含结局、分数、迭代数、token 与逐回合记录。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[70, 95], usage_per_turn=1000)
    asyncio.run(_run_loop(w, CFG))
    rec = _record(w)
    assert rec["schema"] == 1
    assert rec["outcome"] == er.OUTCOME_PASSED
    assert rec["score"] == 95 and rec["threshold"] == 90
    assert rec["iterations"] == 2 and rec["max_iterations"] == 3
    assert rec["tokens_spent"] == 4000          # 4 回合 × 1000
    assert rec["employee_name"] == "tom" and rec["work_mode"] == er.MODE_WORK_FIRST
    assert rec["task"] == "写周报"
    # 回合序列与状态机一致
    assert [t["kind"] for t in rec["turns"]] == ["work", "review", "work", "review"]
    # 评审回合记录分数与阈值；工作回合记录申报状态
    revs = [t for t in rec["turns"] if t["kind"] == "review"]
    assert [t["score"] for t in revs] == [70, 95]
    assert all(t["threshold"] == 90 for t in revs)
    assert all(t["capped"] is False for t in revs)
    assert all(t["raw_score"] is None for t in revs)
    assert revs[0]["n_issues"] == 1 and revs[1]["n_issues"] == 0
    assert all(t["n_checks"] == 1 for t in revs)


def test_assignment_record_records_capping(tmp_path, monkeypatch):
    """封顶：留档同时保留模型原分与封顶后分数，capped 标记为真。"""
    task = "写周报，不少于 3000 字"
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    _write_artifact(w, "note.md", "字" * 1001)
    cfg = {**CFG, "max_iterations": 1}
    asyncio.run(_run_loop(w, cfg, task=task, requirements=[
        {"kind": "length", "tier": "strict", "min": 3000, "quote": "不少于 3000 字"}]))
    rec = _record(w)
    assert rec["outcome"] == er.OUTCOME_EXHAUSTED
    rev = [t for t in rec["turns"] if t["kind"] == "review"][0]
    assert rev["capped"] is True
    assert rev["raw_score"] == 95 and rev["score"] == 89
    assert rec["score"] == 89
    # 未达标要求进入留档
    assert rev["unmet"] and any("3000" in u for u in rev["unmet"])
    assert rec["requirements"] and rec["requirements"][0]["kind"] == "length"


def test_assignment_record_tracks_submission_recovery(tmp_path, monkeypatch):
    """评审未交卷经独立交卷回合恢复：留档记 recovered_by_submission 与补交 token。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95], usage_per_turn=500,
                    review_submits=False)
    asyncio.run(_run_loop(w, CFG))
    rec = _record(w)
    rev = [t for t in rec["turns"] if t["kind"] == "review"][0]
    assert rev["recovered_by_submission"] is True
    assert rev["submission_turn_tokens"] == 500
    assert rec["outcome"] == er.OUTCOME_PASSED


def test_assignment_record_on_review_failed(tmp_path, monkeypatch):
    """评审失败（始终不交卷）：留档仍落盘，结局 review_failed。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95],
                    review_submits=False, fallback_review_submits=False)
    asyncio.run(_run_loop(w, CFG))
    rec = _record(w)
    assert rec["outcome"] == er.OUTCOME_REVIEW_FAILED
    assert rec["score"] is None
    rev = [t for t in rec["turns"] if t["kind"] == "review"][0]
    assert rev["result_kind"] == "failed" and rev["error"]
    assert rev["recovered_by_submission"] is True   # 独立交卷回合启动过，但仍未提交


def test_aggregate_turn_log():
    """汇总指标：回合数、封顶数、交卷兜底数、分数序列。"""
    log = [
        {"kind": "work", "tokens": 10},
        {"kind": "review", "tokens": 5, "score": 89, "raw_score": 95, "capped": True,
         "result_kind": "review", "recovered_by_submission": False,
         "unmet": ["不少于 3000 字"]},
        {"kind": "work", "tokens": 8},
        {"kind": "review", "tokens": 6, "score": 95, "raw_score": None, "capped": False,
         "result_kind": "review", "recovered_by_submission": True, "unmet": []},
        {"kind": "review", "tokens": 4, "score": None, "raw_score": None, "capped": False,
         "result_kind": "failed", "recovered_by_submission": True, "unmet": []},
    ]
    agg = er._aggregate_turn_log(log)
    assert agg["n_turns"] == 5
    assert agg["n_work_turns"] == 2 and agg["n_review_turns"] == 3
    assert agg["n_capped"] == 1 and agg["n_recovered_by_submission"] == 2
    assert agg["n_review_failed"] == 1
    assert agg["n_unmet_rounds"] == 1
    assert agg["scores"] == [89, 95] and agg["raw_scores"] == [95]


def test_write_assignment_record_never_raises(tmp_path):
    """留档失败不抛（观测手段不能影响派活结局）。"""
    missing = tmp_path / "不存在的目录"
    assert er.write_assignment_record(
        missing, session_id="s", employee={"id": "e", "name": "n"}, task="t",
        work_mode=er.MODE_WORK_FIRST, outcome=er.OUTCOME_PASSED, score=90, iterations=1,
        tokens_spent=1, token_budget=0, threshold=90, max_iterations=3, turn_log=[],
    ) is None


# ---------------------------------------------------------------------------
# 空 model_preset_id = 跟随主会话模型（2026-12-11 用户决策）
# ---------------------------------------------------------------------------


def test_work_preset_follows_main_session_when_empty(monkeypatch):
    """model_preset_id 为空 → 用主会话当前激活预设（按预设名反查）。"""
    from doclens.web_v2 import presets_store
    monkeypatch.setattr(presets_store, "list_presets",
                        lambda kind=None: [{"id": "ds", "name": "DeepSeek-Flash"}, {"id": "glm", "name": "GLM"}])
    monkeypatch.setattr(presets_store, "get_preset_raw", lambda pid: {"ds": PRESET_DS}.get(pid))
    monkeypatch.setattr("doclens.web_v2.deps.get_config",
                        lambda: SimpleNamespace(active_llm_preset="DeepSeek-Flash"))
    preset, follows = er._work_preset_for({"model_preset_id": ""})
    assert follows is True and preset is PRESET_DS


def test_work_preset_empty_falls_back_to_runtime_config(monkeypatch):
    """预设名反查不到（改名/删除）→ 用 runtime 实际配置合成，仍能跟随。"""
    from doclens.web_v2 import presets_store
    monkeypatch.setattr(presets_store, "list_presets", lambda kind=None: [])
    monkeypatch.setattr("doclens.web_v2.deps.get_config",
                        lambda: SimpleNamespace(active_llm_preset="已被删除的预设"))
    rc = SimpleNamespace(model_id="deepseek-flash", base_url="https://api.deepseek.com/anthropic",
                         protocol="anthropic", api_key="k")
    monkeypatch.setattr("doclens.web_v2.deps.get_agent",
                        lambda: SimpleNamespace(runtime=SimpleNamespace(config=rc)))
    preset, follows = er._work_preset_for({"model_preset_id": ""})
    assert follows is True
    assert preset["model_id"] == "deepseek-flash" and preset["protocol"] == "anthropic"


def test_work_preset_explicit_id_still_used(monkeypatch):
    """非空 id 仍按 id 解析（不走跟随），查不到则视为配置错误。"""
    monkeypatch.setattr("doclens.web_v2.employee_llm.preset_or_none", lambda pid: {"glm": PRESET_GLM}.get(pid))
    preset, follows = er._work_preset_for({"model_preset_id": "glm"})
    assert follows is False and preset is PRESET_GLM
    missing, follows2 = er._work_preset_for({"model_preset_id": "gone"})
    assert missing is None and follows2 is False


def test_employees_store_model_missing_allows_empty(tmp_path, monkeypatch):
    """空 model_preset_id 不算缺失；非空但查不到才是配置错误。"""
    from doclens.web_v2 import employees_store as es
    monkeypatch.setattr(es, "_llm_preset_ids", lambda: {"ds"})
    base = {"id": "e", "name": "n", "model_preset_id": "", "review_model_presets": [],
            "review_skill": "r", "artifact_root": "a"}
    assert es._decorate(dict(base))["model_missing"] is False
    assert es._decorate({**base, "model_preset_id": "gone"})["model_missing"] is True
    assert es._decorate({**base, "model_preset_id": "ds"})["model_missing"] is False


# ---------------------------------------------------------------------------
# 9. 通用型员工（ADR-0134）：免检通过 / 全库可写 / 验收标准
# ---------------------------------------------------------------------------


def test_unconditional_pass_skips_threshold(tmp_path, monkeypatch):
    """免检通过：评审 40 分 + 有 issues，仍以 passed 结束，一轮即止、不返工。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[40])
    asyncio.run(_run_loop(w, {**CFG, "unconditional_pass": True}))
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_PASSED and end["score"] == 40
    assert end["iterations"] == 1
    assert end["unconditional"] is True
    assert end["unconditional_pass"] is True
    assert end["review_issues"] == ["补来源"] and end["review_summary"] == "ok"
    assert [t["kind"] for t in w.seen["turns"]] == ["work", "review"]     # 没有返工回合
    rev = _events(w.store, "sess-test", er.KIND_REVIEW)[0]
    assert rev["unconditional"] is True and rev["passed"] is False         # passed 字段如实，不改
    assert rev["threshold"] == 90


def test_unconditional_pass_does_not_cap(tmp_path, monkeypatch):
    """免检通过不封顶：明确要求未达标时 raw_score 不动（封顶的前提是以分数定去留）。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    (w.artifact_dir / "报告.md").write_text("短", encoding="utf-8")       # 远不到 3000 字
    reqs_in = [{"kind": "length", "tier": "strict", "min": 3000, "quote": "不少于 3000 字"}]
    asyncio.run(_run_loop(w, {**CFG, "unconditional_pass": True}, requirements=reqs_in))
    rev = _events(w.store, "sess-test", er.KIND_REVIEW)[0]
    assert rev["score"] == 95 and rev["raw_score"] is None                 # 未封顶
    assert rev["measures"]["unmet"] == ["不少于 3000 字"]                   # 事实照报
    assert _events(w.store, "sess-test", er.KIND_END)[0]["outcome"] == er.OUTCOME_PASSED


def test_threshold_still_applies_without_unconditional_flag(tmp_path, monkeypatch):
    """对照：没开免检通过的员工，40 分照常返工（既有行为不变）。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[40, 40, 40])
    asyncio.run(_run_loop(w, CFG))
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_EXHAUSTED and end["iterations"] == 3
    assert "unconditional" not in end


def test_unconditional_pass_review_failed_still_fails(tmp_path, monkeypatch):
    """免检通过不免除结束契约：评审未提交仍是评审失败。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95], review_submits=False,
                    fallback_review_submits=False)
    asyncio.run(_run_loop(w, {**CFG, "unconditional_pass": True}))
    end = _events(w.store, "sess-test", er.KIND_END)[0]
    assert end["outcome"] == er.OUTCOME_REVIEW_FAILED


def test_workdir_write_changes_boundary_root(tmp_path, monkeypatch):
    """全库可写：写入边界取知识库根——产物目录外的写入不再被拒。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    (w.workdir / "README.md").write_text("原", encoding="utf-8")
    captured = {}

    real_boundary = er.bind_write_boundary

    def spy(handlers, root, workdir):
        captured["root"] = root
        return real_boundary(handlers, root, workdir)

    monkeypatch.setattr(er, "bind_write_boundary", spy)
    asyncio.run(_run_loop(w, {**CFG, "workdir_write": True}))
    assert captured["root"] == w.workdir
    handlers = {"write_file": lambda *a, **k: "ok"}
    bounded = real_boundary(dict(handlers), w.workdir, w.workdir)
    assert bounded["write_file"](str(w.workdir / "README.md")) == "ok"


def test_workdir_write_false_keeps_artifact_boundary(tmp_path, monkeypatch):
    """对照：未开全库可写的员工，边界仍是产物目录（既有行为不变）。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    captured = {}
    real_boundary = er.bind_write_boundary
    monkeypatch.setattr(er, "bind_write_boundary",
                        lambda h, root, wd: (captured.__setitem__("root", root), real_boundary(h, root, wd))[1])
    asyncio.run(_run_loop(w, CFG))
    assert captured["root"] == w.artifact_dir


def test_system_extra_workdir_write():
    s = er.build_system_extra("x", Path("C:/kb"), Path("C:/kb/员工产物/g/20260101-abc"), [],
                              workdir_write=True)
    assert "可以修改知识库工作目录内的任何文件" in s
    assert "只能写入产物目录" not in s
    assert "submit_deliverables" in s and "申报每一份交付物的路径" in s
    s2 = er.build_system_extra("x", Path("C:/kb"), Path("C:/kb/员工产物/g/20260101-abc"), [])
    assert "只能写入产物目录" in s2


def test_review_order_deliverable_lead_by_declaration_mode(tmp_path):
    art = tmp_path / "员工产物" / "g" / "20260101-abc"
    art.mkdir(parents=True)
    # 仅产物目录：线索是产物目录
    plain = er.build_review_order("rev-a", art, "写周报", "三节齐全", 90)
    assert f"- 产物目录：{art.as_posix()}" in plain and "通过阈值：90 分" in plain
    assert "知识库不是 git 仓库" in plain                 # 三种情形都告知是否 git（ADR-0134 §5）
    assert "git status" not in plain                     # 但非 git 时不给 git 提示
    # 全库可写 + 已申报：线索是申报路径，明示别去产物目录找
    ww = er.build_review_order("rev-a", art, "改 README", "三节齐全", 90, workdir_write=True,
                               declared=["README.md", "docs/x.md"], is_git_repo=True)
    assert "`README.md`" in ww and "`docs/x.md`" in ww
    assert "不要去那里找" in ww and "git status" in ww
    assert "- 产物目录（仅临时文件与留档）" in ww       # 产物目录降级为留档说明，不再是评审对象
    assert "- 产物目录：" not in ww
    # 全库可写 + 未申报：让评审自寻，并提示 git
    ww2 = er.build_review_order("rev-a", art, "改 README", "三节齐全", 90, workdir_write=True,
                                is_git_repo=True)
    assert "未申报" in ww2 and "git status" in ww2 and "不要凭空评一个分数" in ww2


def test_review_order_acceptance_criteria_and_unconditional_wording(tmp_path):
    art = tmp_path / "员工产物" / "g" / "20260101-abc"
    art.mkdir(parents=True)
    s = er.build_review_order("rev-a", art, "写周报", "三节齐全", 90,
                              acceptance_criteria="1. 三节齐全\n2. 每节一个来源",
                              unconditional_pass=True)
    assert "本次验收标准" in s and "三节齐全\n2. 每节一个来源" in s
    assert "不做门槛判定" in s and "通过阈值" not in s
    # 不传验收标准 / 不免检：措辞回到既有形态
    s2 = er.build_review_order("rev-a", art, "写周报", "三节齐全", 90)
    assert "本次验收标准" not in s2 and "通过阈值：90 分" in s2


def test_brief_carries_acceptance_criteria_and_unconditional_note():
    s = er.build_brief("写周报", Path("C:/kb/a/b"), False, 90, "三节齐全", 3,
                       acceptance_criteria="三节齐全", unconditional_pass=True,
                       workdir_write=True, is_git_repo=True)
    assert "本次验收标准" in s and "三节齐全" in s
    assert "分数不决定任务是否完成" in s and "达到 90 分才算完成" not in s
    assert "可以修改知识库工作目录内的任何文件" in s and "是 git 仓库" in s
    s2 = er.build_brief("写周报", Path("C:/kb/a/b"), False, 90, "三节齐全", 3)
    assert "本次验收标准" not in s2 and "达到 90 分才算完成" in s2
    assert "只能写入产物目录" in s2


def test_measure_skips_when_workdir_write_and_no_declaration(tmp_path, monkeypatch):
    """全库可写且未申报：字数 / 章节 / 图表跳过并注明，不扫目录；检索量照常。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    (w.artifact_dir / "草稿.md").write_text("草" * 5000, encoding="utf-8")  # 不该被当成产物

    async def _go():
        runner = er._TurnRunner(
            w.store, "sess-test", runtime=SimpleNamespace(config=SimpleNamespace(planify_context_window=128_000)),
            workdir=w.workdir, provider=None, model="m", tools=[], handlers={},
            skills_loader=None, system_extra="", interrupt=asyncio.Event(), tracer=None,
            max_rounds=0, review_rounds=0, review_provider=None, review_model="m",
            review_skill="rev-a", task="改 README", criteria="c", threshold=90,
            artifact_dir=w.artifact_dir, workdir_write=True,
            requirements=er.reqs.validate_requirements([
                {"kind": "length", "tier": "strict", "min": 3000, "quote": "不少于 3000 字"},
            ]),
        )
        m = await runner._measure()
        assert m["skipped"] and "未申报" in m["skipped"]
        assert m["length"] is None and m["unmet"] == []

    asyncio.run(_go())


def test_measure_unchanged_for_artifact_bound_employee(tmp_path, monkeypatch):
    """对照：仅产物目录可写的员工，未申报仍扫产物目录（既有行为不变）。"""
    w = _fake_world(tmp_path, monkeypatch, score_plan=[95])
    (w.artifact_dir / "报告.md").write_text("字" * 3000, encoding="utf-8")

    async def _go():
        runner = er._TurnRunner(
            w.store, "sess-test", runtime=SimpleNamespace(config=SimpleNamespace(planify_context_window=128_000)),
            workdir=w.workdir, provider=None, model="m", tools=[], handlers={},
            skills_loader=None, system_extra="", interrupt=asyncio.Event(), tracer=None,
            max_rounds=0, review_rounds=0, review_provider=None, review_model="m",
            review_skill="rev-a", task="写报告", criteria="c", threshold=90,
            artifact_dir=w.artifact_dir,
            requirements=er.reqs.validate_requirements([
                {"kind": "length", "tier": "strict", "min": 3000, "quote": "不少于 3000 字"},
            ]),
        )
        m = await runner._measure()
        assert "skipped" not in m and m["length"]["cjk"] == 3000

    asyncio.run(_go())


def test_delivery_declaration_resolves_against_workdir_when_workdir_write(tmp_path):
    """全库可写：申报的相对路径以工作目录为根——README.md 指知识库根的那个。"""
    (tmp_path / "README.md").write_text("kb", encoding="utf-8")
    art = tmp_path / "员工产物" / "g" / "20260101-abc"
    art.mkdir(parents=True)
    (art / "README.md").write_text("art", encoding="utf-8")
    r = er.validate_delivery_declaration(
        tmp_path, {"summary": "", "deliverables": [{"path": "README.md"}]},
        artifact_dir=art, workdir_write=True)
    assert r["deliverables"][0]["path"] == "README.md" and r["deliverables"][0]["exists"] is True
    # 对照：仅产物目录可写时，同一条申报指向产物目录的那个
    r2 = er.validate_delivery_declaration(
        tmp_path, {"summary": "", "deliverables": [{"path": "README.md"}]}, artifact_dir=art)
    assert r2["deliverables"][0]["path"] == "员工产物/g/20260101-abc/README.md"


def test_store_backfills_new_flags(tmp_path):
    _mk_internal_skills(tmp_path, "rev-a")
    e = es.create_employee(_create_payload())
    assert e["workdir_write"] is False and e["unconditional_pass"] is False
    # 旧数据（无这两个键）读时兜底
    raw = {"id": "old", "name": "old", "created_at": "t", "updated_at": "t",
           "prompt": "p", "review_skill": "rev-a", "artifact_root": "a", "review_criteria": "c"}
    d = es._decorate(raw)
    assert d["workdir_write"] is False and d["unconditional_pass"] is False
    upd = es.update_employee(e["id"], EmployeeUpdate(workdir_write=True, unconditional_pass=True)
                             .model_dump(exclude_unset=True))
    assert upd["workdir_write"] is True and upd["unconditional_pass"] is True
