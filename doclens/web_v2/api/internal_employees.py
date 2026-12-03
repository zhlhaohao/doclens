"""内部员工 API（ADR-0069）——stdio 桥转发到 GUI 的落点。

**只允许环回来源**：数字员工的 MCP 暴露面只有 stdio（不监听网络端口），
本模块是 stdio 桥与 GUI 进程之间的唯一通道，必须严格限死在环回。

与 ``/api/employees/*``（前端用，登录闸门保护）的区别：
- 路径前缀 ``/api/internal``——语义不同：不是产品功能，是进程间内部通道。
- 鉴权方式不同：按**来源 IP 环回**判定（不是 cookie 会话，也不是 MCP token）。
  stdio 桥是本机子进程，来源恒为环回；LAN 客户端一律 403。
- 工具面不同：对外 5 个 MCP 工具对应的 5 个动作（列员工 / 派活 / 查 /
  等 / 停），语义与 ``employee_service`` 完全一致（同一服务层）。
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from doclens.web_v2.api.errors import CortexAPIError
from doclens.web_v2.auth_gate import is_loopback_ip

logger = logging.getLogger(__name__)
router = APIRouter()

def _assert_loopback(request: Request) -> None:
    """来源 IP 非环回 → 403。

    判据是 TCP 真实来源（``request.client.host``），不是 ``Host`` header——
    后者由客户端发送、可伪造（与 ``auth_gate`` 同一纪律）。
    """
    client_ip = request.client.host if request.client else None
    if not is_loopback_ip(client_ip):
        logger.warning("internal employees API rejected non-loopback client: %s", client_ip)
        raise CortexAPIError(403, "INTERNAL_API_FORBIDDEN", "仅允许本机环回访问")


class DispatchRequest(BaseModel):
    """派活请求（stdio 桥 → GUI）。"""

    task: str = Field(..., min_length=1, max_length=4000)
    request_id: str = Field(..., min_length=1, max_length=128)
    client_scope: str = Field(default="default", max_length=128)


class WaitRequest(BaseModel):
    """有界等待请求。"""

    timeout_seconds: float = Field(default=30.0, ge=0, le=60)


@router.get("/internal/employees")
async def list_employees(request: Request):
    """列出可用数字员工的能力摘要（选人用，不泄露提示词与授权细节）。"""
    _assert_loopback(request)
    from doclens.web_v2 import employee_service

    # list_employees 是同步 handler（含技能库读盘）→ 丢线程池，不占 ASGI loop
    return await asyncio.to_thread(employee_service.list_employees)


@router.post("/internal/employees/{employee_id}/dispatch")
async def dispatch_employee(employee_id: str, req: DispatchRequest, request: Request):
    """派活：异步受理，立即返回 assignment_id。

    ``origin_scope`` 用 ``mcp:<client_scope>``——与原 HTTP MCP 工具同口径，
    保证迁移前后派活记录与幂等语义不变。
    """
    _assert_loopback(request)
    from doclens.web_v2 import employee_runner, employee_service

    try:
        return await employee_service.dispatch_employee(
            employee_id,
            req.task,
            request_id=req.request_id,
            origin_scope=f"mcp:{req.client_scope}",
        )
    except employee_runner.DispatchError as e:
        raise CortexAPIError(e.status, e.code, str(e))


@router.get("/internal/employees/assignments/{assignment_id}")
async def get_assignment(assignment_id: str, request: Request):
    """查询派活状态、结局、评审摘要与交付申报。"""
    _assert_loopback(request)
    from doclens.web_v2 import employee_runner, employee_service

    try:
        return await asyncio.to_thread(employee_service.get_assignment, assignment_id)
    except employee_runner.DispatchError as e:
        raise CortexAPIError(e.status, e.code, str(e))


@router.post("/internal/employees/assignments/{assignment_id}/wait")
async def wait_assignment(assignment_id: str, req: WaitRequest, request: Request):
    """有界等待派活变化（最长 60 秒）；超时不停止员工。"""
    _assert_loopback(request)
    from doclens.web_v2 import employee_runner, employee_service

    try:
        return await employee_service.wait_assignment(assignment_id, req.timeout_seconds)
    except employee_runner.DispatchError as e:
        raise CortexAPIError(e.status, e.code, str(e))


@router.post("/internal/employees/assignments/{assignment_id}/stop")
async def stop_assignment(assignment_id: str, request: Request):
    """停止派活；已结束幂等返回 stopped=false。"""
    _assert_loopback(request)
    from doclens.web_v2 import employee_runner, employee_service

    try:
        return await asyncio.to_thread(employee_service.stop_assignment, assignment_id)
    except employee_runner.DispatchError as e:
        raise CortexAPIError(e.status, e.code, str(e))


@router.get("/internal/ping")
async def ping(request: Request):
    """存活探针——stdio 桥用它确认目标 GUI 实例可用（不经登录闸门）。"""
    _assert_loopback(request)
    return {"ok": True}
