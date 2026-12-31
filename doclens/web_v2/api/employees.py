"""数字员工 API（ADR-0070/0063）。

- CRUD：``/api/employees``——设置页「数字员工」tab 的新增 / 编辑 / 删除都走这里。
  编辑只暴露七个运行参数（工作模型、评审模型、思考深度、分数阈值、消耗预算、最大迭代数、免检通过开关）。
- 新增 = 从预置拷贝：``GET /api/employees/presets`` 列预置，``POST /api/employees/presets/{preset}``
  创建（单实例预置已入库则 409；工蜂可反复新增，名字自动 -N；技能留在预置目录内直接加载，不复制）。
- 删除 = 真删除：没有停用态（2026-12-14 取消 enabled）；有进行中派活时 409。
- 工具 / 技能目录：``/api/employees/tools``、``/api/employees/skills``（表单勾选用）
- 派活查询与停止：``/api/assignments/{id}``（派活卡轮询；派活本身只经编排技能，ADR-0133）
- 进行中的派活：``GET /api/employees/{id}/running``
- 停止复用既有 ``POST /api/chat/stop``（派活会话经 chat_runner 登记）。
"""

import asyncio
import logging

from fastapi import APIRouter, Response
from fastapi.responses import JSONResponse

from doclens.web_v2 import employees_store
from doclens.web_v2.api.errors import CortexAPIError
from doclens.web_v2.models.employee import (
    DeletionBlockedResponse,
    Employee,
    EmployeeCreate,
    EmployeeListResponse,
    EmployeePresetItem,
    EmployeePresetListResponse,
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
        "PRESET_NOT_FOUND": 404,
        "NAME_CONFLICT": 409,
        "PRESET_ALREADY_INSTALLED": 409,
    }.get(code, 400)


@router.get("/employees", response_model=EmployeeListResponse)
async def list_employees():
    return EmployeeListResponse(employees=[Employee(**e) for e in employees_store.list_employees()])


# 静态路径须注册在 /employees/{emp_id} 之前
@router.get("/employees/presets", response_model=EmployeePresetListResponse)
async def list_presets():
    """预置清单 + 入库状态：「新增员工」对话框的数据源。"""
    return EmployeePresetListResponse(
        presets=[EmployeePresetItem(**p) for p in employees_store.list_presets()],
    )


@router.post("/employees/presets/{preset}", response_model=Employee, status_code=201)
async def create_from_preset(preset: str):
    """从预置新增员工：拷配置、展开引用、入库；技能留在预置目录直接加载。单实例已入库 → 409。"""
    try:
        created = employees_store.create_from_preset(preset)
    except employees_store.EmployeeError as e:
        raise CortexAPIError(_status_for(e.code), e.code, str(e))
    return Employee(**created)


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
    """员工可用技能目录（各预置 ``skills/`` 聚合）——员工技能的唯一来源。"""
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


@router.get("/employees/{emp_id}/running", response_model=EmployeeRunInfo)
async def running_assignment(emp_id: str):
    from doclens.web_v2 import employee_runner

    run = employee_runner.running_for(emp_id)
    if run is None:
        return Response(status_code=204)
    return EmployeeRunInfo(session_id=run.session_id, started_at=run.started_at, iteration=run.iteration)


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
