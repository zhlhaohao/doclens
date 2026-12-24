"""应用自更新（ADR-0139）：检测 / 状态文件 / 安装级锁 / 拉起独立更新器。

**GUI 进程内绝不跑 pip**：Windows 下运行中进程映射着 site-packages 里的
``.pyd``/``.dll``，pip 覆盖会 ``PermissionError`` 落成半升级（本机实证
``~oclens-1.2.95.dist-info`` 残留）。流程固定为：

1. ``check_latest()`` —— 查 PyPI JSON，按**已装版本是否预发布**决定渠道
   （dev 跟 dev、正式跟正式，不提供手动切换）；
2. 用户确认后 ``POST /api/update/apply`` 写状态文件 → ``spawn_agent()``
   以 ``sys.executable -m doclens.update_agent`` 拉起**脱离父进程**的更新器；
3. 更新器（``doclens/update_agent.py``）负责：安装级互斥锁 → 通知全部同
   安装实例优雅退出（超时强杀）→ pip → relaunch 全部实例。

本模块只被 GUI 进程 import 的那部分（检测/状态/拉起）；真正动文件系统的
逻辑全在 update_agent，保证测试与开发态都零副作用。
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional
from urllib.request import Request, urlopen

from packaging.version import InvalidVersion, Version

logger = logging.getLogger(__name__)

PYPI_JSON_URL = "https://pypi.org/pypi/doclens/json"
#: 查询超时（秒）：PyPI 偶发慢响应，更新检查不能拖住关于弹窗
CHECK_TIMEOUT_SEC = 6.0
#: 状态文件名（数据目录下，全局级而非 workdir 级）
STATE_FILENAME = "update_state.json"
STATE_VERSION = 1


# ---------------------------------------------------------------------------
# 渠道判定
# ---------------------------------------------------------------------------

def channel_for(version: str) -> str:
    """已装版本是预发布（dev/rc/a/b）→ ``dev`` 渠道；否则 ``stable``。

    PEP 440 ``1.2.126.dev30 < 1.2.126 < 1.2.127``：dev 渠道取全量最大值
    不会漏掉更高的稳定版；stable 渠道排除全部预发布。
    """
    try:
        return "dev" if Version(version).is_prerelease else "stable"
    except InvalidVersion:
        return "stable"


def pick_latest(versions: list[str], channel: str) -> Optional[str]:
    """按渠道从 PyPI 版本列表里取最大值；无法解析的条目忽略。

    stable 渠道排除预发布；dev 渠道取全量（预发布 + 稳定）最大值。
    """
    best: Optional[Version] = None
    for raw in versions:
        try:
            v = Version(raw)
        except InvalidVersion:
            continue
        if channel == "stable" and v.is_prerelease:
            continue
        if best is None or v > best:
            best = v
    return str(best) if best is not None else None


@dataclass
class UpdateCheck:
    current: str
    latest: Optional[str]
    channel: str
    has_update: bool
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


def check_latest(current: str, *, url: str = PYPI_JSON_URL,
                 timeout: float = CHECK_TIMEOUT_SEC) -> UpdateCheck:
    """查 PyPI 取目标版本。网络/解析失败不抛，落 ``error`` 字段由前端呈现。"""
    channel = channel_for(current)
    try:
        req = Request(url, headers={"Accept": "application/json",
                                    # 显式 UA：PyPI 对空 UA 偶发 403
                                    "User-Agent": f"doclens-self-update/{current}"})
        with urlopen(req, timeout=timeout) as resp:
            data = json.load(resp)
        versions = list((data.get("releases") or {}).keys())
        latest = pick_latest(versions, channel)
    except Exception as e:  # noqa: BLE001 —— 网络/JSON/超时统一落 error
        logger.info("update check failed: %s", e)
        return UpdateCheck(current=current, latest=None, channel=channel,
                           has_update=False, error=str(e)[:200])
    return UpdateCheck(
        current=current, latest=latest, channel=channel,
        has_update=bool(latest) and Version(latest) > Version(current),  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------
# 状态文件（跨进程 / 跨重启对账）
# ---------------------------------------------------------------------------

@dataclass
class UpdateState:
    """``<数据目录>/update_state.json``——更新器与新进程之间的唯一契约。"""

    version: int = STATE_VERSION
    #: pending（更新器已受理，正在跑）| ok | failed | stale（agent 没写终态就死了）
    status: str = "pending"
    target: str = ""
    from_version: str = ""
    channel: str = "stable"
    started_at: float = 0.0
    finished_at: float = 0.0
    #: 失败原因（pip stderr 尾部）或成功后的实际版本
    message: str = ""
    #: 更新器收集到的实例清单 [{pid, port, workdir, argv}]（relaunch 依据，也供前端提示）
    instances: list[dict] = field(default_factory=list)
    log_path: str = ""
    #: relaunch 策略：self（自拉起）| supervisor（systemd 接管）| container（不拉起）
    relaunch: str = ""
    #: prepare 握手 token：发起实例生成并写入这里；其他实例收到 prepare 时
    #: 对照**同一份**状态文件验证（同机同用户，文件系统即信任边界）——
    #: 防止局域网任意客户端 POST prepare 把实例骗退（prepare 走 /api/* 已过 auth，
    #: 这是第二道）
    token: str = ""


def state_dir() -> Path:
    """状态文件目录 = 全局配置目录（``~/.doclens``），与 workdir 无关。

    多实例各在各的工作目录，更新却是**整份安装**的事，状态必须机器级。
    用 config.get_global_cortex_dir 而非自己拼——开发态/发行态目录名不同。
    """
    from doclens.config import get_global_cortex_dir

    d = get_global_cortex_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_path() -> Path:
    return state_dir() / STATE_FILENAME


def log_path() -> Path:
    return state_dir() / "logs" / "update.log"


def read_state() -> Optional[UpdateState]:
    p = state_path()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return UpdateState(**{k: v for k, v in raw.items() if k in UpdateState.__dataclass_fields__})
    except (OSError, ValueError, TypeError):
        return None


def write_state(st: UpdateState) -> None:
    p = state_path()
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(st), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def clear_state() -> None:
    try:
        state_path().unlink()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 拉起独立更新器
# ---------------------------------------------------------------------------

def spawn_agent(*, target: str, channel: str, pid: int, port: int, workdir: str,
                host: str) -> dict:
    """写 pending 状态 + 以脱离父进程的方式拉起 ``doclens.update_agent``。

    更新器必须活过 GUI 进程（它要等 GUI 退出）：Windows 用
    ``DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP``，POSIX 用 ``start_new_session``。
    stdout/stderr 全部落 ``update.log``——父进程死后无处可去。
    """
    st = UpdateState(
        status="pending", target=target, channel=channel,
        from_version=_installed_version(), started_at=time.time(),
        instances=[{"pid": pid, "port": port, "workdir": workdir, "argv": list(sys.argv)}],
        log_path=str(log_path()), token=secrets.token_hex(16),
    )
    write_state(st)
    log_path().parent.mkdir(parents=True, exist_ok=True)
    log_f = open(log_path(), "a", encoding="utf-8")  # noqa: SIM115 —— 交给子进程持有
    try:
        log_f.write(f"\n===== update {st.from_version} -> {target} ({channel}) "
                    f"{time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
        log_f.flush()
        kwargs: dict = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = (subprocess.DETACHED_PROCESS
                                       | subprocess.CREATE_NEW_PROCESS_GROUP)
            kwargs["close_fds"] = False
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(
            [sys.executable, "-m", "doclens.update_agent",
             "--target", target, "--channel", channel,
             "--pid", str(pid), "--port", str(port),
             "--host", host, "--workdir", workdir, "--token", st.token,
             "--launch-argv", json.dumps(list(sys.argv))],
            stdin=subprocess.DEVNULL, stdout=log_f, stderr=subprocess.STDOUT,
            cwd=str(state_dir()), **kwargs,
        )
    finally:
        log_f.close()
    logger.info("update agent spawned: pid=%s target=%s", proc.pid, target)
    return {"ok": True, "agent_pid": proc.pid, "target": target,
            "log_path": str(log_path())}


def _installed_version() -> str:
    from doclens import __version__

    return __version__
