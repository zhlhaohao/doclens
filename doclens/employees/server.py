"""数字员工 MCP stdio server（ADR-0069）——**不通过网络暴露**。

形态与 jimeng 同物种：``python -m doclens.employees`` 起一个 stdio MCP
server，外部 MCP 客户端本地 spawn 它即可用数字员工工具；全程不监听任何
网络端口。

**薄桥架构**：本进程不跑 agent、不建索引、不碰 sessions.db。它只做
「stdio MCP 协议 ↔ 运行中 GUI 的环回 HTTP」转发——派活真正执行在 GUI
进程内，于是这些能力原生可用：

- 进行中状态与实时迭代（GUI 进程内的 ``employee_runner._active``）
- 停止派活（``chat_runner`` 登记的 interrupt 句柄）
- 派活卡 / 会话留档（写同一份 ``sessions.db``）
- 主会话删除时的级联停止语义

代价：**GUI 必须正在运行**。没有 GUI 实例时工具返回明确错误，而不是
自己在子进程里派活（后者会分裂状态、拿不到停止句柄）。

暴露的工具面（与原 HTTP MCP server 上的员工工具一一对应）：
  - list_employees()
  - dispatch_employee(employee_id, task, request_id, client_scope)
  - get_assignment(assignment_id)
  - wait_assignment(assignment_id, timeout_seconds)
  - stop_assignment(assignment_id)
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Optional

import httpx
from mcp.server.mcpserver import MCPServer

logger = logging.getLogger(__name__)

SERVER_NAME = "employees"

#: 转发到 GUI 的默认超时（秒）。派活受理是快操作（预处理 + 建会话），
#: 但要过索引/session 库初始化窗口，给足余量。
_HTTP_TIMEOUT = 30.0

#: 等待派活变化的上限（秒）——与 ``employee_service.MAX_WAIT_SECONDS`` 同口径。
MAX_WAIT_SECONDS = 60.0

_TOOL_DESCRIPTION_LIST = (
    "列出可用数字员工的能力摘要（描述、工作模式、工作技能与可用状态），"
    "用于按需求选择执行者。"
)

_TOOL_DESCRIPTION_DISPATCH = (
    "异步派活给一个数字员工，立即返回 assignment_id。每次派活对应独立员工会话。\n"
    "同一 client_scope 内 request_id 是幂等键；真正重做须换新键。\n"
    "前提：doclens GUI 正在运行（派活在 GUI 进程内执行）。"
)


def _workdir_hint() -> Optional[str]:
    """本 stdio 进程期望的知识库工作目录。

    优先 ``CORTEX_WORKDIR``（GUI 启动时的显式落点），退到当前 cwd
    （stdio server 由外部客户端 spawn，cwd 通常继承客户端的）。
    """
    env = os.environ.get("CORTEX_WORKDIR", "").strip()
    if env:
        return env
    try:
        return str(Path.cwd())
    except OSError:  # pragma: no cover - cwd 不可达（极少）
        return None


def _resolve_base_url() -> str:
    """定位运行中的 GUI 实例，返回其环回基址。

    顺序：
    1. 显式环境变量 ``CORTEX_EMPLOYEES_BASE_URL``（测试与特殊部署用）；
    2. 机器级实例注册表按工作目录匹配（``doclens/runtime_info.py``）。

    找不到时抛 ``RuntimeError``——调用方转成工具错误文案。
    """
    explicit = os.environ.get("CORTEX_EMPLOYEES_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")

    from doclens import runtime_info

    inst = runtime_info.find_instance(_workdir_hint())
    if inst is None:
        raise RuntimeError(
            "未找到运行中的 doclens GUI 实例。数字员工的派活在 GUI 进程内执行，"
            "请先启动 doclens GUI（doclens gui）后重试。"
        )
    host = str(inst.get("host") or "127.0.0.1")
    # 只走环回：非环回绑定（如 0.0.0.0）一律折回 127.0.0.1——内部通道
    # 不经网络，绑定地址是 LAN 暴露的，不能用它做内部寻址。
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{host}:{int(inst['port'])}"


def _error(code: str, message: str, status: Optional[int] = None) -> dict:
    err: dict[str, Any] = {"code": code, "message": message}
    if status is not None:
        err["status"] = status
    return {"error": err}


async def _call(method: str, path: str, *, payload: Optional[dict] = None,
                timeout: float = _HTTP_TIMEOUT) -> Any:
    """转发一次内部调用；失败一律转成结构化错误对象（不抛穿 MCP 层）。"""
    try:
        base = _resolve_base_url()
    except RuntimeError as e:
        return _error("NO_GUI_INSTANCE", str(e))

    url = f"{base}/api/internal{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.request(method, url, json=payload)
    except httpx.HTTPError as e:
        return _error("GUI_UNREACHABLE", f"无法连接运行中的 doclens GUI：{e}")

    if resp.status_code >= 400:
        try:
            body = resp.json()
        except ValueError:
            body = {}
        code = str(body.get("code") or "HTTP_ERROR")
        detail = str(body.get("detail") or resp.text or "").strip()
        return _error(code, detail or f"HTTP {resp.status_code}", resp.status_code)

    try:
        return resp.json()
    except ValueError:
        return _error("BAD_RESPONSE", "GUI 返回了非 JSON 响应")


def create_employees_server() -> MCPServer:
    """构建数字员工 MCP stdio server（工具注册）。"""
    mcp = MCPServer(SERVER_NAME)

    @mcp.tool(name="list_employees", description=_TOOL_DESCRIPTION_LIST)
    async def list_employees() -> dict:
        """列出可用数字员工的能力摘要，用于按需求选择员工。"""
        return await _call("GET", "/employees")

    @mcp.tool(name="dispatch_employee", description=_TOOL_DESCRIPTION_DISPATCH)
    async def dispatch_employee(
        employee_id: str,
        task: str,
        request_id: str,
        client_scope: str = "default",
    ) -> dict:
        """异步派活，立即返回 assignment_id；request_id 在同一 client_scope 内幂等。"""
        return await _call(
            "POST", f"/employees/{employee_id}/dispatch",
            payload={
                "task": task,
                "request_id": request_id,
                "client_scope": client_scope,
            },
        )

    @mcp.tool(name="get_assignment", description="查询派活结局、评审摘要与交付申报，不返回整段会话。")
    async def get_assignment(assignment_id: str) -> dict:
        """查询派活状态、结局、评审摘要与交付申报。"""
        return await _call("GET", f"/employees/assignments/{assignment_id}")

    @mcp.tool(
        name="wait_assignment",
        description="有界等待派活变化（最长 60 秒）；超时不停止员工，也不代表派活失败。",
    )
    async def wait_assignment(
        assignment_id: str,
        timeout_seconds: float = 30.0,
    ) -> dict:
        """有界等待派活变化（最长 60 秒）。"""
        timeout = min(max(float(timeout_seconds), 0.0), MAX_WAIT_SECONDS)
        return await _call(
            "POST", f"/employees/assignments/{assignment_id}/wait",
            payload={"timeout_seconds": timeout},
            # HTTP 超时须大于等待预算，否则客户端先断开而派活还在跑
            timeout=timeout + _HTTP_TIMEOUT,
        )

    @mcp.tool(name="stop_assignment", description="停止派活；MCP 连接断开本身不会停止员工。")
    async def stop_assignment(assignment_id: str) -> dict:
        """停止派活；已结束时幂等返回 stopped=false。"""
        return await _call("POST", f"/employees/assignments/{assignment_id}/stop")

    return mcp


def main() -> None:
    """stdio 入口：``python -m doclens.employees``"""
    server = create_employees_server()
    server.run()


if __name__ == "__main__":
    main()
