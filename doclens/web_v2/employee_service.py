"""数字员工协作应用服务（ADR-0067）。

主会话内置工具、HTTP API 与对外 MCP 共用此处的语义。派活执行仍由
``employee_runner`` 负责；本模块只负责能力摘要、来源作用域、幂等、状态查询、
有界等待与来源会话的派活生命周期。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from typing import Any, Optional

from doclens.web_v2 import employee_runner as runner
from doclens.web_v2 import employees_store
from doclens.web_v2.sessions_store import SessionType

logger = logging.getLogger(__name__)

ORCHESTRATOR_SKILL = "employee-orchestrator"
MAX_WAIT_SECONDS = 60.0
#: 验收标准的长度上限（ADR-0134）——它原样进评审指令，无上限会让一条派活撑爆评审回合的上下文。
MAX_ACCEPTANCE_CRITERIA_CHARS = 4000
_REQUEST_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
# 同一 ASGI loop 内并发工具可能交错 await；每请求键一把锁，锁内复查持久事件。
_dispatch_locks: dict[tuple[str, str], asyncio.Lock] = {}
_dispatch_locks_guard = threading.Lock()


def _validate_employee(emp: Optional[dict]) -> dict:
    if emp is None:
        raise runner.DispatchError("员工不存在", "NOT_FOUND", 404)
    if emp.get("model_missing") or emp.get("review_model_missing"):
        raise runner.DispatchError("员工模型预设缺失", "MODEL_MISSING", 400)
    if emp.get("skills_missing"):
        raise runner.DispatchError(
            f"内部技能不存在：{', '.join(emp['skills_missing'])}（预置目录 skills/ 中未找到）", "SKILL_MISSING", 400,
        )
    return emp


def _request_key(request_id: str) -> str:
    key = (request_id or "").strip()
    if not _REQUEST_KEY_RE.fullmatch(key):
        raise runner.DispatchError(
            "request_id 须为 1–128 位字母、数字、点、下划线、冒号或连字符，且以字母或数字开头",
            "INVALID_REQUEST_ID", 400,
        )
    return key


def _payload(item) -> dict:
    try:
        value = json.loads(item.payload)
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def list_employees() -> dict:
    """只返回编排选人所需的能力摘要，不泄露提示词、评审方法与授权细节。"""
    loader = runner.internal_skill_loader()
    descriptions = {
        name: str(((info or {}).get("meta") or {}).get("description", "") or "").strip()
        for name, info in ((getattr(loader, "skills", {}) or {}).items())
    }
    employees = []
    for emp in employees_store.list_employees():
        missing = list(emp.get("skills_missing") or [])
        employees.append({
            "id": emp["id"], "name": emp["name"],
            "description": emp.get("description") or "",
            "work_mode": emp.get("work_mode") or runner.MODE_WORK_FIRST,
            "skills": [
                {"name": name, "description": descriptions.get(name, "")}
                for name in emp.get("skills_allow") or []
            ],
            "available": not (emp.get("model_missing") or emp.get("review_model_missing") or missing),
            "configuration_error": (
                "模型预设缺失" if emp.get("model_missing") or emp.get("review_model_missing")
                else f"内部技能缺失：{', '.join(missing)}" if missing else ""
            ),
            "running": bool(runner.running_for(emp["id"])),
            # ADR-0134：免检通过（结局 passed 不代表过阈值，收尾须如实转述）、全库可写。
            # 编排者派活**前**就要知道——不能等 get_assignment 返回才发现这单没有门槛。
            "unconditional_pass": bool(emp.get("unconditional_pass")),
            "workdir_write": bool(emp.get("workdir_write")),
        })
    return {"employees": employees}


def find_assignment(scope: str, request_id: str) -> Optional[dict]:
    """按来源作用域 + 请求键寻找既有派活（持久事件为真相源）。"""
    from doclens.web_v2.deps import get_sessions_store

    store = get_sessions_store()
    sid = store.find_event_by_payload(
        runner.KIND_START, {"origin_scope": scope, "request_id": request_id},
    )
    return get_assignment(sid) if sid is not None else None


async def dispatch_employee(
    employee_id: str, task: str, *, request_id: str, origin_scope: str,
    requirements: Any = None, acceptance_criteria: str = "",
) -> dict:
    """在调用方事件循环上异步受理；同步预处理不阻塞 ASGI loop。

    ``requirements``：编排者提取并经用户确认的可数要求（ADR-0133，必填；无可数要求
    传 ``[]``）。结构校验在 ``runner.prepare_dispatch`` 内完成，不合法抛
    ``REQUIREMENTS_INVALID``——不建目录、不建会话。

    ``acceptance_criteria``（ADR-0134）：编排者提、经用户确认的本次验收标准，可选；
    原样带进评审指令，与员工固有的评审标准并列。宿主不解析。
    """
    key = _request_key(request_id)
    if not origin_scope:
        raise runner.DispatchError("缺少派活来源作用域", "ORIGIN_REQUIRED", 400)
    if requirements is None:
        raise runner.DispatchError(
            "缺少可数要求：派活须经编排技能提取并与用户确认后传入 requirements（无可数要求传 []）",
            "REQUIREMENTS_INVALID", 400,
        )
    ac = str(acceptance_criteria or "").strip()
    if len(ac) > MAX_ACCEPTANCE_CRITERIA_CHARS:
        raise runner.DispatchError(
            f"验收标准过长（上限 {MAX_ACCEPTANCE_CRITERIA_CHARS} 字符）", "ACCEPTANCE_CRITERIA_TOO_LONG", 400,
        )
    with _dispatch_locks_guard:
        lock = _dispatch_locks.setdefault((origin_scope, key), asyncio.Lock())
    async with lock:
        existing = await asyncio.to_thread(find_assignment, origin_scope, key)
        if existing is not None:
            return {**existing, "idempotent": True}
        emp = await asyncio.to_thread(employees_store.get_employee, employee_id)
        _validate_employee(emp)
        # 预处理在 worker 线程；只有 runner.dispatch 的 task 创建回到调用方 loop。
        prepared = await asyncio.to_thread(
            runner.prepare_dispatch, emp, task, origin_scope, key, requirements=requirements,
            acceptance_criteria=ac,
        )
        result = runner.start_prepared_dispatch(prepared)
        return {
            "assignment_id": result["session_id"], "session_id": result["session_id"],
            "employee_id": emp["id"], "employee_name": emp["name"],
            "artifact_dir": result["artifact_dir"], "status": "running", "outcome": None,
            "qualified": False, "request_id": key, "origin_scope": origin_scope,
        }


def get_assignment(assignment_id: str) -> dict:
    from doclens.web_v2.deps import get_sessions_store

    store = get_sessions_store()
    summary = store.get(assignment_id)
    if summary is None or summary.mode != runner.SESSION_MODE:
        raise runner.DispatchError("派活不存在", "ASSIGNMENT_NOT_FOUND", 404)
    starts = store.get_events(assignment_id, runner.KIND_START)
    ends = store.get_events(assignment_id, runner.KIND_END)
    reviews = store.get_events(assignment_id, runner.KIND_REVIEW)
    declarations = store.get_events(assignment_id, runner.KIND_DELIVERY)
    start = _payload(starts[0]) if starts else {}
    if not start:
        raise runner.DispatchError("派活尚未完成受理", "ASSIGNMENT_PENDING", 409)
    end = _payload(ends[-1]) if ends else {}
    latest_review = _payload(reviews[-1]) if reviews else None
    declaration = _payload(declarations[-1]) if declarations else None
    active = runner.get_active(assignment_id)
    outcome = end.get("outcome")
    status = "completed" if outcome == runner.OUTCOME_PASSED else "running"
    if outcome and outcome != runner.OUTCOME_PASSED:
        status = "stopped" if outcome == runner.OUTCOME_STOPPED else "failed"
    deliverables = list((declaration or {}).get("deliverables") or [])
    delivery_summary = (declaration or {}).get("summary", "")
    if not delivery_summary:
        # 未申报不失败：给编排者最后的员工说明作线索，但仍明确 declared=false。
        for item in reversed(store.get_detail(assignment_id)):
            if item.kind == "message_ai":
                try:
                    content = _payload(item).get("content", "")
                except (AttributeError, TypeError):
                    content = ""
                if content:
                    delivery_summary = str(content)[:2000]
                    break
    return {
        "assignment_id": assignment_id, "session_id": assignment_id,
        "employee_id": start.get("employee_id") or end.get("employee_id"),
        "employee_name": start.get("employee_name", ""),
        "status": status, "outcome": outcome,
        "qualified": outcome == runner.OUTCOME_PASSED,
        "iteration": active.iteration if active else end.get("iterations", 0),
        "started_at": active.started_at if active else (
            starts[0].created_at.isoformat() if starts and starts[0].created_at else None),
        "finished_at": ends[-1].created_at.isoformat() if ends and ends[-1].created_at else None,
        "artifact_dir": start.get("artifact_dir", ""),
        "work_mode": start.get("work_mode", runner.MODE_WORK_FIRST),
        "workdir_write": bool(start.get("workdir_write")),
        "unconditional_pass": bool(start.get("unconditional_pass")),
        "acceptance_criteria": start.get("acceptance_criteria") or "",
        "request_id": start.get("request_id"), "origin_scope": start.get("origin_scope"),
        "score": end.get("score"), "latest_review": latest_review,
        "unconditional": bool(end.get("unconditional")),
        "review_issues": list(end.get("review_issues") or []),
        "review_summary": end.get("review_summary") or "",
        "delivery_summary": delivery_summary,
        "deliverables": deliverables,
        "modified_files": list((declaration or {}).get("modified_files") or []),
        "delivery_verified": bool((declaration or {}).get("verified")),
        "delivery_declared": declaration is not None,
        "tokens_spent": end.get("tokens_spent", 0), "token_budget": end.get("token_budget", 0),
        "unqualified_delivery": bool(outcome and outcome != runner.OUTCOME_PASSED and deliverables),
    }


async def wait_assignment(assignment_id: str, timeout_seconds: float = 30.0) -> dict:
    try:
        timeout = float(timeout_seconds)
    except (TypeError, ValueError):
        raise runner.DispatchError("timeout_seconds 必须是数字", "INVALID_TIMEOUT", 400)
    if timeout < 0 or timeout > MAX_WAIT_SECONDS:
        raise runner.DispatchError(
            f"timeout_seconds 须在 0–{MAX_WAIT_SECONDS:g} 之间", "INVALID_TIMEOUT", 400,
        )
    # 先确认 ID 合法；timeout=0 是纯查询。
    current = await asyncio.to_thread(get_assignment, assignment_id)
    if current["status"] != "running" or timeout == 0:
        return current
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return await asyncio.to_thread(get_assignment, assignment_id)
        await asyncio.sleep(min(0.25, remaining))
        current = await asyncio.to_thread(get_assignment, assignment_id)
        if current["status"] != "running":
            return current


def stop_assignment(assignment_id: str) -> dict:
    current = get_assignment(assignment_id)
    if current["status"] != "running":
        return {"stopped": False, "assignment": current}
    runner.stop(assignment_id)
    return {"stopped": True, "assignment_id": assignment_id}


def running_for_origin(origin_scope: str) -> list[dict]:
    """某主会话发起且尚未结束的派活（含 runner 正在收尾的窗口）。"""
    from doclens.web_v2.deps import get_sessions_store

    store = get_sessions_store()
    out = []
    for sid in store.sessions_with_open_event(runner.KIND_START, runner.KIND_END):
        start = store.get_events(sid, runner.KIND_START)
        if start and _payload(start[0]).get("origin_scope") == f"session:{origin_scope}":
            out.append(get_assignment(sid))
    return out


def stop_for_origin(origin_scope: str) -> list[str]:
    """级联停止某主会话发起的、仍在运行的派活。

    **只在用户显式动作时调用**：用户停止主会话（扩展的 stop_hook）、用户删除主会话
    （sessions API）。编排回合自然结束**不走这里**——见 :func:`finish_origin`。
    """
    stopped = []
    for assignment in running_for_origin(origin_scope):
        runner.stop(assignment["assignment_id"])
        stopped.append(assignment["assignment_id"])
    return stopped


def finish_origin(origin_scope: str) -> list[dict]:
    """编排回合自然结束时的收尾：**不停止**，返回仍在运行的派活供调用方提示。

    2026-12-11 修订（原为级联停止）：长任务（万字报告、多轮评审）动辄几十分钟，
    编排回合不可能一直占着轮询；原语义迫使编排者在「无限轮询烧 token」与
    「结束回合即杀任务」之间二选一——真机上 5 张图已画完、正文未写的派活被
    回合结束钩子杀掉。现在回合结束**让派活后台继续**，用户下次回来问一句即可
    经 ``prepare`` 注入的待接续清单接上。用户主动停止 / 删除主会话仍级联停止
    （:func:`stop_for_origin`），安全语义不变。
    """
    return running_for_origin(origin_scope)


def _origin_ref(start: dict) -> Optional[tuple[str, str]]:
    """派活来源会话引用：origin_scope="session:<id>" → (id, request_id)。

    非主会话来源（http:<emp_id> / mcp:<client_scope>）无来源会话可跳，返回 None。
    归属关系以持久 start 事件为真相源，不引入 parent_id 列（ADR-0068）。
    """
    scope = str(start.get("origin_scope") or "")
    if not scope.startswith("session:"):
        return None
    sid = scope[len("session:"):]
    if not sid:
        return None
    return sid, str(start.get("request_id") or "")


def _assignment_fact(fact: dict) -> dict:
    """open_event_payloads_for 的 {start,end} → 列表/详情共用的投影字段。"""
    start = fact.get("start") or {}
    end = fact.get("end") or {}
    out: dict[str, Any] = {"assignment": (
        {"outcome": end.get("outcome"), "score": end.get("score"),
         "iterations": end.get("iterations", 0),
         # ADR-0134：免检通过的 passed 不代表分数过阈值，历史徽标须能分辨
         "unconditional": bool(end.get("unconditional"))}
        if end else {"outcome": None, "score": None, "iterations": 0, "unconditional": False}
    )}
    origin = _origin_ref(start)
    if origin:
        sid, request_id = origin
        out["origin_session_id"] = sid
        out["origin_request_id"] = request_id
    return out


def enrich_session_list(items: list, store) -> dict[str, dict]:
    """会话列表的员工投影（ADR-0067/0068）；返回 ``session_id → 附加字段``。

    两个方向：
    - 派活会话 → assignment 结局 + origin_session_id/origin_request_id（面包屑跳回）；
    - 主会话 → assignments[] 摘要 + origin_title（派活侧来源标题），历史列表
      据此把派活折叠为主会话下的子行；加星派活会话仍平铺（逃生门）。

    只按本页实际返回的 items 取事件（open_event_payloads_for 批量单查询），
    不做跨页补挂——父会话不在本页时派活会话保持平铺，不丢记录。
    """
    facts = store.open_event_payloads_for(
        [s.id for s in items if s.mode == runner.SESSION_MODE],
        runner.KIND_START, runner.KIND_END,
    )
    enriched: dict[str, dict] = {}
    children: dict[str, list[dict]] = {}
    titles: dict[str, str] = {}
    for summary in items:
        if summary.type == SessionType.CHAT:
            titles[summary.id] = summary.title
        fact = facts.get(summary.id)
        if not fact:
            continue
        fields = _assignment_fact(fact)
        enriched[summary.id] = fields
        # 加星派活会话不平铺收起（用户显式标记 = 独立入口），但归属字段照给
        origin_id = fields.get("origin_session_id")
        if origin_id and not getattr(summary, "starred", False):
            children.setdefault(origin_id, []).append({
                "id": summary.id, "title": summary.title, **fields["assignment"],
            })
    for origin_id, rows in children.items():
        # 主会话须在本页；否则子行无处挂载，派活会话维持平铺
        if origin_id not in titles:
            continue
        enriched.setdefault(origin_id, {})["assignments"] = rows
    # 来源标题批量补：只在派活会话条目的 origin 命中本页时可见；跨页/已删除
    # 由前端 detail 接口补（origin_title=None → 「来源已删除」）
    for sid, fields in enriched.items():
        origin_id = fields.get("origin_session_id")
        if origin_id and origin_id in titles:
            fields["origin_title"] = titles[origin_id]
    # 编排类会话标注（ADR-0138 历史筛选）：派活会话、自动编排运行会话、
    # 发起过派活或加载过编排技能的主会话。必须在 children/titles 之后算——
    # 「主会话发起了派活」看的就是上面挂上的 assignments。
    chat_items = [s for s in items if s.type == SessionType.CHAT]
    chat_ids = [s.id for s in chat_items]
    try:
        auto_ids = store.automation_run_session_ids(chat_ids)
    except Exception:  # noqa: BLE001 — 老库/测试桩无此方法时不阻断列表
        auto_ids = set()
    try:
        skill_ids = store.skill_context_session_ids(chat_ids, {ORCHESTRATOR_SKILL})
    except Exception:  # noqa: BLE001
        skill_ids = set()
    for summary in chat_items:
        fields = enriched.setdefault(summary.id, {})
        fields["orchestration"] = bool(
            summary.mode == runner.SESSION_MODE
            or summary.id in auto_ids
            or summary.id in skill_ids
            or "assignment" in fields
            or "origin_session_id" in fields
            or "assignments" in fields
        )
    return enriched


def enrich_session_detail(summary, store) -> dict:
    """会话详情的员工投影：派活会话补归属与来源标题（含跨页/已删除判定）。

    与列表投影共用 _assignment_fact，但标题单独 store.get 一次——详情接口
    每会话一次，不存在 N+1；来源不存在时 origin_title=None，前端显示
    「来源已删除」并禁用跳转（删除主会话不级联删派活会话，ADR-0068）。
    """
    fact = store.open_event_payloads_for(
        [summary.id] if summary.mode == runner.SESSION_MODE else [],
        runner.KIND_START, runner.KIND_END,
    ).get(summary.id)
    if not fact:
        return {}
    fields = _assignment_fact(fact)
    origin_id = fields.get("origin_session_id")
    if origin_id:
        origin = store.get(origin_id)
        fields["origin_title"] = origin.title if origin is not None else None
    return fields


def orchestration_active(history: list[dict], slash_skill: str = "") -> bool:
    """从本轮斜杠身份或持久化回放历史恢复工具激活，不依赖易失内存。"""
    if slash_skill == ORCHESTRATOR_SKILL:
        return True
    needle = f'name="{ORCHESTRATOR_SKILL}"'
    for message in history:
        content = message.get("content")
        if isinstance(content, str) and (
            needle in content or f'<slash-skill-hint name="{ORCHESTRATOR_SKILL}">' in content
        ):
            return True
    return False
