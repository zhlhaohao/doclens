"""GET/POST/PUT/PATCH/DELETE /api/mcp/servers — MCP client 配置 CRUD（ADR-0014）。

配置存机器级 ``mcp_servers.json``（密钥 GET 脱敏）；写操作**不阻塞**——
保存即返回，McpClientManager 后台 reconcile（diff 重连/收割），状态经
GET 附带的 runtime 字段轮询。进行中对话持旧工具快照跑到本轮结束。

内置 server（jimeng / mailer / arxiv，2026-12-04）：不出现在本列表的 ``servers``
里（它们不进 mcp_servers.json），单独经 ``GET /mcp/builtin`` 暴露——只读 + 开关。
开关写全局 ``.env`` 的 ``CORTEX_DISABLED_BUILTIN_MCP`` 黑名单（逗号分隔），
reconcile ≤10s 内收割/重建连接，无需重启。
"""
import logging

from fastapi import APIRouter
from pydantic import BaseModel

from doclens.web_v2.api.errors import CortexAPIError
from doclens.web_v2 import mcp_servers_store
from doclens.web_v2.models.mcp_server import (
    McpServer,
    McpServerCreate,
    McpServerEnabledPatch,
    McpServerListResponse,
    McpServerUpdate,
    McpServerWithStatus,
    McpToolsResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# 内置 MCP 开关的 .env 键（黑名单：逗号分隔的停用项）
BUILTIN_MCP_ENV_KEY = "CORTEX_DISABLED_BUILTIN_MCP"


def _runtime_status_map() -> dict:
    """McpClientManager 状态快照 → {server_id: status dict}。"""
    from doclens.mcp_client import get_mcp_client_manager

    return {s["server_id"]: s for s in get_mcp_client_manager().status_snapshot()}


def _with_status(server: dict, runtime_map: dict) -> McpServerWithStatus:
    rt = runtime_map.get(server["id"]) or {
        "server_id": server["id"], "status": "disabled", "tool_count": 0, "error": None,
    }
    return McpServerWithStatus(**server, runtime=rt)


@router.get("/mcp/servers", response_model=McpServerListResponse)
async def list_servers():
    """列出全部服务器配置（脱敏）+ 各自运行状态。"""
    servers = mcp_servers_store.list_servers()
    runtime_map = _runtime_status_map()
    return McpServerListResponse(
        servers=[_with_status(s, runtime_map) for s in servers]
    )


@router.post("/mcp/servers", response_model=McpServerWithStatus, status_code=201)
async def create_server(req: McpServerCreate):
    """新建服务器配置。保存即返回；连接由后台 reconcile 异步建立。"""
    try:
        created = mcp_servers_store.create_server(req.model_dump())
    except mcp_servers_store.McpServerError as e:
        raise CortexAPIError(409, "MCP_SERVER_CONFLICT", str(e))
    return _with_status(created, _runtime_status_map())


@router.put("/mcp/servers/{server_id}", response_model=McpServerWithStatus)
async def update_server(server_id: str, req: McpServerUpdate):
    """更新配置（env/headers 值传 *** = 保留原值）。改连接参数会触发重连。"""
    updates = req.model_dump(exclude_unset=True)
    try:
        updated = mcp_servers_store.update_server(server_id, updates)
    except mcp_servers_store.McpServerError as e:
        msg = str(e)
        status = 404 if msg.startswith("服务器不存在") else 409
        code = "MCP_SERVER_NOT_FOUND" if status == 404 else "MCP_SERVER_CONFLICT"
        raise CortexAPIError(status, code, msg)
    return _with_status(updated, _runtime_status_map())


@router.patch("/mcp/servers/{server_id}/enabled", response_model=McpServerWithStatus)
async def set_enabled(server_id: str, req: McpServerEnabledPatch):
    """切换启用位：停用即收割会话下架工具；启用即异步重连。"""
    try:
        updated = mcp_servers_store.set_enabled(server_id, req.enabled)
    except mcp_servers_store.McpServerError as e:
        raise CortexAPIError(404, "MCP_SERVER_NOT_FOUND", str(e))
    return _with_status(updated, _runtime_status_map())


@router.delete("/mcp/servers/{server_id}")
async def delete_server(server_id: str):
    """删除配置并收割其会话（后台 reconcile 执行）。"""
    deleted = mcp_servers_store.delete_server(server_id)
    if not deleted:
        raise CortexAPIError(404, "MCP_SERVER_NOT_FOUND", f"服务器不存在: {server_id}")
    return {"ok": True}


@router.get("/mcp/servers/{server_id}/tools", response_model=McpToolsResponse)
async def list_server_tools(server_id: str):
    """该服务器当前已拉取的工具清单（含注册名）。仅 ok 状态有内容。"""
    from doclens.mcp_client import get_mcp_client_manager

    if mcp_servers_store.get_server(server_id) is None:
        raise CortexAPIError(404, "MCP_SERVER_NOT_FOUND", f"服务器不存在: {server_id}")
    from doclens.web_v2.models.mcp_server import MCP_MAX_TOOLS_PER_SERVER

    tools = get_mcp_client_manager().server_tools(server_id) or []
    return McpToolsResponse(
        tools=tools,
        truncated=len(tools) >= MCP_MAX_TOOLS_PER_SERVER,
    )


@router.post("/mcp/servers/{server_id}/reconnect")
async def reconnect_server(server_id: str):
    """手动重连（failed 状态用；收割后下轮 reconcile 自动重建）。"""
    from doclens.mcp_client import get_mcp_client_manager

    if mcp_servers_store.get_server(server_id) is None:
        raise CortexAPIError(404, "MCP_SERVER_NOT_FOUND", f"服务器不存在: {server_id}")
    ok = get_mcp_client_manager().reconnect(server_id)
    return {"ok": ok}


# ---------------------------------------------------------------------------
# 内置 MCP server 开关（2026-12-04）
# ---------------------------------------------------------------------------


class BuiltinMcpInfo(BaseModel):
    """一个内置 server 的只读档案 + 开关状态。"""

    name: str
    """内置名（= 工具前缀 mcp__<name>__*）"""
    available: bool
    """key 门槛是否满足。False = 未配 key，本就不挂载，开关无操作面"""
    enabled: bool
    """用户意愿（黑名单反向）。available=False 时此值仅表示「未显式停用」"""
    label: str
    requires: str = ""
    """需要的配置键（available=False 时提示用户配什么"""


class BuiltinMcpListResponse(BaseModel):
    servers: list[BuiltinMcpInfo]
    disabled_key: str


# 内置项静态档案：名称 → (人读标签, 需要的配置键)。与 mcp_client.builtin_server_configs
# 对齐；新增内置项时在此登记，API 自动按 builtin_server_configs 的顺序输出。
_BUILTIN_CATALOG: dict[str, tuple[str, str]] = {
    "arxiv": ("arXiv 论文搜索 / 下载（Markdown + PDF）", ""),
    "jimeng": ("即梦文生图（Seedream）", "JIMENG_API_KEY"),
    "mailer": ("SMTP 发信", "SMTP_HOST"),
}


def _builtin_states() -> list[BuiltinMcpInfo]:
    """当前内置项状态：available 看注册表（key 门槛），enabled 看配置黑名单。"""
    from doclens.config import CortexConfig
    from doclens.mcp_client import builtin_server_configs

    try:
        cfg = CortexConfig.load()
        disabled = set(getattr(cfg, "disabled_builtin_mcp", []) or [])
    except Exception:  # noqa: BLE001
        disabled = set()
    present = {c["name"]: c for c in builtin_server_configs()}
    out = []
    for name, (label, requires) in _BUILTIN_CATALOG.items():
        cfg_entry = present.get(name)
        # available = 过了 key 门槛（在注册表里）；enabled = 在且未被停用
        out.append(BuiltinMcpInfo(
            name=name,
            available=cfg_entry is not None,
            enabled=bool(cfg_entry) and cfg_entry.get("enabled", True),
            label=label,
            requires=requires,
        ))
    return out


@router.get("/mcp/builtin", response_model=BuiltinMcpListResponse)
async def list_builtin():
    """内置 MCP 列表（只读档案 + 开关状态）。"""
    return BuiltinMcpListResponse(servers=_builtin_states(), disabled_key=BUILTIN_MCP_ENV_KEY)


@router.patch("/mcp/builtin/{name}/enabled", response_model=BuiltinMcpListResponse)
async def set_builtin_enabled(name: str, req: McpServerEnabledPatch):
    """开/关一个内置 MCP：写全局 .env 的 CORTEX_DISABLED_BUILTIN_MCP 黑名单。

    读-改-写**磁盘**上的名单（不是内存 config）——两次快速切换不会互相覆盖。
    对 available=False（未配 key）的项也接受：开关是「用户意愿」，先关后配 key
    仍保持关闭。写入后 reconcile ≤10s 内生效，无需重启。
    """
    key = name.strip().lower()
    if key not in _BUILTIN_CATALOG:
        raise CortexAPIError(404, "BUILTIN_MCP_NOT_FOUND", f"未知内置 MCP: {name}")

    from doclens.web_v2.config_store import read_env_values, resolve_env_path, write_env_values

    path = resolve_env_path("global")
    current, _ = read_env_values(path, {BUILTIN_MCP_ENV_KEY})
    raw = current.get(BUILTIN_MCP_ENV_KEY, "")
    names = [t.strip().lower() for t in raw.split(",") if t.strip()]
    if req.enabled:
        names = [n for n in names if n != key]
    elif key not in names:
        names.append(key)
    # 空名单 = 删键（回落「全部启用」默认），不留一个空值行
    new_raw = ",".join(names)
    write_env_values(path, {BUILTIN_MCP_ENV_KEY: new_raw})
    # 热生效：CortexConfig 是 pydantic-settings，env 优先于 .env 文件——启动时
    # .env 已被 load_dotenv 灌进 os.environ，只写文件 reconcile 仍读旧值。
    # 显式同步该键（对齐 put_config 第 4.5/4.6 步），空 = 删除回落默认
    import os as _os
    if new_raw:
        _os.environ[BUILTIN_MCP_ENV_KEY] = new_raw
    else:
        _os.environ.pop(BUILTIN_MCP_ENV_KEY, None)
    logger.info("[mcp] 内置 MCP %s -> %s（%s=%r）", key, "启用" if req.enabled else "停用",
                BUILTIN_MCP_ENV_KEY, new_raw)
    return BuiltinMcpListResponse(servers=_builtin_states(), disabled_key=BUILTIN_MCP_ENV_KEY)
