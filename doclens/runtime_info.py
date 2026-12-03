"""运行中 GUI 实例注册表（ADR-0069）。

供 stdio 桥（``doclens.employees``）定位**正在运行的 GUI**：端口 + 工作目录。
数字员工的 MCP 暴露面只有 stdio（不监听网络端口），但派活真正执行在 GUI
进程内——stdio 进程不跑 agent，只做「stdio 协议 → GUI 环回 HTTP」的转发。

为什么需要注册表：stdio 进程与 GUI 是两个进程，跨进程拿不到 GUI 的监听
端口。GUI 启动时把「端口 / 绑定地址 / 工作目录 / pid」登记到机器级 JSON，
stdio 桥按工作目录匹配挑实例。

设计约束：
- **不记凭据**（同 ``mcp_servers.json`` / ``digital_employees.json`` 纪律）。
- **不判活靠 pid**：Windows 上 ``os.kill(pid, 0)`` 会真的终止进程
  （POSIX 语义不存在），绝不能用。存活由调用方探端口（``/api/health``）判定，
  注册表只做**候选集合**。
- 机器级单文件（全局配置目录）：多 worktree / 多知识库实例并存时按工作
  目录消歧，而不是互相覆盖。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_LOCK = threading.Lock()
_FILENAME = "runtime_instances.json"
_SCHEMA_VERSION = 1


def _path() -> Path:
    from doclens.config import get_global_cortex_dir

    return get_global_cortex_dir() / _FILENAME


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.abspath(os.path.expanduser(os.fspath(path)).strip()))


def _load() -> dict:
    p = _path()
    if not p.exists():
        return {"version": _SCHEMA_VERSION, "instances": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"version": _SCHEMA_VERSION, "instances": []}
    if not isinstance(data, dict) or not isinstance(data.get("instances"), list):
        return {"version": _SCHEMA_VERSION, "instances": []}
    return data


def _save(data: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def register_instance(port: int, host: str, workdir: str) -> dict:
    """登记一个运行中的 GUI 实例（幂等：同 pid 覆盖旧条目）。"""
    with _LOCK:
        data = _load()
        items = [it for it in data["instances"] if isinstance(it, dict)]
        # 递增序号：``started_at`` 只到秒级，同秒登记的实例排序会不稳——
        # 用序号做「新旧」的权威判据（排序与「取最新」都以它为准）。
        seq = max((int(it.get("seq") or 0) for it in items), default=0) + 1
        entry = {
            "pid": os.getpid(),
            "port": int(port),
            "host": host or "127.0.0.1",
            "workdir": _normalize(workdir),
            "started_at": _now(),
            "seq": seq,
        }
        items = [it for it in items if it.get("pid") != entry["pid"]]
        items.append(entry)
        data["instances"] = items
        _save(data)
    return entry


def unregister_instance(port: int) -> None:
    """注销本进程登记的实例（正常退出时调用；崩溃则留残条目，由探端口淘汰）。"""
    with _LOCK:
        data = _load()
        items = [
            it for it in data["instances"]
            if isinstance(it, dict) and not (it.get("pid") == os.getpid()
                                             and int(it.get("port") or 0) == int(port))
        ]
        if len(items) != len(data["instances"]):
            data["instances"] = items
            _save(data)


def update_workdir(workdir: str) -> None:
    """更新本进程登记实例的工作目录（工作目录热切换后调用，ADR-0043）。

    切换后实例仍在同一端口，但服务的是另一个知识库——stdio 桥按工作目录
    匹配实例，不更新就会把派活发到旧知识库的 GUI。
    """
    norm = _normalize(workdir)
    with _LOCK:
        data = _load()
        changed = False
        for it in data["instances"]:
            if isinstance(it, dict) and it.get("pid") == os.getpid():
                if it.get("workdir") != norm:
                    it["workdir"] = norm
                    changed = True
        if changed:
            _save(data)


def list_instances() -> list[dict]:
    """全部登记实例（最新在前）。不判活——调用方探端口。"""
    with _LOCK:
        data = _load()
    items = [it for it in data["instances"] if isinstance(it, dict) and it.get("port")]
    # 排序键：seq 优先（登记次序的权威判据），无 seq 的旧条目退到 started_at。
    return sorted(
        items,
        key=lambda it: (int(it.get("seq") or 0), str(it.get("started_at") or "")),
        reverse=True,
    )


def find_instance(preferred_workdir: Optional[str] = None) -> Optional[dict]:
    """挑一个 GUI 实例：先按工作目录精确匹配，再退到最新登记的那个。

    Args:
        preferred_workdir: 期望的知识库工作目录（stdio 侧由
            ``CORTEX_WORKDIR`` 或当前 cwd 推导）。匹配失败时退到最新实例
            ——单实例机器上这总是对的；多实例机器上调用方应显式给工作目录。
    """
    items = list_instances()
    if not items:
        return None
    if preferred_workdir:
        want = _normalize(preferred_workdir)
        for it in items:
            if _normalize(str(it.get("workdir") or "")) == want:
                return it
    return items[0]
