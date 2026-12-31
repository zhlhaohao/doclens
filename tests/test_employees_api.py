"""数字员工 API 层（路由函数直调 + 桩注入，不起 TestClient——对齐 test_manual_compact_api 先例）。

覆盖：CRUD 映射（201/404/409）、工具/技能目录、派活的前置校验（404/400/409）、
员工预置（列出 / 从预置新增 / 单实例判重 / 工蜂编号 / 技能不复制直接加载 / 删除不影响技能）、
enabled 已取消（模型无该字段、旧 JSON 残留键忽略）、删除被进行中派活阻止、停止。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.responses import JSONResponse

from doclens.web_v2 import employee_runner as er
from doclens.web_v2 import employees_store as es
from doclens.web_v2.api import employees as api
from doclens.web_v2.api.errors import CortexAPIError
from doclens.web_v2.models.employee import (
    EmployeeCreate,
    EmployeeUpdate,
)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "get_global_cortex_dir", lambda: Path(tmp_path) / "global")
    d = Path(tmp_path) / "global" / "employee_presets" / "_test" / "skills" / "rev-a"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: rev-a\ndescription: 评审技能\n---\n", encoding="utf-8",
    )
    er._active.clear()
    yield
    er._active.clear()


def _req(**over):
    base = dict(name="tom", prompt="调研", model_preset_id="p1", artifact_root="调研", review_criteria="有来源",
                review_skill="rev-a")
    base.update(over)
    return EmployeeCreate(**base)


async def _call(coro):
    return await coro


def test_crud_mapping(monkeypatch):
    monkeypatch.setattr("doclens.web_v2.employee_llm.preset_or_none", lambda pid: {"x": 1} if pid == "p1" else None)
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets",
                        lambda kind=None: [{"id": "p1", "kind": "llm"}])
    created = asyncio.run(api.create_employee(_req()))
    assert created.name == "tom" and created.model_missing is False

    got = asyncio.run(api.get_employee(created.id))
    assert got.id == created.id

    upd = asyncio.run(api.update_employee(created.id, EmployeeUpdate(score_threshold=80)))
    assert upd.score_threshold == 80

    asyncio.run(api.create_employee(_req(name="alice")))
    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(api.create_employee(_req(name="TOM")))
    assert ei.value.status == 409 and ei.value.code == "NAME_CONFLICT"

    with pytest.raises(CortexAPIError) as ei2:
        asyncio.run(api.get_employee("nope"))
    assert ei2.value.status == 404

    assert asyncio.run(api.delete_employee(created.id)) == {"ok": True}
    with pytest.raises(CortexAPIError) as ei3:
        asyncio.run(api.delete_employee(created.id))
    assert ei3.value.status == 404


def test_catalogs(monkeypatch, tmp_path):
    runtime = SimpleNamespace(
        tools=[{"name": "bash"}, {"name": "search_kb"}, {"name": "mcp__wordcraft__execute"}, {"name": "task"}],
    )
    monkeypatch.setattr("doclens.web_v2.deps.get_agent", lambda: SimpleNamespace(runtime=runtime))
    monkeypatch.setattr(es, "get_global_cortex_dir", lambda: Path(tmp_path) / "cat")
    for n in ("alpha", "beta"):
        d = Path(tmp_path) / "cat" / "employee_presets" / "cat" / "skills" / n
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {n}\ndescription: {n} 技能\n---\n", encoding="utf-8",
        )
    tools = asyncio.run(api.tools_catalog())
    by = {t.name: t for t in tools.tools}
    assert by["bash"].group == "builtin" and by["search_kb"].group == "kb"
    assert by["mcp__wordcraft__execute"].server == "wordcraft" and by["task"].forbidden
    skills = asyncio.run(api.skills_catalog())   # 读内部技能库，不再是公开技能
    assert [s.name for s in skills.skills] == ["alpha", "beta"]
    assert skills.skills[0].description == "alpha 技能"


def test_dispatch_endpoint_removed():
    """派活只经编排技能（ADR-0133）：HTTP 派活端点与请求/响应模型已移除。"""
    import inspect
    from doclens.web_v2.models import employee as models
    assert not hasattr(api, "dispatch_employee")
    assert not hasattr(models, "EmployeeDispatchRequest")
    assert not hasattr(models, "EmployeeDispatchResponse")
    paths = [r.path for r in api.router.routes]
    assert not any(p.endswith("/dispatch") for p in paths), paths
    assert not any(p.startswith("/internal") for p in paths), paths
    # 查询与停止保留（派活卡轮询）
    assert "/assignments/{assignment_id}" in paths
    assert "/assignments/{assignment_id}/stop" in paths
    assert inspect.iscoroutinefunction(api.get_assignment)


def test_enabled_is_gone_and_legacy_key_ignored(monkeypatch):
    """2026-12-14 取消 enabled：模型没有该字段、PUT 碰不到、旧 JSON 里的残留键读时忽略。"""
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets",
                        lambda kind=None: [{"id": "p1", "kind": "llm"}])
    created = asyncio.run(api.create_employee(_req()))
    assert not hasattr(created, "enabled")
    assert not hasattr(api, "set_employee_enabled") and not hasattr(api, "EmployeeEnabledRequest")
    # 旧 JSON 里可能还留着 enabled 键（升级前停用过的员工）——读时丢弃，不影响可用性
    p = es._path()
    data = json.loads(p.read_text(encoding="utf-8"))
    data["employees"][0]["enabled"] = False
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    emp = es.list_employees()[0]
    assert "enabled" not in emp
    upd = asyncio.run(api.update_employee(created.id, EmployeeUpdate(score_threshold=70)))
    assert upd.score_threshold == 70 and not hasattr(upd, "enabled")


# ---------------------------------------------------------------------------
# 员工预置：列出 / 从预置新增 / 单实例判重 / 工蜂多实例编号 / 技能覆盖 / 删除不删技能
# ---------------------------------------------------------------------------


def _fake_presets(tmp_path: Path, monkeypatch) -> Path:
    """在临时目录造两个预置：单实例 researcher、多实例 worker-bee（各带一个技能副本）。"""
    root = tmp_path / "presets"
    rev = root / "_test" / "skills" / "rev-a"
    rev.mkdir(parents=True, exist_ok=True)
    (rev / "SKILL.md").write_text("---\nname: rev-a\ndescription: 评审技能\n---\n", encoding="utf-8")
    for d, (name, skill) in {"researcher": ("研究员", "research-report"),
                             "worker-bee": ("工蜂", "general-work")}.items():
        (root / d / "skills" / skill).mkdir(parents=True)
        (root / d / "employee.json").write_text(json.dumps({
            "name": name, "description": f"{name} 描述", "prompt": "p", "review_criteria": "c",
            "review_skill": "rev-a", "artifact_root": "员工产物/x",
            "skills_allow": [skill] if d == "researcher" else [],
        }, ensure_ascii=False), encoding="utf-8")
        (root / d / "skills" / skill / "SKILL.md").write_text(
            f"---\nname: {skill}\ndescription: {skill} 预置版\n---\n预置正文\n", encoding="utf-8")
    monkeypatch.setattr(es, "presets_dir", lambda: root)
    return root


def test_list_presets_reports_installed_and_next_name(tmp_path, monkeypatch):
    _fake_presets(tmp_path, monkeypatch)
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets",
                        lambda kind=None: [{"id": "p1", "kind": "llm"}])
    items = {p["preset"]: p for p in es.list_presets()}
    assert set(items) == {"researcher", "worker-bee"}
    assert items["researcher"]["multi_instance"] is False and items["researcher"]["installed"] is False
    assert items["worker-bee"]["multi_instance"] is True
    assert items["worker-bee"]["next_name"] == "工蜂-1"
    assert items["researcher"]["skills"] == ["research-report"]

    es.create_employee(_req(name="研究员", skills_allow=["research-report"]))
    es.create_employee(_req(name="工蜂-1", skills_allow=[]))
    es.create_employee(_req(name="工蜂-3", skills_allow=[]))        # 中间删过 2：编号不复用
    items = {p["preset"]: p for p in es.list_presets()}
    assert items["researcher"]["installed"] is True
    assert items["researcher"]["installed_as"] == ["研究员"]
    assert items["worker-bee"]["installed"] is False                 # 多实例永远可再加
    assert items["worker-bee"]["installed_as"] == ["工蜂-1", "工蜂-3"]
    assert items["worker-bee"]["next_name"] == "工蜂-4"              # 最大编号 +1


def test_preset_dedup_is_case_insensitive_like_employee_name_key(tmp_path, monkeypatch):
    """判重与员工名唯一键同口径（casefold）：在册 `paperbanana` 要认出预置 `PaperBanana` 已入库。

    真机踩坑：本机在册小写、预置大写，精确比较把已入库的预置误判成「可新增」。
    """
    root = tmp_path / "presets"
    (root / "pb" / "skills").mkdir(parents=True)
    (root / "pb" / "employee.json").write_text(json.dumps({
        "name": "PaperBanana", "prompt": "p", "review_criteria": "c", "review_skill": "rev-a",
        "artifact_root": "员工产物/x",
    }), encoding="utf-8")
    monkeypatch.setattr(es, "presets_dir", lambda: root)
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets",
                        lambda kind=None: [{"id": "p1", "kind": "llm"}])
    es.create_employee(_req(name="paperbanana"))
    item = es.list_presets()[0]
    assert item["installed"] is True and item["installed_as"] == ["paperbanana"]
    with pytest.raises(es.EmployeeError) as ei:
        es.create_from_preset("pb")
    assert ei.value.code == "PRESET_ALREADY_INSTALLED"
    # 工蜂实例族同样大小写不敏感：`Worker-Bee-2` 也算 base `worker-bee` 的实例
    assert es._instance_prefix_match("Worker-Bee-2", "worker-bee") is True
    assert es._instance_prefix_match("worker-bee", "worker-bee") is True
    assert es._instance_prefix_match("worker-bee-x", "worker-bee") is False   # 后缀非数字不算实例
    assert es._instance_prefix_match("worker-bee-2-extra", "worker-bee") is False


def test_create_from_preset_single_instance_rejects_duplicate(tmp_path, monkeypatch):
    _fake_presets(tmp_path, monkeypatch)
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets",
                        lambda kind=None: [{"id": "p1", "kind": "llm"}])
    first = asyncio.run(api.create_from_preset("researcher"))
    assert first.name == "研究员" and first.skills_missing == []
    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(api.create_from_preset("researcher"))
    assert ei.value.status == 409 and ei.value.code == "PRESET_ALREADY_INSTALLED"
    with pytest.raises(CortexAPIError) as ei2:
        asyncio.run(api.create_from_preset("nope"))
    assert ei2.value.status == 404 and ei2.value.code == "PRESET_NOT_FOUND"


def test_create_from_preset_worker_bee_numbers_and_skills_not_copied(tmp_path, monkeypatch):
    """工蜂可反复新增，编号 +1；技能只来自预置目录，不生成任何额外技能库。"""
    root = _fake_presets(tmp_path, monkeypatch)
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets",
                        lambda kind=None: [{"id": "p1", "kind": "llm"}])
    stray = Path(tmp_path) / "global" / "employee_skills" / "general-work"
    stray.mkdir(parents=True)
    (stray / "SKILL.md").write_text("---\nname: general-work\n---\n旧目录残留版本\n", encoding="utf-8")

    b1 = asyncio.run(api.create_from_preset("worker-bee"))
    b2 = asyncio.run(api.create_from_preset("worker-bee"))
    assert (b1.name, b2.name) == ("工蜂-1", "工蜂-2")
    # 工蜂预置自带 general-work，且与旧 employee_skills/ 里同名内容不同——预置版本胜出
    assert (root / "worker-bee" / "skills" / "general-work" / "SKILL.md").is_file()
    loader = er.internal_skill_loader()
    assert "预置正文" in loader.load("general-work")
    assert not (root / "worker-bee" / "skills" / "research-report").exists()
    r = asyncio.run(api.create_from_preset("researcher"))
    assert r.skills_missing == []
    assert "research-report" in loader.skills and "rev-a" in loader.skills
    assert "预置正文" in loader.load("research-report")


def test_stray_employee_skills_dir_is_ignored(tmp_path, monkeypatch):
    """残留的 employee_skills/ 目录不再作为技能来源：预置目录没有的技能报缺失。"""
    root = _fake_presets(tmp_path, monkeypatch)
    # 去掉带 rev-a 的测试辅助预置，只留一个不含 rev-only 的普通目录验证
    import shutil as _sh
    _sh.rmtree(root / "_test")
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets", lambda kind=None: [])
    legacy = Path(tmp_path) / "global" / "employee_skills" / "rev-only"
    legacy.mkdir(parents=True)
    (legacy / "SKILL.md").write_text("---\nname: rev-only\n---\n旧库\n", encoding="utf-8")
    assert "rev-only" not in es.internal_skill_names()
    loader = er.internal_skill_loader()
    assert loader is not None and "rev-only" not in loader.skills


def test_delete_employee_keeps_shared_skills(tmp_path, monkeypatch):
    """删除不连带删预置技能：两只工蜂共用同一预置目录技能，删一只后另一只仍可用。"""
    _fake_presets(tmp_path, monkeypatch)
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets",
                        lambda kind=None: [{"id": "p1", "kind": "llm"}])
    b1 = asyncio.run(api.create_from_preset("worker-bee"))
    b2 = asyncio.run(api.create_from_preset("worker-bee"))
    asyncio.run(api.delete_employee(b1.id))
    assert es.get_employee(b1.id) is None
    assert (tmp_path / "presets" / "worker-bee" / "skills" / "general-work" / "SKILL.md").is_file()
    assert es.get_employee(b2.id) is not None


def test_presets_dir_is_global_data_dir_not_package(tmp_path, monkeypatch):
    """预置唯一来源 = 全局数据目录 employee_presets/，不依赖包内路径。"""
    monkeypatch.setattr(es, "get_global_cortex_dir", lambda: tmp_path / "global")
    d = es.presets_dir()
    assert d == tmp_path / "global" / "employee_presets"
    assert es.list_presets() == []


def test_delete_blocked_and_stop_when_running(monkeypatch):
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets",
                        lambda kind=None: [{"id": "p1", "kind": "llm"}])
    created = asyncio.run(api.create_employee(_req()))
    st = er.AssignmentState(session_id="s-run", employee_id=created.id, employee_name="tom",
                            artifact_dir=Path("/k/a"), started_at="now", iteration=2)
    er._active["s-run"] = st

    res = asyncio.run(api.delete_employee(created.id))
    assert isinstance(res, JSONResponse) and res.status_code == 409
    body = json.loads(res.body)
    assert body["run"]["session_id"] == "s-run" and body["run"]["iteration"] == 2
    assert es.get_employee(created.id) is not None   # 未删

    run = asyncio.run(api.running_assignment(created.id))
    assert run.session_id == "s-run" and run.iteration == 2

    stopped = []
    monkeypatch.setattr(er, "stop", lambda sid: stopped.append(sid) or True)
    assert asyncio.run(api.stop_employee(created.id)).stopped is True
    assert stopped == ["s-run"]

    er._active.clear()
    assert asyncio.run(api.stop_employee(created.id)).stopped is False
    r204 = asyncio.run(api.running_assignment(created.id))
    assert r204.status_code == 204 and not r204.body
