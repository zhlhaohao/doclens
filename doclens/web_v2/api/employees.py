"""数字员工 API（ADR-0070/0063）。

- CRUD：``/api/employees``（前端 UI 不暴露增删改，仅供脚本 / 其他客户端）
- 开关：``POST /api/employees/{id}/enabled``（前端唯一写入口；停用 = 不可派活，不杀进行中）
- 工具 / 技能目录：``/api/employees/tools``、``/api/employees/skills``（表单勾选用）
- 派活：``POST /api/employees/{id}/dispatch``（新建独立会话并启动后台循环）
- 进行中的派活：``GET /api/employees/{id}/running``
- 停止复用既有 ``POST /api/chat/stop``（派活会话经 chat_runner 登记）。
"""

import logging
import uuid
import asyncio

from fastapi import APIRouter, Response
from fastapi.responses import JSONResponse

from doclens.web_v2 import employees_store
from doclens.web_v2.api.errors import CortexAPIError
from doclens.web_v2.models.employee import (
    DeletionBlockedResponse,
    Employee,
    EmployeeCreate,
    EmployeeDispatchRequest,
    EmployeeDispatchResponse,
    EmployeeEnabledRequest,
    EmployeeListResponse,
    EmployeeRunInfo,
    EmployeeStopResponse,
    EmployeeUpdate,
    SkillCatalogItem,
    SkillCatalogResponse,
    ToolCatalogItem,
    ToolCatalogResponse,
)

router = APIRouter()
logger = logging.getLogger(__name__)


def _status_for(code: str) -> int:
    return {
        "NOT_FOUND": 404,
        "NAME_CONFLICT": 409,
    }.get(code, 400)


@router.get("/employees", response_model=EmployeeListResponse)
async def list_employees():
    return EmployeeListResponse(employees=[Employee(**e) for e in employees_store.list_employees()])


# 静态路径须注册在 /employees/{emp_id} 之前
@router.get("/employees/tools", response_model=ToolCatalogResponse)
async def tools_catalog():
    """当前实际注册的全部工具（含 MCP），分组 + 可写 + 禁用标记。"""
    from doclens.web_v2 import employee_runner
    from doclens.web_v2.deps import get_agent

    return ToolCatalogResponse(
        tools=[ToolCatalogItem(**t) for t in employee_runner.tool_catalog(get_agent().runtime.tools)]
    )


@router.get("/employees/skills", response_model=SkillCatalogResponse)
async def skills_catalog():
    """内部技能库目录（名字 + 描述）——员工的工作技能与评审技能只能从这里选。"""
    from doclens.web_v2 import employee_runner

    loader = employee_runner.internal_skill_loader()
    items: list[SkillCatalogItem] = []
    for name, info in sorted((getattr(loader, "skills", {}) or {}).items()):
        meta = (info or {}).get("meta") or {}
        desc = str(meta.get("description", "") or "").strip()
        items.append(SkillCatalogItem(name=name, description=desc[:300]))
    return SkillCatalogResponse(skills=items)


@router.post("/employees", response_model=Employee, status_code=201)
async def create_employee(req: EmployeeCreate):
    try:
        created = employees_store.create_employee(req)
    except employees_store.EmployeeError as e:
        raise CortexAPIError(_status_for(e.code), e.code, str(e))
    return Employee(**created)


@router.get("/employees/{emp_id}", response_model=Employee)
async def get_employee(emp_id: str):
    emp = employees_store.get_employee(emp_id)
    if emp is None:
        raise CortexAPIError(404, "NOT_FOUND", f"员工不存在: {emp_id}")
    return Employee(**emp)


@router.put("/employees/{emp_id}", response_model=Employee)
async def update_employee(emp_id: str, req: EmployeeUpdate):
    try:
        updated = employees_store.update_employee(emp_id, req.model_dump(exclude_unset=True))
    except employees_store.EmployeeError as e:
        raise CortexAPIError(_status_for(e.code), e.code, str(e))
    return Employee(**updated)


@router.delete("/employees/{emp_id}")
async def delete_employee(emp_id: str):
    from doclens.web_v2 import employee_runner

    run = employee_runner.running_for(emp_id)
    if run is not None:
        return JSONResponse(
            status_code=409,
            content=DeletionBlockedResponse(
                detail="该员工有进行中的派活，请先停止再删除",
                run=EmployeeRunInfo(session_id=run.session_id, started_at=run.started_at,
                                    iteration=run.iteration),
            ).model_dump(),
        )
    try:
        employees_store.delete_employee(emp_id)
    except employees_store.EmployeeError as e:
        raise CortexAPIError(_status_for(e.code), e.code, str(e))
    return {"ok": True}


@router.post("/employees/{emp_id}/enabled", response_model=Employee)
async def set_employee_enabled(emp_id: str, req: EmployeeEnabledRequest):
    """启用/停用开关——前端唯一的员工写入口（增删改只走 CRUD 路由，UI 不暴露）。

    停用不杀进行中的派活；派活循环自然跑完，之后的 dispatch 被 400 拦。
    """
    try:
        updated = employees_store.set_employee_enabled(emp_id, req.enabled)
    except employees_store.EmployeeError as e:
        raise CortexAPIError(_status_for(e.code), e.code, str(e))
    return Employee(**updated)


@router.get("/employees/{emp_id}/running", response_model=EmployeeRunInfo)
async def running_assignment(emp_id: str):
    from doclens.web_v2 import employee_runner

    run = employee_runner.running_for(emp_id)
    if run is None:
        return Response(status_code=204)
    return EmployeeRunInfo(session_id=run.session_id, started_at=run.started_at, iteration=run.iteration)


@router.post("/employees/{emp_id}/dispatch", response_model=EmployeeDispatchResponse, status_code=202)
async def dispatch_employee(emp_id: str, req: EmployeeDispatchRequest):
    """派活：``POST /employees/{id}/dispatch`` 的兼容 HTTP 入口。

    无来源的旧客户端使用员工级兼容作用域；主会话编排应使用内置协作工具，
    外部编排应使用 MCP，以获得显式来源与请求键幂等。
    """
    from doclens.web_v2 import employee_runner, employee_service
    try:
        result = await employee_service.dispatch_employee(
            emp_id, req.task, request_id=f"http-{uuid.uuid4().hex}",
            origin_scope=f"http:{emp_id}",
        )
    except employee_runner.DispatchError as e:
        raise CortexAPIError(e.status, e.code, str(e))
    return EmployeeDispatchResponse(
        session_id=result["assignment_id"], employee_id=emp_id,
        artifact_dir=result["artifact_dir"],
    )


@router.post("/employees/{emp_id}/stop", response_model=EmployeeStopResponse)
async def stop_employee(emp_id: str):
    """按员工停止（前端也可直接用 /chat/stop 按会话停）。"""
    from doclens.web_v2 import employee_runner

    run = employee_runner.running_for(emp_id)
    if run is None:
        return EmployeeStopResponse(stopped=False)
    employee_runner.stop(run.session_id)
    return EmployeeStopResponse(stopped=True, session_id=run.session_id)


@router.get("/assignments/{assignment_id}")
async def get_assignment(assignment_id: str):
    """按派活 ID 查询状态（ADR-0068 派活卡轮询）。

    与主会话 get_assignment 工具同一服务语义：结局、评审摘要、交付申报、
    token 消耗；404 表示派活会话不存在（前端据此停止轮询）。
    """
    from doclens.web_v2 import employee_runner, employee_service
    try:
        return await asyncio.to_thread(employee_service.get_assignment, assignment_id)
    except employee_runner.DispatchError as e:
        raise CortexAPIError(e.status, e.code, str(e))


@router.post("/assignments/{assignment_id}/stop")
async def stop_assignment(assignment_id: str):
    """按派活 ID 停止（ADR-0068 派活卡「停止」钮）。已结束幂等 stopped=false。"""
    from doclens.web_v2 import employee_runner, employee_service
    try:
        return await asyncio.to_thread(employee_service.stop_assignment, assignment_id)
    except employee_runner.DispatchError as e:
        raise CortexAPIError(e.status, e.code, str(e))
