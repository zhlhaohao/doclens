"""预置 ``employee.json`` 的 ``@<文件名>`` 文本引用（prompt / review_criteria 入库时内联展开）。

覆盖：两字段展开、不带 ``@`` 原样（兼容旧预置）、缺文件 / 路径分隔符 / ``..`` / 空文件
→ ``PRESET_INVALID`` 且不装技能不入库、非字符串原样交 Pydantic 校验、只展开两个字段、
API 直接创建员工时 ``@`` 开头按字面值（展开只对预置生效）。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from doclens.web_v2 import employee_runner as er
from doclens.web_v2 import employees_store as es
from doclens.web_v2.api import employees as api
from doclens.web_v2.models.employee import EmployeeCreate


def _preset(root: Path, name: str = "pb", **over) -> Path:
    """在 root 下造一个最小合法预置；over 覆盖 employee.json 字段。"""
    d = root / name
    d.mkdir(parents=True)
    raw = dict(name="PaperBanana", prompt="p", review_criteria="c", review_skill="rev-a",
               artifact_root="员工产物/x", model_preset_id="p1")
    raw.update(over)
    (d / "employee.json").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return d


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(es, "get_global_cortex_dir", lambda: Path(tmp_path) / "global")
    lib = Path(tmp_path) / "global" / "employee_presets" / "_test" / "skills" / "rev-a"
    lib.mkdir(parents=True)
    (lib / "SKILL.md").write_text("---\nname: rev-a\ndescription: 评审技能\n---\n", encoding="utf-8")
    root = tmp_path / "presets"
    root.mkdir()
    monkeypatch.setattr(es, "presets_dir", lambda: root)
    # presets_dir 指向 root 后，把 rev-a 放进 root 下以便聚合加载器找到
    rev = root / "_test" / "skills" / "rev-a"
    rev.mkdir(parents=True)
    (rev / "SKILL.md").write_text("---\nname: rev-a\ndescription: 评审技能\n---\n", encoding="utf-8")
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets",
                        lambda kind=None: [{"id": "p1", "kind": "llm"}])
    er._active.clear()
    yield root
    er._active.clear()


def test_expand_prompt_and_review_criteria_from_markdown_files(env):
    d = _preset(env, prompt="@prompt.md", review_criteria="@review.md")
    (d / "prompt.md").write_text(
        "# 身份\n\n你是一名研究员。\n\n- 严谨\n- 先结论后依据\n", encoding="utf-8",
    )
    (d / "review.md").write_text("\n  结论可信：每条事实能回到来源。\n", encoding="utf-8")
    emp = es.create_from_preset("pb")
    assert emp["prompt"] == "# 身份\n\n你是一名研究员。\n\n- 严谨\n- 先结论后依据"
    assert emp["review_criteria"] == "结论可信：每条事实能回到来源。"   # 去首尾空白
    stored = es.list_employees()[0]
    assert stored["prompt"].startswith("# 身份")
    assert stored["review_criteria"] == "结论可信：每条事实能回到来源。"   # 入库即内联，员工库自包含


def test_plain_string_passthrough_keeps_legacy_presets_working(env):
    _preset(env, prompt="普通提示词", review_criteria="普通标准")
    emp = es.create_from_preset("pb")
    assert emp["prompt"] == "普通提示词" and emp["review_criteria"] == "普通标准"


def test_missing_file_is_invalid_and_installs_nothing(env):
    d = _preset(env, prompt="@prompt.md", review_criteria="@review.md")
    (d / "prompt.md").write_text("有内容", encoding="utf-8")           # review.md 缺失
    (d / "skills" / "sk").mkdir(parents=True)
    (d / "skills" / "sk" / "SKILL.md").write_text("---\nname: sk\n---\n", encoding="utf-8")
    with pytest.raises(es.EmployeeError) as ei:
        es.create_from_preset("pb")
    assert ei.value.code == "PRESET_INVALID" and "review_criteria" in str(ei.value)
    assert es.list_employees() == []                                   # 不入库
    assert all("employee_skills" not in str(p) for p in es.preset_skill_dirs())


@pytest.mark.parametrize("ref", ["@../x.md", "@a/b.md", r"@a\b.md", "@..", "@."])
def test_path_traversal_and_separators_rejected(env, ref):
    (env / "x.md").write_text("越界", encoding="utf-8")
    _preset(env, prompt=ref)
    with pytest.raises(es.EmployeeError) as ei:
        es.create_from_preset("pb")
    assert ei.value.code == "PRESET_INVALID"


def test_empty_file_is_invalid(env):
    d = _preset(env, prompt="@prompt.md")
    (d / "prompt.md").write_text("   \n\n", encoding="utf-8")
    with pytest.raises(es.EmployeeError) as ei:
        es.create_from_preset("pb")
    assert ei.value.code == "PRESET_INVALID" and "为空" in str(ei.value)


def test_non_string_value_rejected_as_invalid(env):
    """字段类型错（如 prompt 为 null）走 Pydantic ValidationError，也映射 PRESET_INVALID 而非裸 500。"""
    _preset(env, prompt=None)
    with pytest.raises(es.EmployeeError) as ei:
        es.create_from_preset("pb")
    assert ei.value.code == "PRESET_INVALID" and "不合法" in str(ei.value)
    assert es.list_employees() == []


def test_only_prompt_and_review_criteria_are_expanded(env):
    d = _preset(env, description="@prompt.md", artifact_root="@prompt.md")
    (d / "prompt.md").write_text("不该被展开到这里", encoding="utf-8")
    emp = es.create_from_preset("pb")
    assert emp["description"] == "@prompt.md" and emp["artifact_root"] == "@prompt.md"


def test_at_prefix_literal_when_creating_employee_directly(env):
    """展开只对预置生效：API 直接创建员工，`@` 开头按字面值入库。"""
    emp = asyncio.run(api.create_employee(EmployeeCreate(
        name="tom", prompt="@prompt.md", review_criteria="@review.md", review_skill="rev-a",
        artifact_root="x", model_preset_id="p1",
    )))
    assert emp.prompt == "@prompt.md" and emp.review_criteria == "@review.md"
    asyncio.run(api.delete_employee(emp.id))


def test_expand_helper_is_pure_and_does_not_touch_runtime():
    """运行时语义不变：helper 只在预置路径被调用，本身无副作用。"""
    assert es._expand_preset_text("plain", Path("."), "prompt") == "plain"
    assert es._expand_preset_text(None, Path("."), "prompt") is None
    assert es._expand_preset_text(123, Path("."), "prompt") == 123
