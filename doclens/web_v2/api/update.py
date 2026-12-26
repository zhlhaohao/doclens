"""应用自更新 API（ADR-0139）——三个端点，**只对发行版生效**。

- ``GET  /api/update/check`` ：查 PyPI（按已装版本判渠道）→ ``{current, latest,
  channel, has_update, error}``。零副作用。
- ``POST /api/update/apply`` ：写 pending 状态 + 拉起独立更新器，返回 ``accepted``。
  **本进程随后被更新器终止**——前端拿到 202 即切遮罩，不再依赖本进程。
- ``POST /api/update/prepare``：更新器 → 其他实例的握手（token 验证）。实例自报
  ``{port, workdir, busy}`` 并**自行** ``server.should_exit`` 优雅退出。

设计红线：GUI 进程内不跑 pip（Windows ``.pyd`` 锁 → 半升级）；状态文件是
更新器与新进程之间的唯一契约，不靠本进程的内存推进度。
"""
import asyncio
import logging
import os
import sys
import threading
import time
from dataclasses import asdict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from doclens import updater
from doclens.web_v2.api.errors import CortexAPIError

logger = logging.getLogger(__name__)
router = APIRouter()


def _installed_only() -> None:
    from doclens.config import is_installed_mode
    from doclens.web_v2.app import is_dev_mode

    if is_dev_mode() or not is_installed_mode():
        raise CortexAPIError(404, "UPDATE_NOT_AVAILABLE", "仅 pip 安装的发行版支持在线更新")
    # 容器内 pip 升级无意义（重建镜像才是正解，ADR-0139 §7）
    if os.path.exists("/.dockerenv") or os.environ.get("KUBERNETES_SERVICE_HOST"):
        raise CortexAPIError(404, "UPDATE_NOT_AVAILABLE",
                             "容器部署不支持在线更新，请重新拉取镜像")


def _workdir() -> str:
    """实例工作目录（relaunch 的 -C 参数）：已发布的索引单例 search_path；
    拿不到（启动早期/测试态）回退 config.search_path，再回退 cwd。
    **不触发建库**（try_get 而非 get——apply 端点不能被分钟级建库卡住）。"""
    try:
        from doclens.web_v2 import deps

        idx = deps.try_get_index_manager()
        if idx is not None:
            return str(idx.search_path)
        return str(deps.get_config().search_path)
    except Exception:  # noqa: BLE001
        return os.getcwd()


def _busy_summary() -> dict:
    """在途工作摘要：对话生成数 / 员工派活数（prepare 自报给更新器留档）。"""
    out = {"chat": 0, "employees": 0}
    try:
        from doclens.web_v2 import chat_runner, employee_runner

        out["chat"] = chat_runner.active_count()
        out["employees"] = employee_runner.active_count()
    except Exception:  # noqa: BLE001
        pass
    return out


class UpdateApplyRequest(BaseModel):
    target: str = Field(..., min_length=1, description="目标版本（check 返回的 latest）")


class PrepareRequest(BaseModel):
    token: str = Field(..., min_length=1)


@router.get("/update/check")
async def check_update() -> dict:
    """查 PyPI 最新版。网络失败落 ``error``，HTTP 仍 200（「查不到」不是服务错误）。

    返回值必须是 dict 而非 dataclass：FastAPI 按返回注解做 response 校验，
    dataclass 会被 ``ResponseValidationError`` 拒成 500（2026-12-24 dev31 真机踩坑——
    单测直接 asyncio.run 调函数绕过了序列化层，没抓到）。
    """
    _installed_only()
    from doclens import __version__

    # urlopen 是阻塞调用 → 线程池，别堵事件循环
    chk = await asyncio.to_thread(updater.check_latest, __version__)
    return chk.to_dict()


@router.post("/update/apply", status_code=202)
async def apply_update(request: Request, body: UpdateApplyRequest) -> JSONResponse:
    """拉起独立更新器。202 Accepted：更新在别的进程异步进行，本进程即将退出。"""
    _installed_only()
    # 二次校验目标版本与渠道一致——前端传来的 target 不可信（可能手改）
    chk = await asyncio.to_thread(updater.check_latest, updater._installed_version())  # noqa: SLF001
    if chk.error:
        raise CortexAPIError(502, "UPDATE_CHECK_FAILED", f"无法连接 PyPI：{chk.error}")
    if not chk.has_update or chk.latest != body.target:
        raise CortexAPIError(409, "UPDATE_TARGET_MISMATCH",
                             f"目标版本与 PyPI 不一致（当前 {chk.current}，最新 {chk.latest}）")
    # 安装级互斥：锁文件 + 状态文件双判——锁 fresh 且状态也是 fresh pending 才算
    # 「另一实例正在升级」；锁残留但状态 stale/none = 上次 agent 中途死了，清锁放行
    from doclens.update_agent import lock_path

    lp = lock_path(updater.state_dir())
    if lp.exists():
        st = updater.read_state()
        fresh_pending = (st is not None and st.status == "pending"
                         and time.time() - st.started_at < 15 * 60)
        if fresh_pending:
            raise CortexAPIError(409, "UPDATE_IN_PROGRESS", "另一个实例正在升级，请稍候")
        try:
            lp.unlink()
            logger.info("update: removed orphan install lock (state=%s)", st.status if st else "none")
        except OSError:
            pass

    port = getattr(request.app.state, "runtime_port", None)
    host = getattr(request.app.state, "runtime_host", "127.0.0.1")
    if not port:
        raise CortexAPIError(500, "UPDATE_NO_PORT", "实例未登记端口，无法重启")
    workdir = _workdir()
    res = await asyncio.to_thread(
        updater.spawn_agent, target=body.target, channel=chk.channel,
        pid=os.getpid(), port=int(port), workdir=workdir, host=host,
    )
    return JSONResponse(status_code=202, content={
        "ok": True, "accepted": True, **res,
        "hint": "更新器已启动，本实例即将重启；进度见关于弹窗遮罩",
    })


@router.post("/update/prepare")
async def prepare_update(request: Request, body: PrepareRequest) -> dict:
    """更新器握手：验证 token → 自报 port/workdir → 延迟 1s 自行优雅退出。

    延迟是为了先把响应发回去（更新器要靠它收集 relaunch 清单）；1s 后
    ``server.should_exit=True``，uvicorn 走 lifespan 收尾（worker 停止、
    实例注销）。**不验证通过就什么都不做**——防止任意客户端把实例骗退。
    """
    _installed_only()
    st = updater.read_state()
    if not st or st.status != "pending" or not st.token or st.token != body.token:
        raise CortexAPIError(403, "UPDATE_PREPARE_REJECTED", "token 不匹配")
    port = getattr(request.app.state, "runtime_port", None)
    workdir = _workdir()
    busy = _busy_summary()
    logger.info("update prepare accepted: port=%s workdir=%s busy=%s", port, workdir, busy)

    def _self_exit() -> None:
        time.sleep(1.0)
        srv = getattr(request.app.state, "uvicorn_server", None)
        if srv is not None:
            logger.warning("update: shutting down for upgrade (should_exit)")
            srv.should_exit = True
        else:
            logger.error("update: no uvicorn_server on app.state; cannot self-exit")

    threading.Thread(target=_self_exit, daemon=True).start()
    return {"ok": True, "pid": os.getpid(), "port": int(port or 0), "workdir": workdir,
            "busy": busy, "argv": list(sys.argv),
            # dev 标志给更新器：源码树实例（同解释器但跑源码）不该被杀/重启
            "dev": is_dev_mode()}


@router.get("/update/result")
async def update_result() -> dict:
    """重启后的对账：读状态文件。``pending`` 且 started_at 超过 15 分钟 → stale。

    stale 同时清掉残留锁（更新器中途死了锁不会走 finally），否则下次点升级被
    ``UPDATE_IN_PROGRESS`` 挡 30 分钟（2026-12-24 dev33 真机：agent 自杀后锁残留）。
    """
    _installed_only()
    st = updater.read_state()
    if st is None:
        return {"status": "none"}
    d = asdict(st)
    # 握手 token 只给更新器用，不对前端暴露（拿到它就能 POST prepare 让实例退出）
    d.pop("token", None)
    if st.status == "pending" and time.time() - st.started_at > 15 * 60:
        d["status"] = "stale"
        try:
            from doclens.update_agent import lock_path

            lock_path(updater.state_dir()).unlink(missing_ok=True)
        except OSError:
            pass
    return d
