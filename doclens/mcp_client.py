"""MCP client 管理器（ADR-0014）。

doclens 作为 MCP **client**，消费外部 MCP 服务器（stdio / Streamable HTTP /
旧 SSE 三传输）暴露的工具，注入 AI 对话工具表。

架构要点：
- **仅 GUI**：由 web_v2 deps 在 CortexAgent 装配后拉起（TUI / CLI 不接）。
- **专属后台线程 + 专属 event loop**：MCP 会话生命周期全部在该 loop 上，
  与 uvicorn 请求 loop 解耦（Vision Worker / FileWatcher 同物种）。
- 工具 handler 在请求 loop 上被调用，经 ``asyncio.run_coroutine_threadsafe``
  投递到专属 loop 执行 ``call_tool``，``asyncio.wrap_future`` 桥回 await。
- **异步 reconcile**：配置变更后 diff（未动跳过 / 改动重连 / 删除收割），
  原位更新 ``runtime.tools`` / ``runtime.tool_handlers``——chat 每请求现读，
  下一轮对话即生效；进行中对话持快照不受影响。
- 工具命名前缀平铺 ``mcp__<server>__<tool>``；不经 PLANIFY_ENABLED_TOOLS
  白名单（开关在 server enabled 位）。PLANIFY_DISABLED_TOOLS 黑名单在
  装配时可按名剔除已挂载的 MCP 工具，但运行时 reconcile 新挂载的不经此处。

信任模型（ADR-0014 §9）：配置时一次授予，运行时零摩擦——env 注入不过滤、
调用不确认；工具描述 prompt injection 首期不做技术防御。
"""
import asyncio
import json
import logging
import threading
import time
import traceback
from typing import Any, Dict, List, Optional, Tuple

from doclens.worker_lifecycle import WorkerStopState, join_thread
import anyio
import httpx2
from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import StreamableHTTPError, streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent

from doclens.web_v2.models.mcp_server import MCP_MAX_TOOLS_PER_SERVER

logger = logging.getLogger(__name__)

# 常量（ADR-0014 小项 a）
HANDSHAKE_TIMEOUT = 20.0       # initialize 握手超时（秒）
REAP_GRACE = 5.0               # reconcile 收割单个会话的宽限（秒）
RESULT_MAX_CHARS = 30_000      # 工具结果截断上限（字符）
RECONCILE_INTERVAL = 10.0      # 配置对账轮询间隔（秒）；热更新延迟上限即为此值

# 状态机：disabled → connecting → ok / failed
# failed 不再是终态：_reconcile_once 按退避自动重连（见 RETRY_BACKOFF_*）
STATUS_DISABLED = "disabled"
STATUS_CONNECTING = "connecting"
STATUS_OK = "ok"
STATUS_FAILED = "failed"

# failed 自动重连退避（秒）：30 → 60 → 120 → 240 → 300（封顶）。
# 粒度受 RECONCILE_INTERVAL 约束——到点后的首个对账轮才真正重连。
# 连续失败次数只增不减，连接成功即清零（_run_connection 内）。
RETRY_BACKOFF_BASE = 30.0
RETRY_BACKOFF_CAP = 300.0


def _retry_backoff(retry_count: int) -> float:
    """第 ``retry_count`` 次失败后应等待的秒数（指数退避，封顶 RETRY_BACKOFF_CAP）。

    retry_count 从 1 起（首次失败）；0 视为首次，取基数。
    """
    n = max(int(retry_count), 1) - 1
    # 指数上限：30 × 2^4 已超封顶，再大只做无谓的大整数运算
    return min(RETRY_BACKOFF_BASE * (2 ** min(n, 8)), RETRY_BACKOFF_CAP)


def _unavailable_text(server_name: str, status: str) -> str:
    """连接不可用时返回给 LLM 的短路文案（必须明确「重试无效」）。

    进行中对话持旧工具表快照（见模块 docstring），看不到工具已被摘除——
    文案若只说「不可用」，LLM 会持续重试（2026-12-14 anysearch 断流后
    7 分钟内 16 次调用、白烧约 31.8 万 token）。
    """
    if status == STATUS_FAILED:
        return (
            f"Error: MCP server '{server_name}' 连接已断开，宿主正在按退避策略自动重连。"
            "重试本工具当前无效，请勿重复调用；请改用其他工具，或等待重连完成后再试。"
        )
    if status == STATUS_CONNECTING:
        return (
            f"Error: MCP server '{server_name}' 正在建立连接（握手尚未完成）。"
            "请稍后再试一次或改用其他工具，不要连续重试。"
        )
    if status == "removed":
        return (
            f"Error: MCP server '{server_name}' 已下线（配置已删除或连接已收割）。"
            "本次调用无效，请勿重试本工具，改用其他工具。"
        )
    return (
        f"Error: MCP server '{server_name}' 不可用（状态: {status}）。"
        "本次调用无效，请勿重试本工具，改用其他工具。"
    )


def _describe_error(exc: BaseException) -> str:
    """异常摘要：展开 ExceptionGroup 子异常。

    ``str(ExceptionGroup)`` 只给「unhandled errors in a TaskGroup (1 sub-exception)」，
    子异常类型与消息全丢（2026-12-14 anysearch 断流排障卡在这里）。
    """
    parts: List[str] = []

    def _walk(e: BaseException, depth: int) -> None:
        subs = getattr(e, "exceptions", None)
        if subs and depth < 3:
            parts.append(f"{type(e).__name__}[{len(subs)}]")
            for sub in subs:
                _walk(sub, depth + 1)
        else:
            parts.append(f"{type(e).__name__}: {e}")

    _walk(exc, 0)
    return " ← ".join(parts)


# 传输层异常：会话/流已不可用，服务端多半已丢会话或重启——连接必须重建。
# 与之相对，MCPError（JSON-RPC 业务错误：Invalid params / Unknown tool 等）
# 是服务端健康时的正常应答，重连无意义。
_TRANSPORT_ERRORS: tuple = (
    httpx2.TransportError,           # 超时之外的连接/读/协议错误
    StreamableHTTPError,             # 4xx/5xx（含会话失效的 401/404）
    anyio.ClosedResourceError,
    anyio.BrokenResourceError,
    anyio.EndOfStream,
)


def is_transport_failure(exc: BaseException) -> bool:
    """异常（含 ExceptionGroup 嵌套）是否为传输层失败——handler 据此决定是否 zap 连接。"""
    seen: set = set()

    def _walk(e: BaseException) -> bool:
        if id(e) in seen:
            return False
        seen.add(id(e))
        if isinstance(e, MCPError):
            return False
        if isinstance(e, _TRANSPORT_ERRORS):
            return True
        subs = getattr(e, "exceptions", None)
        if subs:
            return any(_walk(s) for s in subs)
        # 链式 cause 也看：SDK 常把 httpx 异常包在 ClientError.__cause__
        return _walk(e.__cause__) if e.__cause__ is not None else False

    return _walk(exc)


# 触发重连的配置指纹字段（这些变了才重连；name/notes 等变动不需要）
_RECONNECT_FIELDS = (
    "name", "transport", "command", "args", "env", "cwd", "url", "headers",
)


def tool_registered_name(server_name: str, tool_name: str) -> str:
    """MCP 工具注册名：``mcp__<server>__<tool>``（Claude Code 同款前缀约定）。"""
    return f"mcp__{server_name}__{tool_name}"


# 内置 MCP server 注册 id 前缀（与 mcp_servers.json 的 uuid id 空间隔离）
BUILTIN_ID_PREFIX = "builtin-"

# jimeng 同步生成语义的条目超时（秒；工具内一次生成+下载典型 5-30s）
JIMENG_TIMEOUT = 120.0
# mailer 同步投递的条目超时（秒；SMTP 连接+认证+投递含大附件典型 <30s，
# 取 SMTP_TIMEOUT 的 2 倍余量；上限 120s 防 GUI 长时间挂起）
MAILER_TIMEOUT = 120.0
# arxiv 条目超时（秒）：download 单篇经 markxiv 转换典型 1–8s，大论文附录可到
# 60s+；download_pdf 拉官方 PDF 大论文可到几十 MB。取 180s 与 PDF_TIMEOUT 对齐
# （覆盖最慢的 PDF 路径）。download_many 串行多篇时由工具内部逐篇限时，
# 条目级上限防 GUI 长挂（>10 篇建议分批）
ARXIV_TIMEOUT = 180.0


def builtin_server_configs() -> List[dict]:
    """内置 server 配置清单（隐藏注册，不进 mcp_servers.json）。

    2026-10-28 决议：jimeng（即梦文生图）——配置了 JIMENG_API_KEY 才挂载；
    2026-12-03 决议（ADR-0066）：mailer（SMTP 发信）——配置了 SMTP_HOST 才挂载。
    2026-12-04 决议：arxiv（论文搜索/下载）——**无条件挂载**：arXiv API 与
    markxiv.org 均免 key，没有「配 key 才可用」的门槛。
    2026-12-04 决议：用户可经全局 .env ``CORTEX_DISABLED_BUILTIN_MCP``（逗号分隔
    黑名单）停用任一内置项——条目保留但 enabled=False（设置页开关即写此键）。
    与 key 门槛正交：key 决定「能不能用」，开关决定「要不要用」。
    spawn 命令用 ``sys.executable -m doclens.<模块>``（发行版/开发版各自的
    解释器，自动落对配置目录）。cwd = 当前工作目录（GUI 的知识库根），
    使子进程 CortexConfig.load() 的 search_path 默认与宿主一致。

    PYTHONPATH 注入：GUI 运行的 doclens 源码位置随本配置传给子进程——
    worktree 形态下 venv 的 editable finder 写死指向主仓，不注入会解析到
    主仓副本（无 jimeng 模块，spawn 即失败）。发行版 site-packages 下
    指向同目录无副作用。env 合并 SDK 默认环境（PATH/SYSTEMROOT 等，
    Windows 缺 SYSTEMROOT 子进程无法起 socket/SSL）。
    """
    import sys
    from pathlib import Path

    import doclens
    from doclens.config import CortexConfig
    from mcp.client.stdio import get_default_environment

    configs: List[dict] = []
    # repo_root / base_env 不依赖配置加载——放 try 外，保证免 key 的 arxiv
    # 无条件挂载不被 CortexConfig.load() 失败连带拖掉
    repo_root = str(Path(doclens.__file__).resolve().parent.parent)
    base_env = {**get_default_environment(), "PYTHONPATH": repo_root}
    # cfg=None 时 jimeng/mailer（key 门槛）不挂、停用名单为空；arxiv 仍挂
    try:
        cfg: Any = CortexConfig.load()
        disabled = set(getattr(cfg, "disabled_builtin_mcp", []) or [])
    except Exception as e:  # noqa: BLE001
        logger.warning("[mcp-client] 内置 server 配置读取失败: %s", e)
        cfg, disabled = None, set()
    if cfg is not None and getattr(cfg, "jimeng_api_key", None):
        configs.append({
            "id": BUILTIN_ID_PREFIX + "jimeng",
            "name": "jimeng",
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "doclens.jimeng"],
            "env": base_env,
            "cwd": None,  # 继承宿主 cwd（= 知识库工作目录）
            "timeout": JIMENG_TIMEOUT,
            "enabled": True,
        })
    if cfg is not None and getattr(cfg, "smtp_host", None):
        configs.append({
            "id": BUILTIN_ID_PREFIX + "mailer",
            "name": "mailer",
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "doclens.mailer"],
            "env": base_env,
            "cwd": None,
            "timeout": MAILER_TIMEOUT,
            "enabled": True,
        })
    # arxiv：免 key，无条件挂载（不受上面 key 判定与 try 结果影响）
    configs.append({
        "id": BUILTIN_ID_PREFIX + "arxiv",
        "name": "arxiv",
        "transport": "stdio",
        "command": sys.executable,
        "args": ["-m", "doclens.arxiv"],
        "env": base_env,
        "cwd": None,
        "timeout": ARXIV_TIMEOUT,
        "enabled": True,
    })
    # 用户停用：条目**保留**（从 snapshot 消失会被 reconcile 当「已删除」反复
    # 收割重建）而是置 enabled=False，走现成的 disabled 壳逻辑。key 门槛在前：
    # 未配 key 的内置项本就不在 configs 里，开关对它无操作面（见 API 层说明）。
    for c in configs:
        if c["name"] in disabled:
            c["enabled"] = False
    return configs


def normalize_tool_result(result: CallToolResult) -> str:
    """把 ``CallToolResult`` 归一为 planify handler 的 str 返回值（ADR-0014 §7）。

    - ``is_error`` → ``"Error: <文本>"``（对齐 planify 前端错误显示约定）
    - 多 TextContent 以空行拼接
    - structured_content：仅当**无文本内容**时以 JSON dumps 兜底（SDK 2.0 对
      有返回值的工具自动生成 structuredContent，与文本重复——有文本就不附加）
    - Image/Audio/EmbeddedResource → 占位文本（首期丢弃，工具管线纯文本）
    - 超长截断（RESULT_MAX_CHARS）并注明
    """
    parts: List[str] = []
    for block in result.content:
        if isinstance(block, TextContent):
            parts.append(block.text)
        else:
            parts.append(f"[unsupported content: {getattr(block, 'type', 'unknown')}]")
    text = "\n\n".join(parts)
    if not text.strip() and getattr(result, "structured_content", None) is not None:
        try:
            text = json.dumps(
                result.structured_content, ensure_ascii=False, indent=2
            )
        except (TypeError, ValueError):
            pass
    text = text.strip()
    if result.is_error:
        return f"Error: {text or 'MCP tool error'}"
    if len(text) > RESULT_MAX_CHARS:
        cut = len(text) - RESULT_MAX_CHARS
        text = text[:RESULT_MAX_CHARS] + f"\n\n[...结果超长，已截断末尾 {cut} 字符]"
    return text


class _ServerConnection:
    """单个 server 的常驻会话（存活于管理器专属 loop 上）。

    由专属 loop 上的 ``_run_connection`` 协程持有：进入 transport 上下文 →
    initialize → list_tools → 挂起等关闭信号。重连 = 取消该协程再重建。
    """

    def __init__(self, server_cfg: dict):
        self.cfg = server_cfg
        self.session: Optional[ClientSession] = None
        self.tools: List[dict] = []          # 原始 tool 定义（list_tools 结果投影）
        self.status: str = STATUS_CONNECTING
        self.error: Optional[str] = None
        self.task: Optional[asyncio.Task] = None
        self._closed = asyncio.Event()
        # 自动重连退避：最近一次失败的单调时钟时间戳 + 连续失败次数
        self.failed_at: Optional[float] = None
        self.retry_count: int = 0
        # handler 判定会话失效（传输层异常 + 协程仍在）后置位：_run_connection
        # 的 CancelledError 分支据此区分「客户端主动 zap」与「_reap 收割」
        self.invalidated: bool = False

    def fingerprint(self) -> tuple:
        """连接相关字段的指纹（变更 → 需要重连）。"""
        return tuple(self.cfg.get(f) for f in _RECONNECT_FIELDS)

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))


class McpClientManager:
    """MCP client 生命周期管理器（进程级单例，web_v2 deps 持有）。"""

    def __init__(self):
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._started = threading.Event()
        self._stop_requested = threading.Event()
        self._lock = threading.RLock()
        # {server_id: _ServerConnection}（含 failed 的——保留错误状态供轮询）
        self._connections: Dict[str, _ServerConnection] = {}
        # 注入目标（CortexAgent.runtime）；启动后由 attach 设置
        self._runtime: Optional[Any] = None
        self._lifecycle = WorkerStopState()

    # ---------- 生命周期 ----------

    def start(self, runtime: Optional[Any] = None) -> bool:
        """拉起专属线程 + loop，并把工具注入目标 runtime。幂等。

        Returns:
            False = 上一条 client 线程仍在运行（stop 超时未退），拒绝起第二条
            ——两条 loop 会并发 `_spawn/_reap` 同一张 `_connections`（AP-43）。
        """
        if runtime is not None:
            self._runtime = runtime
        if self._started.is_set() or (
            self._thread is not None and self._thread.is_alive()
        ):
            if self._lifecycle.stopping:
                logger.warning("[mcp-client] 正在停止中（旧线程未退出），拒绝重启")
            return False
        if self._thread is not None:      # 已自然退出：清残留引用后重启
            self._thread = None
        self._lifecycle.clear()
        self._stop_requested.clear()
        thread = threading.Thread(
            target=self._thread_main, name="mcp-client", daemon=True
        )
        self._thread = thread
        thread.start()
        self._started.wait(timeout=10)
        return True

    @property
    def stopping(self) -> bool:
        """旧线程仍在收尾（stop 超时未退）——此时不得启动新线程（AP-43）。"""
        return self._lifecycle.stopping

    def stop(self, timeout: float = 10.0) -> bool:
        """请求停止并等待专属 loop 收割全部会话。幂等。

        Returns:
            True = 线程已确认退出；False = 仍存活（在途连接收割可能卡住）。
            False 时**不清** `_started`/`_stop_requested`——否则旧 loop 会
            继续 reconcile，而 `start()` 又会起第二条（AP-43）。
        """
        thread = self._thread
        if thread is None and not self._started.is_set():
            return True
        self._stop_requested.set()
        if self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._stop_async)
            except RuntimeError as e:  # loop 已关闭
                logger.debug("[mcp-client] 投递停止信号失败: %s", e)
        if not join_thread(thread, timeout):
            self._lifecycle.begin()
            logger.warning(
                "[mcp-client] stop 超时（%.1fs），旧 loop 仍在运行：拒绝重启", timeout
            )
            return False
        self._thread = None
        self._lifecycle.clear()
        self._started.clear()
        self._stop_requested.clear()
        return True

    def _thread_main(self) -> None:
        asyncio.run(self._loop_main())

    async def _loop_main(self) -> None:
        """专属 loop 主体：跑 reconcile 队列，退出时收割全部会话。"""
        self._loop = asyncio.get_running_loop()
        self._started.set()
        try:
            while not self._stop_requested.is_set():
                await self._reconcile_once()
                await asyncio.sleep(RECONCILE_INTERVAL)
        finally:
            await self._reap_all()
            self._loop = None

    def _stop_async(self) -> None:
        self._stop_requested.set()

    # ---------- reconcile ----------

    def request_reconcile(self) -> None:
        """外部（API 层）通知配置已变更；专属 loop 下轮 diff 时生效。

        reconcile 由轮询 store 快照驱动（每 RECONCILE_INTERVAL 对账一次），无需显式信号——
        本方法仅为语义明确保留（当前实现等价于 no-op + debug 日志）。
        """
        logger.debug("[mcp-client] reconcile requested")

    async def _reconcile_once(self) -> None:
        """对账一轮：store 快照 vs 当前连接。未动跳过 / 改动重连 / 删除收割。

        仅在实际增删连接时才同步 runtime 工具表（脏标记）——本轮按
        RECONCILE_INTERVAL 轮询，无条件同步会把 INFO 日志刷爆（无变化时
        工具表逐字节相同）。
        连接 ok/failed 的工具表更新由 _run_connection 自行触发同步。
        """
        from doclens.web_v2 import mcp_servers_store

        try:
            snapshot = mcp_servers_store.get_all_raw()
        except Exception as e:  # noqa: BLE001
            logger.warning("[mcp-client] 读取配置失败，本轮跳过: %s", e)
            return

        # 内置注册（2026-10-28 决议）：jimeng（即梦文生图）随 GUI 自动挂载，
        # 不在 mcp_servers.json（隐藏注册，对齐 VISION_* 内置能力先例）——
        # 未配 JIMENG_API_KEY 时工具直接缺席（agent 感知不到，省 token）。
        # 每轮现查配置：key 后配/删除 ≤ RECONCILE_INTERVAL 内自动生效。
        snapshot.extend(builtin_server_configs())

        by_id = {s.get("id"): s for s in snapshot}
        dirty = False

        # 收割：已删除的
        for server_id, conn in list(self._connections.items()):
            if server_id not in by_id:
                await self._reap(server_id, conn)
                dirty = True

        # 对账：新增 / 改动 / 未动
        for server_id, cfg in by_id.items():
            conn = self._connections.get(server_id)
            if cfg.get("enabled", True) is False:
                if conn is not None and conn.status != STATUS_DISABLED:
                    await self._reap(server_id, conn)
                    dirty = True
                    # 留一个 disabled 状态壳供轮询展示
                    shell = _ServerConnection(cfg)
                    shell.status = STATUS_DISABLED
                    self._connections[server_id] = shell
                # conn 已是 disabled 壳：无需每轮收割重建（旧行为会反复
                # reap 壳，纯属空转）；conn 为 None：不建连接，下方补壳
                continue
            if conn is None:
                self._spawn(server_id, cfg)
                dirty = True
            # disabled 壳 = 停用后遗留的状态壳；重新启用时必须重建连接
            #（指纹不含 enabled，单靠指纹比对发现不了 enable 翻转）
            elif conn.status == STATUS_DISABLED or conn.fingerprint() != _ServerConnection(cfg).fingerprint():
                logger.info("[mcp-client] 配置变更，重连: %s", cfg.get("name"))
                await self._reap(server_id, conn)
                self._spawn(server_id, cfg)
                dirty = True
            # failed 不再是终态：退避到期即自动重连（2026-12-14 修复）。
            # 旧行为下瞬时断流会让 server 永久下线，直到人工手动重连。
            elif conn.status == STATUS_FAILED and self._failed_retry_due(conn):
                logger.info(
                    "[mcp-client] 自动重连 %s（第 %d 次失败后退避 %ds 到期）",
                    cfg.get("name"), conn.retry_count,
                    int(_retry_backoff(conn.retry_count)),
                )
                # failed 协程正常已自然退出（异常在 _run_connection 内被吞并记状态），
                # 仍走 _reap 兜底：协程若卡在 SDK 清理里未退，收割能取消它，
                # 避免同一 server_id 叠两条连接。
                await self._reap(server_id, conn)
                # retry_count 继承：失败计数跨重建累积，成功时由 _run_connection 清零
                self._spawn(server_id, cfg, retry_count=conn.retry_count)
                # 工具表不变（failed 连接的工具早已在失败分支同步摘除），
                # 不置 dirty——避免每次退避重试刷一条「工具表已同步」INFO

        # disabled 且从未建连的补壳（轮询展示 disabled 状态）
        for server_id, cfg in by_id.items():
            if server_id not in self._connections and cfg.get("enabled", True) is False:
                shell = _ServerConnection(cfg)
                shell.status = STATUS_DISABLED
                self._connections[server_id] = shell

        if dirty:
            self._sync_runtime_tools()

    def _spawn(self, server_id: str, cfg: dict, retry_count: int = 0) -> None:
        """建连接并挂协程。``retry_count`` 继承上次失败计数（退避连续性）。"""
        conn = _ServerConnection(cfg)
        conn.retry_count = retry_count
        self._connections[server_id] = conn
        conn.task = asyncio.get_running_loop().create_task(
            self._run_connection(server_id, conn)
        )

    @staticmethod
    def _failed_retry_due(conn: "_ServerConnection") -> bool:
        """failed 连接是否已到自动重连时刻（退避到期）。

        failed_at 缺失（理论上不会发生）视为立即可重试——宁可多试一次，
        也不让 server 因时间戳缺失永久卡死。
        """
        if conn.failed_at is None:
            return True
        return (time.monotonic() - conn.failed_at) >= _retry_backoff(conn.retry_count)

    def _invalidate(self, server_id: str, conn: _ServerConnection,
                    tool_name: str, exc: BaseException) -> None:
        """handler 线程调用：把 ok 但会话已死的连接转 failed 并取消其协程。

        不等协程退出（handler 是同步阻塞路径，收割在 reconcile 侧兜底）；
        状态先置 failed，让进行中的其他调用立刻走不可用短路而非再撞一次。
        协程侧 CancelledError 分支据 ``conn.invalidated`` 补 failed_at /
        retry_count 并同步摘工具。
        """
        loop = self._loop
        task = conn.task
        if loop is None or task is None or task.done():
            return
        conn.invalidated = True
        conn.status = STATUS_FAILED
        conn.error = f"transport failure on call_tool({tool_name}): {_describe_error(exc)}"
        logger.warning(
            "[mcp-client] %s/%s 传输层失败且连接仍在，判定会话失效，转 failed 等待自动重连",
            conn.cfg.get("name"), tool_name,
        )
        try:
            loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:
            # loop 已关闭（停机中）：协程将随 loop 终止，无需处理
            pass

    async def _reap(self, server_id: str, conn: _ServerConnection) -> None:
        """收割单个连接：取消协程 + 等待退出（宽限 REAP_GRACE）。

        二次 cancel 后不放任：连接协程可能卡在 SDK 内部对 stdin 管道的
        同步 close（Windows 上 WriteFile 阻塞），task 永不 done → 底层
        httpx/anyio 流退栈交给 GC 终结器 → "async generator already
        executing" unraisable（2026-11-01 日志审计 51 次）。最终兜底：
        再等一个 REAP_GRACE（有界），把日志留给排查；无论结果如何都从
        连接表摘除（调用方语义不变）。
        """
        if conn.task is not None and not conn.task.done():
            conn.task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.shield(conn.task), timeout=REAP_GRACE
                )
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                if not conn.task.done():
                    conn.task.cancel()
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(conn.task), timeout=REAP_GRACE
                        )
                    except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                        logger.warning(
                            "[mcp-client] 连接协程二次取消后仍未退出"
                            "（底层流将由 GC 收尾，可能产生 unraisable 噪音）: %s",
                            conn.cfg.get("name"),
                        )
        self._connections.pop(server_id, None)
        logger.info("[mcp-client] 已收割: %s", conn.cfg.get("name"))

    async def _reap_all(self) -> None:
        for server_id in list(self._connections):
            conn = self._connections.get(server_id)
            if conn is not None:
                await self._reap(server_id, conn)

    # ---------- 连接协程（专属 loop 上常驻） ----------

    async def _run_connection(self, server_id: str, conn: _ServerConnection) -> None:
        """单个 server 的常驻协程：连接 → 拉工具 → 挂起直到被收割。"""
        cfg = conn.cfg
        name = cfg.get("name", server_id)
        try:
            async with self._open_transport(cfg) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(
                        session.initialize(), timeout=HANDSHAKE_TIMEOUT
                    )
                    conn.session = session
                    tools_result = await asyncio.wait_for(
                        session.list_tools(), timeout=HANDSHAKE_TIMEOUT
                    )
                    conn.tools = [
                        {
                            "name": t.name,
                            "description": t.description or "",
                            # SDK 侧 Tool 对象为 snake_case（wire 格式 inputSchema
                            # 仅出现在序列化 dict 中），缺 schema 时兜底空对象
                            "input_schema": (
                                t.input_schema
                                if isinstance(t.input_schema, dict)
                                else {"type": "object", "properties": {}}
                            ),
                        }
                        for t in tools_result.tools
                    ]
                    conn.status = STATUS_OK
                    conn.error = None
                    conn.failed_at = None
                    conn.retry_count = 0
                    if len(conn.tools) > MCP_MAX_TOOLS_PER_SERVER:
                        logger.warning(
                            "[mcp-client] %s 暴露 %d 个工具，超出上限 %d，截断",
                            name, len(conn.tools), MCP_MAX_TOOLS_PER_SERVER,
                        )
                        conn.tools = conn.tools[:MCP_MAX_TOOLS_PER_SERVER]
                    logger.info(
                        "[mcp-client] 已连接 %s（%s），注册 %d 个工具",
                        name, cfg.get("transport"), len(conn.tools),
                    )
                    self._sync_runtime_tools()
                    # 挂起等关闭（被 cancel 即退出上下文链，触发优雅关闭）
                    await conn._closed.wait()
        except asyncio.CancelledError:
            if conn.invalidated:
                # handler 判定会话失效后主动 zap（非 _reap 收割）：必须落
                # failed 状态，否则 reconcile 看不到 failed_at / retry_count，
                # 连接永久下线（2026-12-24 weixin 会话失效 401 事故）。
                conn.status = STATUS_FAILED
                conn.error = "session invalidated by client (transport error on call)"
                conn.session = None
                conn.tools = []
                conn.failed_at = time.monotonic()
                conn.retry_count += 1
                logger.warning(
                    "[mcp-client] 连接 %s 被客户端判定失效并取消（%ds 后自动重连）",
                    name, int(_retry_backoff(conn.retry_count)),
                )
                self._sync_runtime_tools()
            raise
        except Exception as e:  # noqa: BLE001
            conn.status = STATUS_FAILED
            # str(ExceptionGroup) 只给「(N sub-exception)」，子异常类型与消息全丢
            conn.error = _describe_error(e)
            conn.session = None
            conn.tools = []
            conn.failed_at = time.monotonic()
            conn.retry_count += 1
            logger.warning(
                "[mcp-client] 连接 %s 失败（第 %d 次，%ds 后自动重连）: %s\n%s",
                name, conn.retry_count, int(_retry_backoff(conn.retry_count)),
                conn.error, "".join(traceback.format_exception(e)),
            )
            self._sync_runtime_tools()

    def _open_transport(self, cfg: dict):
        """按 transport 构建连接上下文（async context manager）。"""
        transport = cfg.get("transport")
        if transport == "stdio":
            params = StdioServerParameters(
                command=cfg.get("command", ""),
                args=list(cfg.get("args") or []),
                env=dict(cfg.get("env") or {}) or None,
                cwd=cfg.get("cwd") or None,
                encoding="utf-8",
                encoding_error_handler="replace",
            )
            return stdio_client(params)
        if transport == "http":
            headers = dict(cfg.get("headers") or {}) or None
            client = create_mcp_http_client(headers=headers)

            class _HttpWithClient:
                """把预配置 headers 的 http client 喂给 streamable_http_client。"""

                def __init__(self, url: str, http_client):
                    self._url = url
                    self._http_client = http_client

                async def __aenter__(self):
                    self._cm = streamable_http_client(
                        self._url, http_client=self._http_client
                    )
                    return await self._cm.__aenter__()

                async def __aexit__(self, *exc):
                    try:
                        return await self._cm.__aexit__(*exc)
                    finally:
                        await self._http_client.aclose()

            return _HttpWithClient(cfg.get("url", ""), client)
        if transport == "sse":
            return sse_client(
                cfg.get("url", ""),
                headers=dict(cfg.get("headers") or {}) or None,
            )
        raise ValueError(f"未知传输类型: {transport}")

    # ---------- 工具注入 ----------

    def build_tool_injections(self) -> Tuple[List[dict], Dict[str, Any]]:
        """构建 (工具定义, handlers)，供注入 runtime（启动时 + reconcile 后）。"""
        tools: List[dict] = []
        handlers: Dict[str, Any] = {}
        with self._lock:
            conns = [c for c in self._connections.values() if c.status == STATUS_OK]
        for conn in conns:
            server_name = conn.cfg.get("name", "")
            for t in conn.tools:
                registered = tool_registered_name(server_name, t["name"])
                if registered in handlers:
                    logger.warning(
                        "[mcp-client] 工具名冲突，跳过重复项: %s", registered
                    )
                    continue
                tools.append({
                    "name": registered,
                    "description": (
                        f"{t['description']}\n(来自 MCP server: {server_name})"
                        if t["description"]
                        else f"来自 MCP server: {server_name}"
                    ).strip(),
                    "input_schema": t["input_schema"],
                })
                handlers[registered] = self._make_handler(conn, t["name"])
        return tools, handlers

    def _make_handler(self, conn: _ServerConnection, tool_name: str):
        """构建单个工具 handler：闭包绑定 server_id 与工具名，跨 loop 投递。

        handler 可能从 uvicorn loop（GUI chat）被调用——同步函数内经
        ``run_coroutine_threadsafe`` 投递到专属 loop 并阻塞等结果。
        planify streaming runner 对同步 handler 用 ``asyncio.to_thread``，
        因此阻塞等待不卡请求 loop。

        **按 server_id 现查连接表**，不闭包绑死建表时的 conn：自动重连会为
        同一 server_id 换新的 _ServerConnection 对象，进行中对话持的旧
        handler 若绑死旧对象，重连成功后仍然永远短路（2026-12-14 事故）。
        """
        server_name = conn.cfg.get("name", "")
        server_id = conn.cfg.get("id")

        def handler(**kwargs: Any) -> str:
            # 现查连接表：自动重连会为同一 server_id 换新 _ServerConnection 对象
            cur = self._connections.get(server_id) if server_id else None
            if cur is None:
                # 连接已从表中摘除（配置删除 / 收割中 / 重连间隙）——旧闭包对象
                # 的 session 已失效，绝不能再投递调用
                logger.warning(
                    "[mcp-client] 短路 %s/%s：连接已不在连接表中（已下线或收割中）",
                    server_name, tool_name,
                )
                return _unavailable_text(server_name, "removed")
            session = cur.session
            loop = self._loop
            if self._stop_requested.is_set() or loop is None:
                status = "stopped"
            elif session is None:
                status = cur.status
            else:
                status = None
            if status is not None:
                # 短路分支此前无日志——agent 持续撞墙在日志里完全隐形
                logger.warning(
                    "[mcp-client] 短路 %s/%s：连接不可用（状态 %s）",
                    server_name, tool_name, status,
                )
                return _unavailable_text(server_name, status)
            timeout = float(cur.cfg.get("timeout", 30))
            future = asyncio.run_coroutine_threadsafe(
                session.call_tool(tool_name, dict(kwargs)), loop
            )
            try:
                result = future.result(timeout=timeout + 5.0)
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "[mcp-client] 调用 %s/%s 失败: %s", server_name, tool_name,
                    _describe_error(e),
                )
                if isinstance(e, TimeoutError):
                    return (
                        f"Error: MCP server '{server_name}' 工具 {tool_name} 调用超时"
                        f"（{timeout:g}s 未返回）。请勿原样重试："
                        "缩小请求规模，或改用其他工具。"
                    )
                # 传输层失败 + 连接协程仍在 = 僵尸会话（服务端重启丢会话 /
                # 反代空闲切流 / token 轮换）：status 还是 ok，reconcile 永远
                # 不会重连。主动 zap，让退避重连接管（2026-12-24 weixin 401 事故）。
                if cur.status == STATUS_OK and is_transport_failure(e):
                    self._invalidate(server_name, cur, tool_name, e)
                if cur.status != STATUS_OK:
                    # 连接已掉线（协程侧已转 failed 并摘工具）——按不可用文案短路
                    return _unavailable_text(server_name, cur.status)
                return (
                    f"Error: MCP server '{server_name}' 工具 {tool_name} 调用失败：{e}。"
                    "请勿原样重试；先检查参数，或改用其他工具。"
                )
            return normalize_tool_result(result)

        return handler

    def _sync_runtime_tools(self) -> None:
        """把当前工具集原位同步进 runtime.tools / tool_handlers。

        原位更新（clear + extend）保引用不变——chat 每请求现读该 list，
        下一轮对话即生效；进行中对话已拷贝快照不受影响。
        """
        runtime = self._runtime
        if runtime is None:
            return
        tools, handlers = self.build_tool_injections()
        mcp_names = {t["name"] for t in tools}
        runtime.tools[:] = [
            t for t in runtime.tools if not str(t.get("name", "")).startswith("mcp__")
        ] + tools
        # handlers：去掉已下架的 mcp__ 前缀项，合并新项
        for name in [n for n in runtime.tool_handlers if str(n).startswith("mcp__")]:
            runtime.tool_handlers.pop(name, None)
        runtime.tool_handlers.update(handlers)
        logger.info("[mcp-client] runtime 工具表已同步（MCP 工具 %d 个）", len(mcp_names))

    # ---------- 状态查询 ----------

    def status_snapshot(self) -> List[dict]:
        """全部 server 的运行状态（供 API 轮询）。"""
        from doclens.web_v2 import mcp_servers_store

        out: List[dict] = []
        try:
            snapshot = mcp_servers_store.get_all_raw()
        except Exception as e:  # noqa: BLE001
            logger.warning("[mcp-client] 状态查询读配置失败: %s", e)
            snapshot = []
        snapshot.extend(builtin_server_configs())
        for cfg in snapshot:
            server_id = cfg.get("id")
            conn = self._connections.get(server_id)
            builtin = str(server_id or "").startswith(BUILTIN_ID_PREFIX)
            if conn is None or not cfg.get("enabled", True):
                out.append({
                    "server_id": server_id,
                    "status": (
                        STATUS_DISABLED
                        if not cfg.get("enabled", True)
                        else STATUS_CONNECTING
                    ),
                    "tool_count": 0,
                    "error": None,
                    "builtin": builtin,
                })
            else:
                out.append({
                    "server_id": server_id,
                    "status": conn.status,
                    "tool_count": len(conn.tools),
                    "error": conn.error,
                    "builtin": builtin,
                })
        return out

    def server_tools(self, server_id: str) -> Optional[List[dict]]:
        """单个 server 当前已拉取的工具清单（含注册名）；不存在返回 None。"""
        conn = self._connections.get(server_id)
        if conn is None:
            return None
        server_name = conn.cfg.get("name", "")
        return [
            {
                "name": t["name"],
                "description": t["description"],
                "registered_name": tool_registered_name(server_name, t["name"]),
            }
            for t in conn.tools
        ]

    def reconnect(self, server_id: str) -> bool:
        """手动重连：请求专属 loop 强制收割（下轮 reconcile 自动重建）。

        只要管理器在跑就受理（connecting / failed / ok 均可重连；
        配置不存在由 API 层先校验）。
        """
        if self._loop is None or not self._started.is_set():
            return False
        self._loop.call_soon_threadsafe(self._reconnect_async, server_id)
        return True

    def _reconnect_async(self, server_id: str) -> None:
        async def _do() -> None:
            conn = self._connections.get(server_id)
            if conn is not None:
                await self._reap(server_id, conn)
            # 下轮 _reconcile_once 会重建
        asyncio.get_running_loop().create_task(_do())


# 进程级单例（web_v2 deps 持有并管理生命周期）
_manager: Optional[McpClientManager] = None
_manager_lock = threading.Lock()


def get_mcp_client_manager() -> McpClientManager:
    """获取进程级 MCP client 管理器单例（未启动也可查询状态）。"""
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = McpClientManager()
        return _manager
