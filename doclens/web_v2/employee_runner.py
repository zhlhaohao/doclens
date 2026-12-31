"""数字员工派活主循环与生命周期入口（ADR-0070/0063/0066）。

纯函数与执行层已按职责拆分为同包 5 个模块，本文件保留：
- ``_loop`` / ``_loop_work_first`` / ``_loop_review_first``：派活主循环；
- ``prepare_dispatch`` / ``start_prepared_dispatch`` / ``dispatch``：派活受理与启动；
- ``mark_interrupted_on_startup``：进程重启补记中断结局；
- 全部历史公共符号与测试白盒私有别名的兼容再导出（re-export），外部
  ``from doclens.web_v2 import employee_runner`` 的导入路径不变。

各子模块职责：
- ``employee_common``：常量、``ReviewResult`` / ``DispatchError`` / ``AssignmentState``、活动派活注册表与停止；
- ``employee_prompts``：产物目录、任务留档、系统/任务/评审/返工指令拼装、度量渲染；
- ``employee_tooling``：工具授权解析、写入边界、工具目录、看图 handler 注入、内部技能校验；
- ``employee_llm``：provider/预设解析、主会话跟随、额度兜底与单回合 ``run_turn``；
- ``employee_turns``：``TurnRunner``（工作/评审回合执行器、度量与封顶、留档累计）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from doclens.web_v2 import employee_requirements as reqs
from doclens.web_v2.chat_interrupt import register_interrupt, unregister_interrupt
from doclens.web_v2.chat_runner import get_task, try_register
from doclens.web_v2.employee_common import (
    ARXIV_DOWNLOAD_TOOLS,
    ARXIV_PAPERS_SUBDIR,
    FORBIDDEN_TOOLS,
    HASH_LEN,
    INJECTED_TOOLS,
    KIND_DELIVERY,
    KIND_END,
    KIND_REVIEW,
    KIND_START,
    MODE_REVIEW_FIRST,
    MODE_WORK_FIRST,
    OUTCOME_BUDGET,
    OUTCOME_EXHAUSTED,
    OUTCOME_INTERRUPTED,
    OUTCOME_PASSED,
    OUTCOME_REVIEW_FAILED,
    OUTCOME_STOPPED,
    PHASE_PRE_REVIEW,
    PHASE_REVIEW,
    PIPELINE_SESSION_DIR_LEN,
    SCRATCH_SUBDIR,
    SESSION_MODE,
    TASK_NOTE,
    AssignmentState,
    DispatchError,
    ReviewResult,
    _active,
    _lock,
    active_count,
    get_active,
    is_assignment,
    running_for,
    stop,
)
from doclens.web_v2.employee_llm import (
    make_provider,
    preset_or_none,
    pick_review_provider,
    run_turn,
    work_preset_for,
)
from doclens.web_v2.employee_prompts import (
    ASSIGNMENT_RECORD_FILENAME,
    build_brief,
    build_budget_warning,
    build_fix_order,
    build_review_order,
    build_rework_order,
    build_system_extra,
    sum_usage,
    write_assignment_record,
    write_task_note,
)
from doclens.web_v2.employee_tooling import (
    bind_write_boundary,
    build_skill_allowlist_handler,
    build_vision_injection,
    check_internal_skills,
    copy_template,
    internal_load_skill_handler,
    internal_skill_loader,
    resolve_tools,
)
from doclens.web_v2.employee_turns import TurnRunner, review_result_from_input

logger = logging.getLogger(__name__)

# ---- 兼容别名：旧测试/调用方经 employee_runner 访问的下划线私有名（不在跨文件 import 使用）----


# 白盒兼容别名（本文件内部 _loop/prepare_dispatch 也经由这些别名调用，保证 monkeypatch 生效）
_preset_or_none = preset_or_none
_make_provider = make_provider
_work_preset_for = work_preset_for
_pick_review_provider = pick_review_provider
_run_turn = run_turn
_TurnRunner = TurnRunner
_review_result_from_input = review_result_from_input
from doclens.web_v2.employee_prompts import (
    aggregate_turn_log as _aggregate_turn_log,
    assignment_dir,
    format_measures,
    origin_session_id,
    rework_lines_from_measures,
    slugify,
    task_note_path,
    validate_delivery_declaration,
)
from doclens.web_v2.employee_prompts import task_hash as _task_hash
from doclens.web_v2.employee_tooling import tool_catalog
from doclens.web_v2.employee_turns import SubmitDeliveryCatcher, SubmitReviewCatcher
from doclens.web_v2.employee_llm import employee_fallback as _employee_fallback

_SubmitReviewCatcher = SubmitReviewCatcher
_SubmitDeliveryCatcher = SubmitDeliveryCatcher
_internal_load_skill_handler = internal_load_skill_handler



async def _loop(state: AssignmentState, cfg: dict, task: str, first_message: str,
                system_extra: str, pre_review_message: str = "",
                requirements: Optional[list[reqs.Requirement]] = None,
                acceptance_criteria: str = "") -> None:
    """派活主循环（后台 task）：按工作模式分支。

    work_first：工作回合 → 评审回合 → 返工指令，直至结局。
    review_first（ADR-0071）：预检 → （零 issues 且达标则直接结束）修复 → 复审 → 返工…
    """
    from doclens.web_v2.deps import get_agent, get_sessions_store
    from planify.core.llm.trace import LLMTracer
    store = get_sessions_store()
    agent = get_agent()
    runtime = agent.runtime
    workdir = Path(agent.workdir)
    session_id = state.session_id

    work_preset, follows_main = _work_preset_for(cfg)
    if work_preset is None:
        raise DispatchError(
            "员工的工作模型预设不存在" if not follows_main
            else "无法确定主会话模型（active_llm_preset / runtime 配置均不可用）",
            "MODEL_MISSING", 400,
        )
    depth = cfg.get("thinking_depth") or "auto"
    provider = _make_provider(work_preset, depth)
    model = work_preset.get("model_id") or ""

    mode = cfg.get("work_mode") or MODE_WORK_FIRST
    # 审查范围固定 = 工作目录（ADR-0071 修订）；员工配置的 review_scope 本期忽略
    review_scope = workdir.as_posix()
    threshold = int(cfg.get("score_threshold") or 90)
    max_iter = int(cfg.get("max_iterations") or 5)
    budget = int(cfg.get("token_budget") or 0)
    max_rounds = int(cfg.get("max_tool_rounds") or 0)
    review_rounds = int(cfg.get("review_tool_rounds") or 0)
    criteria = cfg.get("review_criteria") or ""
    review_skill = cfg.get("review_skill") or ""
    artifact_dir = state.artifact_dir

    allowed = set(resolve_tools(runtime.tools, cfg.get("tools_allow") or [], cfg.get("tools_deny") or []))
    # 员工需要 load_skill 才能按需加载内部技能；强制加入（白名单由 handler 校验）
    skill_names = set(cfg.get("skills_allow") or [])
    if review_skill:
        skill_names.add(review_skill)
    base_handlers = {k: v for k, v in runtime.tool_handlers.items() if k in allowed}
    # inspect_image 已全局注册（2026-12-21），这里只按产物目录覆盖 handler（见
    # build_vision_injection）。放在 bind_write_boundary 之前——它是只读工具，
    # 不参与写入边界。
    _, vision_handlers = build_vision_injection(allowed, workdir, artifact_dir)
    base_handlers.update(vision_handlers)
    # 写入边界的根（ADR-0134 把「流程顺序」与「能写哪里」解耦）：
    # - workdir_write：全库可写，任何工作模式下边界都是知识库工作目录；
    # - review_first（问题导向写入，ADR-0071）：边界同为知识库工作目录，
    #   「只改 issues 相关位置」是提示词约束，改动面由复审 diff 核实；
    # - 其余：仅本次产物目录。
    if bool(cfg.get("workdir_write")) or mode == MODE_REVIEW_FIRST:
        base_handlers = bind_write_boundary(base_handlers, workdir, workdir)
    else:
        base_handlers = bind_write_boundary(base_handlers, artifact_dir, workdir)
    loader = internal_skill_loader()
    if loader is None:
        raise DispatchError("员工技能目录不存在（预置目录为空）", "SKILL_MISSING", 400)
    base_handlers["load_skill"] = build_skill_allowlist_handler(
        _internal_load_skill_handler(loader, runtime), skill_names,
    )
    base_tools = [t for t in runtime.tools if t.get("name") in allowed]
    if "load_skill" not in allowed:
        base_tools = [t for t in runtime.tools if t.get("name") == "load_skill"] + base_tools
    # 清单只列白名单内的内部技能：用 loader 的 disabled 机制（只影响 descriptions）
    loader.set_disabled(set(loader.skills.keys()) - skill_names)

    interrupt = state.interrupt
    tracer = LLMTracer.create(label="employee", session_key=session_id, workdir=agent.workdir)
    review_provider, review_model, review_preset = _pick_review_provider(
        cfg, depth, provider, model, work_preset)
    runner = _TurnRunner(
        store, session_id, runtime=runtime, workdir=workdir, provider=provider, model=model,
        tools=base_tools, handlers=base_handlers, skills_loader=loader, system_extra=system_extra,
        interrupt=interrupt, tracer=tracer, max_rounds=max_rounds, review_rounds=review_rounds,
        review_provider=review_provider, review_model=review_model, review_skill=review_skill,
        task=task, criteria=criteria, threshold=threshold, artifact_dir=artifact_dir,
        review_scope=review_scope, work_mode=mode,
        tools_allow=cfg.get("tools_allow") or [], tools_deny=cfg.get("tools_deny") or [],
        requirements=requirements,
        work_preset=work_preset, review_preset=review_preset, thinking_depth=depth,
        unconditional_pass=bool(cfg.get("unconditional_pass")),
        acceptance_criteria=acceptance_criteria,
        workdir_write=bool(cfg.get("workdir_write")),
    )

    store.append_event(session_id, KIND_START, {
        "employee_id": state.employee_id, "employee_name": state.employee_name,
        "artifact_dir": artifact_dir.as_posix(), "threshold": threshold,
        "max_iterations": max_iter, "token_budget": budget, "task": task,
        "work_mode": mode, "review_scope": review_scope,
        "origin_scope": state.origin_scope, "request_id": state.request_id,
        "requirements": [r.__dict__ for r in runner.requirements],
        "acceptance_criteria": runner.acceptance_criteria,
        "unconditional_pass": runner.unconditional_pass,
        "workdir_write": runner.workdir_write,
    })
    outcome: str = OUTCOME_INTERRUPTED
    final_score: Optional[int] = None
    last_review: Optional[ReviewResult] = None
    try:
        if mode == MODE_REVIEW_FIRST:
            outcome, final_score = await _loop_review_first(
                state, runner, first_message, pre_review_message, budget,
                max_iter, artifact_dir, review_scope,
            )
        else:
            outcome, final_score = await _loop_work_first(
                state, runner, first_message, budget, max_iter, artifact_dir,
            )
        if (state.stop_requested or interrupt.is_set()) and outcome != OUTCOME_PASSED:
            outcome = OUTCOME_STOPPED
    except asyncio.CancelledError:
        outcome = OUTCOME_STOPPED if (state.stop_requested or interrupt.is_set()) else OUTCOME_INTERRUPTED
        raise
    except DispatchError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception("[employee:%s] assignment crashed: %s", state.employee_name, e)
        outcome = OUTCOME_REVIEW_FAILED
        last_review = ReviewResult(score=None, passed=False, kind="failed", error=str(e))
        store.append_event(session_id, KIND_REVIEW, last_review.to_payload(state.iteration, threshold))
    finally:
        # 循环正常返回时不经过上面的异常分支；免检标记与评审要点要从 state 上取。
        final_review = last_review if last_review is not None else state.last_review
        end_payload = {
            "outcome": outcome, "score": final_score, "iterations": state.iteration,
            "employee_id": state.employee_id, "tokens_spent": runner.spent, "token_budget": budget,
            "unconditional_pass": runner.unconditional_pass,
        }
        if final_review is not None and final_review.unconditional:
            # 免检通过（ADR-0134）：结局 passed 不蕴含分数过阈值，结束条带标记与评审要点，
            # 让结局卡与编排者能分辨「这是免检通过」而非「达阈值」。
            end_payload["unconditional"] = True
            end_payload["review_issues"] = list(final_review.issues)
            end_payload["review_summary"] = final_review.summary
        store.append_event(session_id, KIND_END, end_payload)
        # 派活留档（实验数据）：结局落定后写产物目录，失败不影响结局。
        write_assignment_record(
            artifact_dir, session_id=session_id,
            employee={"id": state.employee_id, "name": state.employee_name},
            task=task, work_mode=mode,
            outcome=outcome, score=final_score, iterations=state.iteration,
            tokens_spent=runner.spent, token_budget=budget, threshold=threshold,
            max_iterations=max_iter, turn_log=runner.turn_log,
            requirements=[r.__dict__ for r in runner.requirements],
            declared=runner.declared,
        )
        with _lock:
            _active.pop(session_id, None)
        try:
            unregister_interrupt(session_id, interrupt)
        except Exception:  # noqa: BLE001
            pass
        logger.info("[employee:%s] assignment %s ended: %s score=%s tokens=%s/%s",
                    state.employee_name, session_id, outcome, final_score, runner.spent, budget)

async def _loop_work_first(state, runner: TurnRunner, first_message: str, budget: int,
                           max_iter: int, artifact_dir: Path) -> tuple[str, Optional[int]]:
    """先做后评：工作 → 评审 → 返工，直至结局。"""
    store, session_id, threshold = runner.store, runner.session_id, runner.threshold
    last_review: Optional[ReviewResult] = None
    outcome: str = OUTCOME_EXHAUSTED
    for i in range(1, max_iter + 1):
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        state.iteration = i
        # ---- 工作回合 ----
        if i == 1:
            message = first_message
            ensure = False
        else:
            assert last_review is not None
            message = build_rework_order(last_review, threshold, artifact_dir)
            if budget and runner.spent * 5 >= budget * 4:
                message = build_budget_warning(runner.spent, budget) + message
            ensure = True
        round_outcome, _emitter = await runner.work(message, ensure=ensure)
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        if round_outcome.error:
            last_review = ReviewResult(score=None, passed=False, kind="failed",
                                       error=f"工作回合失败：{round_outcome.error}")
            store.append_event(session_id, KIND_REVIEW, last_review.to_payload(i, threshold))
            outcome = OUTCOME_REVIEW_FAILED
            break
        if budget and runner.spent >= budget:
            outcome = OUTCOME_BUDGET
            break
        # ---- 评审回合 ----
        last_review = await runner.review(PHASE_REVIEW)
        state.last_review = last_review
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        store.append_event(session_id, KIND_REVIEW, last_review.to_payload(i, threshold))
        if last_review.kind == "failed":
            outcome = OUTCOME_REVIEW_FAILED
            break
        if last_review.unconditional:
            # 免检通过（ADR-0134）：评审正常提交即达标，不比阈值、不返工。
            return OUTCOME_PASSED, last_review.score
        if last_review.score is not None and last_review.score >= threshold:
            return OUTCOME_PASSED, last_review.score
        if budget and runner.spent >= budget:
            outcome = OUTCOME_BUDGET
            break
    return outcome, last_review.score if last_review is not None else None

async def _loop_review_first(state, runner: TurnRunner, first_message: str,
                             pre_review_message: str, budget: int, max_iter: int,
                             artifact_dir: Path, review_scope: str) -> tuple[str, Optional[int]]:
    """先评后做（ADR-0071）：预检 → 修复 → 复审 → 返工…。

    预检指令在 dispatch 已落库（紧跟首条派活说明、中间不跑模型），故预检回合
    直接以 ``pre_review_message`` 为 message 跑，不重复 ensure。
    """
    store, session_id, threshold = runner.store, runner.session_id, runner.threshold
    last_review: Optional[ReviewResult] = None
    # ---- 预检（第 0 步，不计迭代；预检指令已由 dispatch 落库，不重复 ensure）----
    pre = await runner.review(PHASE_PRE_REVIEW, ensure=False)
    if runner.interrupt.is_set():
        return OUTCOME_STOPPED, None
    state.last_review = pre
    store.append_event(session_id, KIND_REVIEW, pre.to_payload(0, threshold))
    if pre.kind == "failed":
        return OUTCOME_REVIEW_FAILED, None
    # 无问题即达标：零 issues 且分数 ≥ 阈值 → 直接结束，不修复不复审
    if not pre.issues and pre.score is not None and pre.score >= threshold:
        return OUTCOME_PASSED, pre.score
    if budget and runner.spent >= budget:
        return OUTCOME_BUDGET, None
    last_review = pre
    outcome: str = OUTCOME_EXHAUSTED
    for i in range(1, max_iter + 1):
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        state.iteration = i
        # ---- 修复回合（首轮 = fix-order，后续 = rework-order）----
        if i == 1:
            message = build_fix_order(pre, artifact_dir)
        else:
            assert last_review is not None
            message = build_rework_order(last_review, threshold, artifact_dir)
            if budget and runner.spent * 5 >= budget * 4:
                message = build_budget_warning(runner.spent, budget) + message
        round_outcome, _emitter = await runner.work(message, ensure=True)
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        if round_outcome.error:
            last_review = ReviewResult(score=None, passed=False, kind="failed",
                                       error=f"修复回合失败：{round_outcome.error}")
            store.append_event(session_id, KIND_REVIEW, last_review.to_payload(i, threshold))
            outcome = OUTCOME_REVIEW_FAILED
            break
        if budget and runner.spent >= budget:
            outcome = OUTCOME_BUDGET
            break
        # ---- 复审 ----
        last_review = await runner.review(PHASE_REVIEW)
        state.last_review = last_review
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        store.append_event(session_id, KIND_REVIEW, last_review.to_payload(i, threshold))
        if last_review.kind == "failed":
            outcome = OUTCOME_REVIEW_FAILED
            break
        if last_review.score is not None and last_review.score >= threshold:
            return OUTCOME_PASSED, last_review.score
        if budget and runner.spent >= budget:
            outcome = OUTCOME_BUDGET
            break
    return outcome, last_review.score if last_review is not None else None


def _new_session(employee: dict, task: str) -> str:
    """建派活会话（type=chat，mode=employee，标题 = 员工名 · 任务前 20 字）。"""
    from doclens.web_v2.deps import get_sessions_store
    from doclens.web_v2.sessions_store import SessionSummary, SessionType

    store = get_sessions_store()
    now = datetime.now(timezone.utc)
    more = "…" if len(task) > 20 else ""
    session_id = store.new_session_id()
    store.create(SessionSummary(
        id=session_id, type=SessionType.CHAT,
        title=f"{employee['name']} · {task[:20]}{more}", preview=task[:120], mode=SESSION_MODE,
        created_at=now, updated_at=now,
    ))
    return session_id

def prepare_dispatch(employee: dict, task: str, origin_scope: str, request_id: str,
                     requirements: Any = None, acceptance_criteria: str = "") -> dict:
    """worker 线程预处理：校验要求、预留员工、建目录与会话，不创建 asyncio task。

    ``requirements``（ADR-0133）：编排者提取并经用户确认的可数要求，**必填**——
    空数组表示「用户确认无可数要求」，``None`` / 缺失与结构不合法一律
    ``REQUIREMENTS_INVALID``（400），不建目录、不建会话。宿主不解析 task 文本。

    ``acceptance_criteria``（ADR-0134）：编排者提、经用户确认的本次验收标准，可选；
    原样带进评审指令，与员工固有的评审标准并列。宿主不解析、不校验内容。
    """
    from doclens.web_v2.chat_interrupt import register_interrupt_hook
    from doclens.web_v2.deps import get_agent, get_sessions_store

    task = (task or "").strip()
    acceptance_criteria = (acceptance_criteria or "").strip()
    if not task:
        raise DispatchError("任务不能为空", "EMPTY_TASK", 400)
    mode = employee.get("work_mode") or MODE_WORK_FIRST
    validated: list[reqs.Requirement] = []
    if mode == MODE_WORK_FIRST:
        try:
            validated = reqs.validate_requirements(requirements)
        except reqs.RequirementValueError as e:
            raise DispatchError(f"可数要求不合法：{e}", "REQUIREMENTS_INVALID", 400) from None
    with _lock:
        busy = next((st for st in _active.values() if st.employee_id == employee["id"]), None)
        if busy is not None:
            raise DispatchError(f"员工「{employee['name']}」有进行中的派活", "EMPLOYEE_BUSY", 409)
        reserved = AssignmentState(
            session_id=f"reserved-{employee['id']}", employee_id=employee["id"],
            employee_name=employee["name"], artifact_dir=Path(), started_at="",
            origin_scope=origin_scope, request_id=request_id,
        )
        _active[reserved.session_id] = reserved
    session_id = ""
    try:
        if work_preset_for(employee)[0] is None:
            raise DispatchError(
                "工作模型预设不存在，请先在员工设置里改配（留空 = 跟随主会话模型）",
                "MODEL_MISSING", 400,
            )
        if not employee.get("review_skill"):
            raise DispatchError("未配置评审技能", "SKILL_MISSING", 400)
        loader = internal_skill_loader()
        if loader is None:
            raise DispatchError("员工技能目录不存在（预置目录为空）", "SKILL_MISSING", 400)

        agent = get_agent()
        workdir = Path(agent.workdir)
        # 传 runtime：校验技能点名的工具是否真在运行时注册（避免员工误判不可用）
        check_internal_skills(employee, loader, runtime=agent.runtime)
        mode = employee.get("work_mode") or MODE_WORK_FIRST
        review_scope = workdir.as_posix()
        artifact_dir = assignment_dir(workdir, employee["artifact_root"], task,
                                      employee_name=str(employee.get("name") or ""),
                                      request_id=request_id, origin_scope=origin_scope)
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / SCRATCH_SUBDIR).mkdir(exist_ok=True)
        # 目录名是任务哈希：任务原文落 _task.md，人打开目录能看到这次要做什么
        write_task_note(artifact_dir, task=task, employee=employee,
                        request_id=request_id, origin_scope=origin_scope)
        has_template = False
        if mode != MODE_REVIEW_FIRST:
            try:
                has_template, _ = copy_template(employee.get("template_path"), artifact_dir, workdir)
            except DispatchError:
                shutil.rmtree(artifact_dir, ignore_errors=True)
                raise

        session_id = _new_session(employee, task)
        workdir_write = bool(employee.get("workdir_write"))
        system_extra = build_system_extra(
            employee.get("prompt") or "", workdir, artifact_dir, employee.get("skills_allow") or [],
            mode=mode, review_scope=review_scope, requirements=validated,
            skill_tools_available=employee.get("_skill_tools_available"),
            workdir_write=workdir_write,
        )
        brief = build_brief(
            task, artifact_dir, has_template, int(employee.get("score_threshold") or 90),
            employee.get("review_criteria") or "", int(employee.get("max_iterations") or 5),
            mode=mode, review_scope=review_scope, is_git_repo=(workdir / ".git").exists(),
            workdir_write=workdir_write,
            unconditional_pass=bool(employee.get("unconditional_pass")),
            acceptance_criteria=acceptance_criteria,
        )
        store = get_sessions_store()
        store.ensure_message_user(session_id, brief)
        store.append_event(session_id, KIND_START, {
            "employee_id": employee["id"], "employee_name": employee["name"],
            "artifact_dir": artifact_dir.as_posix(), "task": task,
            "work_mode": mode, "review_scope": review_scope,
            "origin_scope": origin_scope, "request_id": request_id,
            "requirements": [r.__dict__ for r in validated],
            "acceptance_criteria": acceptance_criteria,
            "unconditional_pass": bool(employee.get("unconditional_pass")),
            "workdir_write": workdir_write,
        })
        pre_review_message = ""
        if mode == MODE_REVIEW_FIRST:
            pre_review_message = build_review_order(
                employee.get("review_skill") or "", artifact_dir, task,
                employee.get("review_criteria") or "", int(employee.get("score_threshold") or 90),
                int(employee.get("review_tool_rounds") or 0),
                phase=PHASE_PRE_REVIEW, review_scope=review_scope,
            )
            store.ensure_message_user(session_id, pre_review_message)

        state = AssignmentState(
            session_id=session_id, employee_id=employee["id"], employee_name=employee["name"],
            artifact_dir=artifact_dir, started_at=datetime.now(timezone.utc).isoformat(),
            interrupt=register_interrupt(session_id), origin_scope=origin_scope, request_id=request_id,
        )
        register_interrupt_hook(session_id, kill_shells_hook(session_id))
        with _lock:
            _active.pop(reserved.session_id, None)
            _active[session_id] = state
        cfg = {k: (list(v) if isinstance(v, list) else v) for k, v in employee.items()}
        return {"state": state, "cfg": cfg, "task": task, "brief": brief,
                "system_extra": system_extra, "pre_review_message": pre_review_message,
                "requirements": validated, "acceptance_criteria": acceptance_criteria}
    except Exception:
        with _lock:
            _active.pop(reserved.session_id, None)
            if session_id:
                _active.pop(session_id, None)
        raise

def start_prepared_dispatch(prepared: dict) -> dict:
    """在调用方事件循环创建并登记后台 task，立即返回受理结果。"""
    state: AssignmentState = prepared["state"]
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError as e:
        with _lock:
            _active.pop(state.session_id, None)
        raise DispatchError("派活需要在事件循环上启动", "NO_LOOP", 500) from e
    task_obj = loop.create_task(_loop(
        state, prepared["cfg"], prepared["task"], prepared["brief"],
        prepared["system_extra"], prepared["pre_review_message"],
        requirements=prepared.get("requirements"),
        acceptance_criteria=prepared.get("acceptance_criteria") or "",
    ))
    if not try_register(state.session_id, task_obj):
        task_obj.cancel()
        with _lock:
            _active.pop(state.session_id, None)
        raise DispatchError("会话登记失败，请重试", "REGISTER_FAILED", 409)
    return {"session_id": state.session_id, "artifact_dir": state.artifact_dir.as_posix()}

def dispatch(employee: dict, task: str, *, origin_scope: str = "", request_id: str = "",
             requirements: Any = None, acceptance_criteria: str = "") -> dict:
    """兼容入口：同步预处理 + 当前事件循环启动。``requirements`` 必填（ADR-0133）；
    ``acceptance_criteria`` 可选（ADR-0134，编排者提、用户确认的本次验收标准）。"""
    return start_prepared_dispatch(
        prepare_dispatch(employee, task, origin_scope, request_id, requirements=requirements,
                         acceptance_criteria=acceptance_criteria),
    )

def mark_interrupted_on_startup() -> int:
    """启动时补记：库里有 start 无 end 的派活 → 追加 interrupted 结局。返回补记条数。"""
    from doclens.web_v2.deps import get_sessions_store

    store = get_sessions_store()
    n = 0
    try:
        for sid in store.sessions_with_open_event(KIND_START, KIND_END):
            start = store.get_events(sid, KIND_START)
            emp_id = None
            if start:
                try:
                    emp_id = json.loads(start[0].payload).get("employee_id")
                except (json.JSONDecodeError, TypeError):
                    pass
            store.append_event(sid, KIND_END, {"outcome": OUTCOME_INTERRUPTED, "score": None,
                                               "iterations": 0, "employee_id": emp_id})
            n += 1
    except Exception as e:  # noqa: BLE001
        logger.warning("mark interrupted assignments failed: %s", e)
    return n

# ---- 原模块级常量 / 函数的全量兼容再导出（含私有常量别名，仅供旧代码/测试兼容）----
from doclens.web_v2 import employee_common as _ec  # noqa: E402
from doclens.web_v2 import employee_prompts as _ep  # noqa: E402
from doclens.web_v2 import employee_tooling as _et  # noqa: E402
from doclens.web_v2.employee_llm import active_preset as _active_preset  # noqa: E402
from doclens.web_v2.employee_llm import loaded_skill_marker as _loaded_skill_marker  # noqa: E402

DELIVERY_TOOL_SCHEMA = _ec.DELIVERY_TOOL_SCHEMA
FIX_TAG = _ec.FIX_TAG
KB_TOOL_NAMES = _ec.KB_TOOL_NAMES
KNOWN_BUILTIN_TOOLS = _ec.KNOWN_BUILTIN_TOOLS
OUTCOMES = _ec.OUTCOMES
PIPELINE_ARTIFACT_ROOT = _ec.PIPELINE_ARTIFACT_ROOT
PRE_REVIEW_TAG = _ec.PRE_REVIEW_TAG
REWORK_TAG = _ec.REWORK_TAG
SHELL_TOOLS = _ec.SHELL_TOOLS
REVIEW_ORDER_TAG = _ep.REVIEW_ORDER_TAG
REVIEW_TOOL_SCHEMA = _ep.REVIEW_TOOL_SCHEMA
build_figure_rules = _ep.build_figure_rules
is_writing_tool = _et.is_writing_tool
shell_write_targets = _et.shell_write_targets
active_preset = _active_preset
kill_shells_hook = _ec.kill_shells_hook
_check_internal_skills = check_internal_skills
_copy_template = copy_template
_extract_paths = _et.extract_paths
_inside = _et.inside
_skill_referenced_tools = _et.skill_referenced_tools
_kill_shells_hook = kill_shells_hook
_PATH_IN_CMD = _et._PATH_IN_CMD
_WRITE_SIGNAL = _et._WRITE_SIGNAL
_SLUG_MAX = _ep._SLUG_MAX
_REQUEST_ID_DIR_MAXLEN = _ep._REQUEST_ID_DIR_MAXLEN
_SKILL_TOOL_REF = _et._SKILL_TOOL_REF
