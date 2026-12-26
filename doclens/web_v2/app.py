"""Cortex Web v2 — FastAPI 应用入口。

`create_app()` 构造 FastAPI 实例；`launch_app()` 用 uvicorn 启动并同时
服务前端 SPA 静态文件（详见 Task 29）。
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from doclens import __version__ as CORTEX_VERSION
from planify import get_version as _planify_version
from treesearch import get_version as _treesearch_version
from doclens.web_v2.api.errors import register_error_handlers
from doclens.web_v2 import runtime_vitals
from doclens.web_v2.client_disconnect import exc_is_disconnect as _exc_is_disconnect

logger = logging.getLogger(__name__)

# 错误计数器随 app 模块导入安装（ADR-0037）：全局记录工厂计数
# ERROR/CRITICAL，早于 setup_logging 也能生效（basicConfig 不覆盖工厂）
runtime_vitals.install_error_counter()


# asyncio 连接重置降噪（AP-52）：浏览器刷新 RST 在途连接 → proactor 在
# _call_connection_lost 回调里对已死 socket shutdown() 抛 ConnectionResetError，
# asyncio 默认 handler 用 logger.error 记录——对端行为非服务端 bug，降为
# debug；其余异常维持默认 handler 行为。模块级定义：便于测试直接验证。
def _quiet_connection_reset(loop_: asyncio.AbstractEventLoop, context: dict) -> None:
    exc = context.get("exception")
    msg = str(context.get("message", ""))
    if exc is not None and _exc_is_disconnect(exc) and "connection_lost" in msg:
        # asyncio 默认 handler 也写 "asyncio" logger，这里保持同源降为 debug
        logging.getLogger("asyncio").debug(
            "client connection reset (normal): %s", msg, exc_info=exc,
        )
    else:
        loop_.default_exception_handler(context)


# 后端进程启动时刻（模块导入时）：/api/health 返回给关于弹窗——
# 测试者据此确认后端重启过（version 相同时仍有新旧进程之别）。
from datetime import datetime, timezone

_STARTED_AT = datetime.now(timezone.utc).isoformat(timespec="seconds")

STATIC_DIR = Path(__file__).parent / "static"

# 后端源码目录（editable/源码运行 = 仓库源码；pip 安装 = site-packages 副本）
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SOURCE_DIRS = [
    _REPO_ROOT / "doclens",
    _REPO_ROOT / "treesearch",
    _REPO_ROOT / "planify",
]
# 开发模式 = 源码树运行（仓库根有 pyproject.toml）。pip 安装的
# site-packages 副本无 pyproject → 发行版。关于页据此只显示版本号、
# 裁剪调试信息（前端构建 / bundle / 代码状态）。
_DEV_MODE = (_REPO_ROOT / "pyproject.toml").exists()


def is_dev_mode() -> bool:
    """源码树运行（仓库根有 pyproject.toml）= 开发模式；pip 安装 = 发行版。

    公开访问器（规则 2）：api/update.py 据此禁用自更新入口，不得 import ``_DEV_MODE``。
    """
    return _DEV_MODE


def _code_mtime() -> str:
    """后端 .py 源码的最后修改时间（doclens/treesearch/planify 全量扫描）。

    与启动时间对比即可回答「后端跑的是不是最新代码」：
    启动晚于修改 = 已加载；启动早于修改 = 改了代码没重启（editable
    install 改源码立即生效的前提是重启进程）。每次 health 请求实时
    扫描（~百个文件的 stat，ms 级），能反映打开关于页那一刻的状态。
    发行版（site-packages）mtime = 安装时刻，恒早于启动 → 恒为已加载。
    """
    latest = 0.0
    try:
        for d in _SOURCE_DIRS:
            for py in d.rglob("*.py"):
                m = py.stat().st_mtime
                if m > latest:
                    latest = m
    except OSError:
        pass
    if latest <= 0:
        return "?"
    return datetime.fromtimestamp(latest, tz=timezone.utc).isoformat(timespec="seconds")


def _enable_treesearch_console_logging() -> None:
    """gui 启动时让 treesearch 的 INFO+ 日志额外输出到 stderr（命令行可见）。

    setup_logging 默认 console_output=False，索引进度只写日志文件；这里为
    treesearch 单独挂一个控制台 handler，PST 解析等细粒度进度（如
    ``pst-extract progress ... N emails``、``Building indexes for N file(s)``）
    在命令行实时可见，不波及其他模块（uvicorn / 第三方库仍只进文件）。
    """
    import logging
    import sys

    ts_logger = logging.getLogger("treesearch")
    if any(getattr(h, "_cortex_ts_console", False) for h in ts_logger.handlers):
        return  # 幂等：launch_app 重复调用（如 Stop hook 自动重启）不重复挂 handler
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(logging.INFO)
    handler.setFormatter(
        logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    )
    handler._cortex_ts_console = True  # 标记防重复
    ts_logger.addHandler(handler)
    ts_logger.setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期：启动文件监控 + 视觉解析 worker + Git 同步 + MCP server，退出时停止。

    组件启动放后台线程、lifespan 立即 yield——bind 后立刻能 accept 请求。
    （旧版在事件循环上同步调 get_index_manager 等 20s+ 启动审计，百万语料
    下 socket 已监听但 accept 循环被堵死，浏览器无限转圈。）
    """
    import asyncio
    import threading
    from doclens.web_v2 import deps
    from doclens.web_v2.watch_broker import get_watch_broker

    # asyncio 连接重置降噪（AP-52，handler 见模块级 _quiet_connection_reset）
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(_quiet_connection_reset)

    # 先绑定事件循环，保证 start_watcher 的回调触发时 broadcast 可用
    get_watch_broker().bind(loop)
    # 自动化编排 worker（ADR-0138）：调度线程经主事件循环启停自动运行
    from doclens.web_v2 import automation_runner as _automation_runner
    _automation_runner.bind_loop(asyncio.get_running_loop())

    def _start_components() -> None:
        from pathlib import Path
        from doclens.web_v2.tmp_workspace import cleanup_all_tmp
        from doclens.web_v2.workdir_store import record_workdir
        runtime_port = getattr(app.state, "runtime_port", None)
        # 测试态旁路（2026-12-18 全量回归 7 failed 根因）：测试用
        # create_app() + TestClient 时无 runtime_port（只有 launch_app 会设）。
        # 此前 lifespan 仍起本线程 → get_index_manager() 对**真实工作目录**
        # 分钟级建库并持有 _idx_lock，线程不随 TestClient 退出——后续
        # test_deps_locks 全部卡在 with _idx_lock，且合跑耗时从 8s 暴涨到 4min。
        # 无端口 = 非启动入口，整段组件初始化跳过（登录闸门等路由层不受影响）。
        if runtime_port is None:
            logger.info("lifespan: no runtime_port (test/in-process) — skip component startup")
            return
        # 启动时清空 AI 会话临时工作区（.cortex/tmp/）——上轮运行残留的脚本/中间产物
        search_path = Path(deps.get_index_manager().search_path)
        cleanup_all_tmp(search_path)
        # LLM trace 过期清理（PLANIFY_LLM_TRACE > 0 天时；0/空 = 关闭 = 无操作）
        from planify.core.llm import cleanup_expired_traces_for_workdir
        cleanup_expired_traces_for_workdir(workdir=search_path)
        # 记录启动落点（ADR-0043 最近工作目录）
        record_workdir(search_path)
        # 实例注册（ADR-0069）：stdio 桥据此定位本 GUI。端口由 launch_app
        # 写进 app.state（发行版端口冲突会递增，故以实际值为准，不取 config 默认）。
        if runtime_port:
            try:
                from doclens import runtime_info

                runtime_info.register_instance(
                    int(runtime_port),
                    getattr(app.state, "runtime_host", "127.0.0.1"),
                    str(search_path),
                )
                logger.info("runtime instance registered: port=%s workdir=%s",
                            runtime_port, search_path)
            except Exception as e:  # noqa: BLE001
                logger.warning("runtime instance registration failed: %s", e)
        deps.start_watcher()
        deps.start_vision_worker()
        deps.start_diary_worker()
        deps.start_git_sync()
        deps.start_mcp_client()
        deps.start_automation_worker()
        # 数字员工（ADR-0070）：把上次进程退出时仍在进行中的派活补记为「已中断」
        try:
            from doclens.web_v2 import employee_runner

            n = employee_runner.mark_interrupted_on_startup()
            if n:
                logger.info("marked %d interrupted employee assignment(s) on startup", n)
        except Exception as e:  # noqa: BLE001
            logger.warning("mark interrupted assignments failed: %s", e)

    threading.Thread(target=_start_components, daemon=True).start()
    try:
        yield
    finally:
        # 实例注销（ADR-0069）：正常退出清登记条目，避免 stdio 桥选中死实例。
        try:
            runtime_port = getattr(app.state, "runtime_port", None)
            if runtime_port:
                from doclens import runtime_info

                runtime_info.unregister_instance(int(runtime_port))
        except Exception as e:  # noqa: BLE001
            logger.warning("runtime instance unregister failed: %s", e)
        deps.stop_mcp_client()
        deps.stop_automation_worker()
        deps.stop_git_sync()
        deps.stop_diary_worker()
        deps.stop_vision_worker()
        deps.stop_watcher()


def create_app() -> FastAPI:
    """构造 FastAPI 应用（注册路由、错误处理器、静态文件）。

    登录闸门按**请求来源 IP** 判定（见 ``auth_gate``），与绑定地址无关；
    监听地址由 ``launch_app`` 的 ``uvicorn.run(host=...)`` 负责。

    实例注册（ADR-0069）：端口/绑定地址由 ``launch_app`` 写进
    ``app.state``，lifespan 启动时据此登记到机器级实例注册表——stdio 桥
    需要它定位 GUI。测试用 ``create_app()`` 直接构造时无端口，不登记。
    """
    app = FastAPI(title="Cortex", version=CORTEX_VERSION, lifespan=lifespan)

    # 错误处理
    register_error_handlers(app)

    # HTTP 压缩（2026-11-17）：前端产物此前无压缩中间件，首屏主包
    # 1.28 MB 原始传输（浏览器不会自压 JS）。gzip 后 ~350 KB。
    # **注册在 swap/auth 之前 = 最内层**：Starlette 的 add_middleware 是
    # `insert(0, ...)`，后注册者最外层。auth 必须是最外层（AP-33：
    # 否则切换窗口内未登录 LAN 客户端拿到 503 而非 401）——gzip 插到
    # 最内层既保住该不变量，静态文件照常压缩（auth/swap 只拦 /api/*，
    # /assets/* 直通到路由层，仍经 gzip 压缩）。
    # 排除项：text/event-stream（SSE 流必须逐字透传，Starlette 默认已排除）、
    # font/woff(2)（已压缩格式，二次压收益为负）——静态目录里 .woff/.ttf
    # 落 application/octet-stream，显式排除。
    from starlette.middleware.gzip import GZipMiddleware
    app.add_middleware(
        GZipMiddleware,
        minimum_size=1024,          # 小于 1 KB 不压（压缩头开销 > 收益）
        compresslevel=6,            # level 9 仅多省 0.5% 但慢 74%（实测 42ms vs 73ms）
        exclude_content_types=(
            "text/event-stream",     # SSE——流式响应必须逐字透传
            "font/woff",
            "font/woff2",
            "application/octet-stream",  # 静态目录里 .woff/.ttf 落此类型
        ),
    )

    # 切换窗口 503（ADR-0043）。**先注册 = 内层**：Starlette 的
    # `add_middleware` 是 `user_middleware.insert(0, ...)`，后注册者在最外层、
    # 先执行（AP-33）。auth 必须在外层，否则切换窗口内未登录的 LAN 客户端
    # 会拿到带目标路径的 503，401 永远不出现。
    from doclens.web_v2.swap_middleware import register_swap_middleware
    register_swap_middleware(app)
    # 登录闸门（外层；须在 router 注册前；只拦 /api/*，豁免 /api/health 与 /api/auth/*）
    from doclens.web_v2.auth_middleware import register_auth_middleware
    register_auth_middleware(app)

    # API 路由（后续任务逐步挂载）
    from doclens.web_v2.api import auth
    app.include_router(auth.router, prefix="/api")
    from doclens.web_v2.api import workdir
    app.include_router(workdir.router, prefix="/api")
    from doclens.web_v2.api import search
    app.include_router(search.router, prefix="/api")
    from doclens.web_v2.api import preview
    app.include_router(preview.router, prefix="/api")
    from doclens.web_v2.api import preview_assets
    app.include_router(preview_assets.router, prefix="/api")
    from doclens.web_v2.api import preview_mutations
    app.include_router(preview_mutations.router, prefix="/api")
    from doclens.web_v2.api import pst
    app.include_router(pst.router, prefix="/api")
    from doclens.web_v2.api import sessions
    app.include_router(sessions.router, prefix="/api")
    from doclens.web_v2.api import status
    app.include_router(status.router, prefix="/api")
    from doclens.web_v2.api import chat
    app.include_router(chat.router, prefix="/api")
    from doclens.web_v2.api import ask
    app.include_router(ask.router, prefix="/api")
    from doclens.web_v2.api import config
    app.include_router(config.router, prefix="/api")
    from doclens.web_v2.api import probe_jimeng
    app.include_router(probe_jimeng.router, prefix="/api")
    from doclens.web_v2.api import presets
    app.include_router(presets.router, prefix="/api")
    from doclens.web_v2.api import files
    app.include_router(files.router, prefix="/api")
    from doclens.web_v2.api import archive
    app.include_router(archive.router, prefix="/api")
    from doclens.web_v2.api import grep
    app.include_router(grep.router, prefix="/api")
    from doclens.web_v2.api import watch
    app.include_router(watch.router, prefix="/api")
    from doclens.web_v2.api import reindex
    app.include_router(reindex.router, prefix="/api")
    from doclens.web_v2.api import diary
    app.include_router(diary.router, prefix="/api")
    from doclens.web_v2.api import vision
    app.include_router(vision.router, prefix="/api")
    from doclens.web_v2.api import skills
    app.include_router(skills.router, prefix="/api")
    from doclens.web_v2.api import mcp
    app.include_router(mcp.router, prefix="/api")
    from doclens.web_v2.api import git
    app.include_router(git.router, prefix="/api")
    from doclens.web_v2.api import translate
    app.include_router(translate.router, prefix="/api")
    from doclens.web_v2.api import employees
    app.include_router(employees.router, prefix="/api")
    from doclens.web_v2.api import automation
    app.include_router(automation.router, prefix="/api")
    from doclens.web_v2.api import update
    app.include_router(update.router, prefix="/api")
    from doclens.web_v2.api import network
    app.include_router(network.router, prefix="/api")

    @app.get("/api/health")
    async def health():
        return {
            "ok": True,
            "version": CORTEX_VERSION,
            # 内置框架 / 索引引擎版本（关于弹窗显示）：各包公开接口
            # get_version()——返回源码常量 __version__，与上面 version 同源
            "planify_version": _planify_version(),
            "treesearch_version": _treesearch_version(),
            "dev": _DEV_MODE,
            # 运行情况（ADR-0037）：所有模式可见；错误数=本次运行累计
            "runtime": runtime_vitals.snapshot(),
            # 调试字段仅开发模式返回（发行版 mtime=安装时刻，无意义）
            **({"started_at": _STARTED_AT, "code_mtime": _code_mtime()} if _DEV_MODE else {}),
        }

    def _no_cache_file_response(request: Request, path: Path, media_type: str) -> Response:
        """HTML / SW / manifest 等「入口文档」的协商缓存（2026-12-26）。

        此前这些路由裸 ``FileResponse``——响应只有 ETag/Last-Modified 而无
        Cache-Control，浏览器按启发式 freshness（10% × age）缓存，部署新版后
        用户可能长时间拿到旧 index.html → 引用旧 hash bundle，整页旧版。
        固定为 ``no-cache``：每次都带 If-None-Match 回源协商，命中返 304
        （省 body 不省请求）；换文件后 ETag 变化即拿新版。FileResponse 自身
        不做 304 判定（那是 StaticFiles 的职责），协商在此补齐。
        /assets/* 带 hash，走另一套 ``immutable`` 长缓存（见 _HashedStaticFiles）。
        """
        resp = FileResponse(
            path, media_type=media_type, stat_result=path.stat(),
            headers={"Cache-Control": "no-cache"},
        )
        inm = request.headers.get("if-none-match")
        if inm and inm == resp.headers.get("etag"):
            return Response(status_code=304, headers={"Cache-Control": "no-cache", "ETag": inm})
        return resp

    # 前端 SPA 静态文件（仅当 static/ 存在时挂载；详见 Task 29）
    assets_dir = STATIC_DIR / "assets"
    if assets_dir.exists():
        from fastapi.staticfiles import StaticFiles

        class _HashedStaticFiles(StaticFiles):
            """Vite 产物文件名带内容 hash → 内容变则 URL 变，可永久缓存。

            cache-first 的 SW（sw.js）与浏览器 HTTP 缓存都依赖此语义；不加头
            时浏览器启发式缓存时长不可控（可能很短，反复回源 1.5 MB 主包）。
            """

            def file_response(self, full_path: str, *args, **kwargs):
                resp = super().file_response(full_path, *args, **kwargs)
                # Starlette 此处传字符串路径；public/ 下固定名称的文件不走
                # immutable：内容更新 URL 不变。其他 assets 由 Vite 以内容 hash 命名。
                resp.headers["Cache-Control"] = (
                    "public, max-age=31536000, immutable"
                    if Path(full_path).name != "app_icon.svg" else "no-cache"
                )
                return resp

        app.mount("/assets", _HashedStaticFiles(directory=assets_dir), name="assets")

    @app.get("/manifest.webmanifest")
    async def _manifest(request: Request):
        m = STATIC_DIR / "manifest.webmanifest"
        if m.exists():
            return _no_cache_file_response(request, m, "application/manifest+json")
        return JSONResponse(status_code=404, content={"code": "MANIFEST_MISSING"})

    @app.get("/favicon.ico")
    async def _favicon(request: Request):
        """项目图标（Project Icon）：数据目录下约定文件 ``favicon.svg``。

        存在即原字节直出（不转 ico / 不缩放）；不存在回退产品内置图标。
        不在 /api/ 下——auth/swap 中间件天然放行，登录页也有图标。
        每次请求实时解析当前工作目录：热切换后下一请求自动跟随新目录。
        缓存 no-cache + ETag：换文件后刷新即生效（命中协商返 304）。
        """
        try:
            from doclens.config import data_dirname
            from doclens.web_v2.deps import get_config

            svg = Path(get_config().search_path) / data_dirname() / "favicon.svg"
        except Exception:
            svg = None
        if svg is not None and svg.is_file():
            return _no_cache_file_response(request, svg, "image/svg+xml")
        builtin = STATIC_DIR / "assets" / "app_icon.svg"
        if builtin.is_file():
            # 不 302 到固定静态 URL：PWA manifest 也直接引用 app_icon.svg，
            # 该固定资源统一 no-cache + SW network-first，换标后协商即生效。
            return _no_cache_file_response(request, builtin, "image/svg+xml")
        return JSONResponse(status_code=404, content={"code": "FAVICON_MISSING"})

    @app.get("/sw.js")
    async def _sw(request: Request):
        p = STATIC_DIR / "sw.js"
        if p.exists():
            return _no_cache_file_response(request, p, "application/javascript")
        return JSONResponse(status_code=404, content={"code": "SW_MISSING"})

    @app.get("/jsbridge.js")
    async def _jsbridge():
        """NexBox JSBridge 封装（public/ 拷入 static/ 根的全局脚本）。

        必须显式路由：否则落进 SPA fallback 返回 index.html（text/html），
        浏览器当 JS 解析静默失败，window.jsbridge 永不出现。
        """
        p = STATIC_DIR / "jsbridge.js"
        if p.exists():
            return FileResponse(p, media_type="application/javascript")
        return JSONResponse(status_code=404, content={"code": "JSBRIDGE_MISSING"})

    @app.get("/{full_path:path}")
    async def spa(full_path: str, request: Request):
        """SPA fallback：所有非 /api 路径都返回 index.html（若存在）。

        协商缓存（no-cache + 304）：部署新版后浏览器下次导航即拿新 HTML；
        命中返 304 省 body。
        """
        index = STATIC_DIR / "index.html"
        if index.exists():
            return _no_cache_file_response(request, index, "text/html")
        return JSONResponse(
            status_code=404,
            content={"code": "FRONTEND_NOT_BUILT", "detail": "前端未构建，请先 vite build"},
        )

    return app


def _port_listener_pids_win(port: int) -> list[str]:
    """Windows：占用端口的监听进程 PID 列表（去重，仅 Listen 态）。"""
    import os
    import subprocess

    ps_path = os.path.expandvars(r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
    result = subprocess.run(
        [ps_path, "-Command",
         f"(Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue).OwningProcess"],
        capture_output=True, text=True
    )
    return list({ln.strip() for ln in result.stdout.strip().split("\n") if ln.strip().isdigit()})


def _kill_port_process(port: int) -> bool:
    """杀掉占用指定端口（Listen 态）的进程——**按端口定位，不看进程名**。

    端口是 start-app 按本 worktree 算出的专属监听口（CORTEX_WEB_PORT + N），
    能占住它的就是需要清理的旧实例；进程名校验不可靠（doclens 同时也是
    AI agent 的名字，按名匹配会误伤），2026-10-08 复议后回退名校验、
    仅保留 Listen 态收紧。
    """
    import subprocess
    import sys

    try:
        # Windows: 使用 PowerShell 查找并杀死进程
        if sys.platform == "win32":
            import os
            pids = _port_listener_pids_win(port)
            if not pids:
                return False
            for pid in pids:
                subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
            return True

        # macOS: 使用 lsof 查找并杀死进程
        elif sys.platform == "darwin":
            result = subprocess.run(
                ["lsof", "-t", "-i", f":{port}"],
                capture_output=True, text=True
            )
            if not result.stdout.strip():
                return False

            for pid in result.stdout.strip().split("\n"):
                if pid.isdigit():
                    subprocess.run(["kill", "-9", pid], capture_output=True)
            return True

        # Linux: 使用 lsof 或 ss 查找并杀死进程
        else:
            result = subprocess.run(
                ["lsof", "-t", "-i", f":{port}"],
                capture_output=True, text=True
            )
            if not result.stdout.strip():
                # 尝试用 ss (部分 Linux 发行版没有 lsof)
                result = subprocess.run(
                    ["ss", "-tlnp", f"sport = :{port}"],
                    capture_output=True, text=True
                )
                if not result.stdout.strip():
                    return False
                # 解析 ss 输出获取 PID
                for line in result.stdout.strip().split("\n"):
                    if f":{port}" in line and "pid=" in line:
                        pid = line.split("pid=")[1].split(",")[0]
                        subprocess.run(["kill", "-9", pid], capture_output=True)
                return True

            for pid in result.stdout.strip().split("\n"):
                if pid.isdigit():
                    subprocess.run(["kill", "-9", pid], capture_output=True)
            return True

    except Exception:
        return False


def _port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """探测端口是否已有 Listen 态占用（发行版递增端口的前置判定）。"""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host if host not in ("0.0.0.0", "") else "127.0.0.1", port)) == 0


def _find_free_port(start: int, host: str, max_tries: int = 20) -> int:
    """从 start 起递增找第一个空闲端口（发行版端口冲突策略）。"""
    for offset in range(max_tries):
        candidate = start + offset
        if not _port_in_use(candidate, host):
            return candidate
    raise RuntimeError(f"端口 {start}~{start + max_tries - 1} 均被占用，无法启动")


def launch_app(port: int = 7860, host: str = "127.0.0.1", share: bool = False) -> None:
    """启动 FastAPI + uvicorn，并自动打开浏览器。

    `share` 参数保留向后兼容，但 v2 不再支持公网分享。

    端口冲突策略按发行通道分野（2026-10-14）：
    - 开发版（editable/源码，start-app 按 worktree 算专属端口）：杀占用者
      复用原端口——占住专属口的几乎必然是本 worktree 的旧实例。
    - 发行版（site-packages，用户可能并行跑多个知识库实例，或 8000 被
      无关服务占用）：不杀进程，从基准端口递增找第一个空闲口启动，
      终端显著打印实际端口。

    先索引后开浏览器（ADR-0018）：启动即后台线程跑索引（终端进度 +
    tqdm ETA），完成后才打开浏览器；索引失败仍开浏览器（应用可用、
    可看 status 排查）+ 终端警告。期间进来的 HTTP 请求在
    get_index_manager 的 join 上挂起等待。
    """
    if share:
        import warnings
        warnings.warn("`--share` 在 v2 中不再支持；请用 `--host 0.0.0.0` 暴露局域网。")

    # treesearch 进度日志（含 PST 邮件级细粒度进度）输出到命令行 stderr
    _enable_treesearch_console_logging()

    import os
    import threading
    import webbrowser

    import uvicorn

    from doclens.config import is_installed_mode
    if is_installed_mode():
        # 发行版：端口被占不杀进程，递增找空闲口（用户机器上的占用者未必
        # 是 doclens——8000 被其他服务占用是常态，杀了就是事故）
        if _port_in_use(port, host):
            new_port = _find_free_port(port + 1, host)
            print(f"[端口 {port} 已被占用，改用 {new_port}]", flush=True)
            port = new_port
    else:
        # 开发版：尝试清理占用端口的进程（start-app 算出的 worktree 专属口）
        _kill_port_process(port)

    app = create_app()
    # 实例注册（ADR-0069）：stdio 桥据此定位本 GUI。登记**实际**端口
    # （发行版端口冲突时会递增，config 默认值不是监听值）。
    app.state.runtime_port = int(port)
    app.state.runtime_host = host
    url = f"http://localhost:{port}" if host in ("127.0.0.1", "0.0.0.0") else f"http://{host}:{port}"

    # CORTEX_NO_BROWSER=1 时不弹浏览器（供 Stop hook 自动重启使用，避免反复弹窗）
    open_browser = not os.environ.get("CORTEX_NO_BROWSER")

    # Linux 无头环境（无 DISPLAY / WAYLAND_DISPLAY）自动跳过：图形浏览器
    # 不存在，webbrowser/xdg-open 会回落到文本浏览器（lynx/w3m）——在
    # 当前终端把 Web UI 当文本页面打开，劫持终端。Windows/macOS 不检查
    # （总有图形会话）；SSH 无头服务器从此无需手动设 CORTEX_NO_BROWSER。
    import sys
    if open_browser and sys.platform.startswith("linux") and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        print("[无图形会话，跳过浏览器自动打开：http://%s:%s]" % (host, port))
        open_browser = False

    def _verify_gui_ready() -> bool:
        """实测用户链路：SPA 根页 + files 列表 + status 均 200 才算真可用。

        横幅/开浏览器以此为准——不是「我认为好了」，是探针真打通过
        （浏览器打开后加载的就是这三个东西：页面本身、文件列表、状态栏）。
        标准库 http.client（不引依赖），每个探针最多 5 次 × 10s 超时。
        """
        import http.client
        probe_host = "127.0.0.1" if host in ("127.0.0.1", "0.0.0.0", "") else host
        probes = ("/", "/api/files/list?path=&limit=1", "/api/status")
        for path in probes:
            for _attempt in range(5):
                try:
                    conn = http.client.HTTPConnection(probe_host, port, timeout=10)
                    conn.request("GET", path)
                    status = conn.getresponse().status
                    conn.close()
                    if status == 200:
                        break
                except OSError:
                    pass
                import time as _time
                _time.sleep(1)
            else:
                print(f"[就绪探针失败: GET {path} 未在重试内返回 200]", flush=True)
                return False
        return True

    def _startup_index_then_open_browser() -> None:
        """后台线程：先建索引（增量/全量），实测就绪后开浏览器（ADR-0018）。

        就绪 = 审计 + 预热 + 探针实测（files/status 均 200）。
        """
        from doclens.web_v2 import deps
        try:
            # get_index_manager 内部完成 load_or_build_index 并发布单例；
            # 期间进来的 HTTP 请求在同函数的锁 + join 上挂起等待
            mgr = deps.get_index_manager()
            # 预热 /api/status 的文件统计缓存（50 万语料首次全量 stat ~20s，
            # 不预热则用户打开页面的首个 status 请求承担这次耗时）
            try:
                mgr.file_stats()
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            print(f"\n[警告] 启动索引失败: {e}（请查看日志排查）\n", flush=True)
            return
        # 实测验证后才宣布就绪——横幅即承诺：文件列表/搜索/对话此刻全部可用
        if _verify_gui_ready():
            print(f"\n[GUI 就绪: {url} — 已实测验证可用，浏览器即将打开]\n", flush=True)
            if open_browser:
                threading.Timer(1.0, lambda: webbrowser.open(url)).start()
        else:
            print(f"\n[警告: GUI 未能在预期时间内就绪（{url}），浏览器暂不打开——请查看日志排查]\n", flush=True)

    threading.Thread(target=_startup_index_then_open_browser, daemon=True).start()
    # INFO 日志带时间戳（uvicorn 默认无时间戳，百万语料启动窗口里无法对时序）
    log_config = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {
                "format": "%(asctime)s | %(levelname)s | %(message)s",
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
            "access": {
                "format": "%(asctime)s | %(levelname)s | %(message)s",
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
        },
        "handlers": {
            "default": {"class": "logging.StreamHandler", "formatter": "default", "stream": "ext://sys.stderr"},
            "access": {"class": "logging.StreamHandler", "formatter": "access", "stream": "ext://sys.stdout"},
        },
        "loggers": {
            "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"handlers": ["default"], "level": "INFO", "propagate": False},
            "uvicorn.access": {"handlers": ["access"], "level": "INFO", "propagate": False},
        },
    }
    # 显式 Server 而非 uvicorn.run()（ADR-0139 自更新）：/api/update/prepare 要让
    # 进程**自行优雅退出**（lifespan 收尾、worker 停止、会话落盘），需要拿到
    # server 实例置 should_exit；uvicorn.run() 内部构造后即丢弃引用。
    config = uvicorn.Config(app, host=host, port=port, log_config=log_config)
    server = uvicorn.Server(config)
    app.state.uvicorn_server = server
    server.run()
