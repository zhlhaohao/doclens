"""主会话的数字员工协作工具（ADR-0067）。

工具定义在宿主侧；仅 ``api/chat`` 在编排技能激活的主会话注入，绝不放进共享
runtime，因此员工、子代理与团队 Bot 无法递归派活。
"""
from __future__ import annotations

import json
from typing import Any, Callable

from doclens.web_v2 import employee_runner
from doclens.web_v2 import employee_service


def tool_definitions() -> list[dict]:
    return [
        {
            "name": "list_employees",
            "description": (
                "列出可用数字员工的能力摘要（描述、工作模式、工作技能与可用状态），用于选择合适员工。"
                "unconditional_pass=true 的员工是免检通过：结局 passed 不代表分数过阈值，收尾时须把分数与问题如实转述、不称「达标」。"
                "workdir_write=true 的员工可写整个知识库。"
            ),
            "input_schema": {"type": "object", "properties": {}},
        },
        {
            "name": "dispatch_employee",
            "description": (
                "异步派活给一个数字员工，立即返回 assignment_id。每次派活对应独立员工会话。"
                "同一来源会话中 request_id 是幂等键；真正重做须换新键。"
                "requirements 必填：你从用户原话提取并经 ask_user_question 确认的可数要求"
                "（字数 / 章节 / 检索量 / 图数）；无可数要求传 []。宿主按它确定性度量，"
                "不再解析 task 文本——确认什么就度量什么。"
                "acceptance_criteria 可选：本次派活的验收标准（做到什么算好，2–5 条），"
                "写进派活卡与用户一并确认后传入；宿主原样带给评审，与员工固有评审标准并列。"
            ),
            "input_schema": {"type": "object", "properties": {
                "employee_id": {"type": "string"},
                "task": {"type": "string", "description": "完整任务、输入材料、预期交付物及质量要求"},
                "request_id": {"type": "string", "description": "稳定且唯一的逻辑步骤键，如 research-1"},
                "requirements": {
                    "type": "array",
                    "description": "已与用户确认的可数要求清单；[] = 无可数要求",
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": ["length", "sections", "sources", "figures"]},
                            "tier": {"type": "string", "enum": ["strict", "flex", "vague"]},
                            "min": {"type": "integer", "minimum": 0,
                                    "description": "下限；无下限省略或 null"},
                            "max": {"type": "integer", "minimum": 0,
                                    "description": "上限；无上限省略或 null"},
                            "unit": {"type": "string",
                                     "description": "length: chars|words；sources: arxiv|web|any；"
                                                    "sections/figures 可省略"},
                            "quote": {"type": "string", "description": "用户原话片段（必填，用于审计）"},
                        },
                        "required": ["kind", "tier", "quote"],
                    },
                },
                "acceptance_criteria": {
                    "type": "string",
                    "description": "本次派活的验收标准（做到什么算好），编排者提、用户确认；"
                                   "与员工固有评审标准并列。不传则评审只按员工固有标准",
                },
            }, "required": ["employee_id", "task", "request_id", "requirements"]},
        },
        {
            "name": "get_assignment",
            "description": (
                "查询派活状态、结局、评审摘要与经存在性核验的交付申报；不返回整段员工会话。"
                "unconditional=true 表示该派活是免检通过：结局 passed 不代表分数过了阈值，"
                "须把 score、review_issues、review_summary 如实转述给用户，不要据 passed 称「达标」。"
            ),
            "input_schema": {"type": "object", "properties": {
                "assignment_id": {"type": "string"},
            }, "required": ["assignment_id"]},
        },
        {
            "name": "wait_assignment",
            "description": (
                "有界等待派活状态变化，最长 60 秒。超时只返回最新状态，不停止员工，也不代表派活失败。"
                "多个无依赖派活可在同一轮并行调用本工具等待。"
            ),
            "input_schema": {"type": "object", "properties": {
                "assignment_id": {"type": "string"},
                "timeout_seconds": {"type": "number", "minimum": 0, "maximum": 60, "default": 30},
            }, "required": ["assignment_id"]},
        },
        {
            "name": "stop_assignment",
            "description": "停止指定派活；已结束时幂等返回 stopped=false。",
            "input_schema": {"type": "object", "properties": {
                "assignment_id": {"type": "string"},
            }, "required": ["assignment_id"]},
        },
    ]


def _error(exc: employee_runner.DispatchError) -> str:
    return json.dumps({"error": {"code": exc.code, "message": str(exc), "status": exc.status}},
                      ensure_ascii=False)


def bind_handlers(handlers: dict[str, Callable], session_id: str) -> None:
    """在请求私有 handler 浅拷贝上绑定当前主会话，不修改共享 runtime。"""
    async def _call(func, *args, **kwargs):
        try:
            result = func(*args, **kwargs)
            if hasattr(result, "__await__"):
                result = await result
            return json.dumps(result, ensure_ascii=False)
        except employee_runner.DispatchError as exc:
            return _error(exc)

    async def list_employees():
        return await _call(employee_service.list_employees)

    async def dispatch(employee_id: str, task: str, request_id: str, requirements: Any = None,
                       acceptance_criteria: str = ""):
        return await _call(
            employee_service.dispatch_employee, employee_id, task,
            request_id=request_id, origin_scope=f"session:{session_id}",
            requirements=requirements, acceptance_criteria=acceptance_criteria,
        )

    async def get_assignment(assignment_id: str):
        return await _call(employee_service.get_assignment, assignment_id)

    async def wait_assignment(assignment_id: str, timeout_seconds: float = 30.0):
        return await _call(employee_service.wait_assignment, assignment_id, timeout_seconds)

    async def stop_assignment(assignment_id: str):
        return await _call(employee_service.stop_assignment, assignment_id)

    handlers.update({
        "list_employees": list_employees,
        "dispatch_employee": dispatch,
        "get_assignment": get_assignment,
        "wait_assignment": wait_assignment,
        "stop_assignment": stop_assignment,
    })
