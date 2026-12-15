"""自动化编排的持久化（ADR-0138）。

- 定时任务定义 / 自动编排运行队列 / 已处理邮件去重落在 sessions.db 的三张表
  （``automation_tasks`` / ``automation_runs`` / ``mail_processed``，DDL 在
  sessions_store.AUTOMATION_SCHEMA）——项目级，随工作目录走、与会话同库。
- 并发上限与邮件轮询设置（开关 / 间隔 / 关键词 / 天数）放**项目本地** .env
  （``<数据目录>/.env``）：同机多实例各开各的；写入走 config_store 的统一
  写入口（AP-34）。

时间口径：DB 里的时间戳一律 UTC ISO（``+00:00``，秒精度），保证字符串比较
与时间比较同序；调度规则的「几点 / 周几」按本机本地时区解释（见
automation_runner.compute_next_run）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import ulid as _ulid

from doclens.web_v2.sessions_store import AUTOMATION_SCHEMA

_lock = threading.RLock()

# ---------------------------------------------------------------------------
# 项目本地 .env 的设置键
# ---------------------------------------------------------------------------

ENV_MAX_CONCURRENT = "CORTEX_AUTOMATION_MAX_CONCURRENT"
ENV_MAIL_POLL_ENABLED = "CORTEX_MAIL_POLL_ENABLED"
ENV_MAIL_POLL_INTERVAL_SECONDS = "CORTEX_MAIL_POLL_INTERVAL_SECONDS"
ENV_MAIL_POLL_KEYWORDS = "CORTEX_MAIL_POLL_KEYWORDS"
ENV_MAIL_POLL_DAYS = "CORTEX_MAIL_POLL_DAYS"

SETTING_ENV_KEYS = frozenset({
    ENV_MAX_CONCURRENT,
    ENV_MAIL_POLL_ENABLED,
    ENV_MAIL_POLL_INTERVAL_SECONDS,
    ENV_MAIL_POLL_KEYWORDS,
    ENV_MAIL_POLL_DAYS,
})

DEFAULT_MAX_CONCURRENT = 1
DEFAULT_MAIL_POLL_INTERVAL_SECONDS = 300
DEFAULT_MAIL_POLL_KEYWORDS = "工蜂,员工编排"
DEFAULT_MAIL_POLL_DAYS = 7
MIN_MAIL_POLL_INTERVAL_SECONDS = 60


def now_iso() -> str:
    """当前 UTC 时间（ISO，秒精度）。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return str(_ulid.new())


# ---------------------------------------------------------------------------
# 连接
# ---------------------------------------------------------------------------


def _db_path() -> str:
    from doclens.web_v2.deps import sessions_db_path

    return str(sessions_db_path())


def _connect() -> sqlite3.Connection:
    path = _db_path()
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    # 表可能尚未创建（调用方早于 SessionsStore 构造）——CREATE IF NOT EXISTS 幂等。
    conn.executescript(AUTOMATION_SCHEMA)
    return conn


def _task_dict(row: sqlite3.Row | None) -> Optional[dict]:
    if row is None:
        return None
    try:
        schedule = json.loads(row["schedule_json"] or "{}")
    except (json.JSONDecodeError, TypeError):
        schedule = {}
    return {
        "id": row["id"],
        "name": row["name"],
        "instruction": row["instruction"],
        "schedule_kind": row["schedule_kind"],
        "schedule": schedule if isinstance(schedule, dict) else {},
        "next_run_at": row["next_run_at"],
        "last_run_at": row["last_run_at"],
        "enabled": bool(row["enabled"]),
        "expired": bool(row["expired"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _run_dict(row: sqlite3.Row | None) -> Optional[dict]:
    if row is None:
        return None
    return {
        "id": row["id"],
        "task_id": row["task_id"],
        "origin": row["origin"],
        "title": row["title"],
        "instruction": row["instruction"],
        "mail_message_id": row["mail_message_id"],
        "mail_subject": row["mail_subject"],
        "status": row["status"],
        "session_id": row["session_id"],
        "outcome": row["outcome"],
        "error": row["error"],
        "notice_created": row["notice_created"],
        "notice_finished": row["notice_finished"],
        "created_at": row["created_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


# ---------------------------------------------------------------------------
# 任务（automation_tasks）
# ---------------------------------------------------------------------------


def list_tasks() -> list[dict]:
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM automation_tasks ORDER BY created_at ASC"
        ).fetchall()
    return [_task_dict(r) for r in rows]  # type: ignore[misc]


def get_task(task_id: str) -> Optional[dict]:
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT * FROM automation_tasks WHERE id = ?", (task_id,)
        ).fetchone()
    return _task_dict(row)


def create_task(
    *, name: str, instruction: str, schedule_kind: str, schedule: dict,
    next_run_at: Optional[str], enabled: bool = True,
) -> dict:
    tid = new_id()
    ts = now_iso()
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT INTO automation_tasks (id, name, instruction, schedule_kind,"
            " schedule_json, next_run_at, last_run_at, enabled, expired,"
            " created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 0, ?, ?)",
            (
                tid, name, instruction, schedule_kind,
                json.dumps(schedule, ensure_ascii=False), next_run_at,
                1 if enabled else 0, ts, ts,
            ),
        )
    return get_task(tid)  # type: ignore[return-value]


_TASK_UPDATABLE = frozenset({
    "name", "instruction", "schedule_kind", "schedule_json", "next_run_at",
    "last_run_at", "enabled", "expired", "updated_at",
})


def update_task(task_id: str, **fields: Any) -> Optional[dict]:
    updates: dict[str, Any] = {}
    for key, value in fields.items():
        if key == "schedule":
            updates["schedule_json"] = json.dumps(value, ensure_ascii=False)
            continue
        if key not in _TASK_UPDATABLE:
            raise ValueError(f"unknown task field: {key}")
        if key in ("enabled", "expired"):
            updates[key] = 1 if value else 0
        else:
            updates[key] = value
    updates["updated_at"] = now_iso()
    sets = ", ".join(f"{k} = ?" for k in updates)
    with _lock, _connect() as conn:
        conn.execute(
            f"UPDATE automation_tasks SET {sets} WHERE id = ?",
            (*updates.values(), task_id),
        )
    return get_task(task_id)


def delete_task(task_id: str) -> bool:
    with _lock, _connect() as conn:
        cur = conn.execute("DELETE FROM automation_tasks WHERE id = ?", (task_id,))
    return cur.rowcount > 0


def due_tasks(now: Optional[str] = None) -> list[dict]:
    """到点（next_run_at <= now）且启用、未过期的任务。"""
    now = now or now_iso()
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM automation_tasks WHERE enabled = 1 AND expired = 0"
            " AND next_run_at IS NOT NULL AND next_run_at <= ?"
            " ORDER BY next_run_at ASC",
            (now,),
        ).fetchall()
    return [_task_dict(r) for r in rows]  # type: ignore[misc]


def enabled_tasks_past_due() -> list[dict]:
    """所有到期（含已过期时间）的启用任务——启动时对账用。"""
    return due_tasks(now_iso())


# ---------------------------------------------------------------------------
# 运行队列（automation_runs）
# ---------------------------------------------------------------------------

RUN_STATUS_QUEUED = "queued"
RUN_STATUS_RUNNING = "running"
RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_STOPPED = "stopped"
RUN_STATUS_INTERRUPTED = "interrupted"
RUN_STATUS_CANCELED = "canceled"
ACTIVE_RUN_STATUSES = (RUN_STATUS_QUEUED, RUN_STATUS_RUNNING)


def create_run(
    *, origin: str, instruction: str, title: str, task_id: Optional[str] = None,
    mail_message_id: Optional[str] = None, mail_subject: Optional[str] = None,
    status: str = RUN_STATUS_QUEUED,
) -> dict:
    rid = new_id()
    ts = now_iso()
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT INTO automation_runs (id, task_id, origin, title, instruction,"
            " mail_message_id, mail_subject, status, session_id, outcome, error,"
            " notice_created, notice_finished, created_at, started_at, finished_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, '', '', '', '', ?, NULL, NULL)",
            (rid, task_id, origin, title, instruction, mail_message_id,
             mail_subject, status, ts),
        )
    return get_run(rid)  # type: ignore[return-value]


def get_run(run_id: str) -> Optional[dict]:
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT * FROM automation_runs WHERE id = ?", (run_id,)
        ).fetchone()
    return _run_dict(row)


_RUN_UPDATABLE = frozenset({
    "status", "session_id", "outcome", "error", "started_at", "finished_at",
    "notice_created", "notice_finished", "title", "instruction",
})


def update_run(run_id: str, **fields: Any) -> Optional[dict]:
    for key in fields:
        if key not in _RUN_UPDATABLE:
            raise ValueError(f"unknown run field: {key}")
    if not fields:
        return get_run(run_id)
    sets = ", ".join(f"{k} = ?" for k in fields)
    with _lock, _connect() as conn:
        conn.execute(
            f"UPDATE automation_runs SET {sets} WHERE id = ?",
            (*fields.values(), run_id),
        )
    return get_run(run_id)


def list_runs(status: Optional[str] = None, limit: int = 100) -> list[dict]:
    with _lock, _connect() as conn:
        if status is None:
            rows = conn.execute(
                "SELECT * FROM automation_runs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM automation_runs WHERE status = ?"
                " ORDER BY created_at ASC LIMIT ?",
                (status, limit),
            ).fetchall()
    return [_run_dict(r) for r in rows]  # type: ignore[misc]


def queued_runs() -> list[dict]:
    return list_runs(status=RUN_STATUS_QUEUED, limit=1000)


def running_runs() -> list[dict]:
    return list_runs(status=RUN_STATUS_RUNNING, limit=1000)


def active_run_for_task(task_id: str) -> Optional[dict]:
    """该定时任务是否有排队中/运行中的运行（周期重叠跳过判定）。"""
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT * FROM automation_runs WHERE task_id = ?"
            " AND status IN (?, ?) ORDER BY created_at DESC LIMIT 1",
            (task_id, RUN_STATUS_QUEUED, RUN_STATUS_RUNNING),
        ).fetchone()
    return _run_dict(row)


def mark_running_interrupted_on_startup() -> int:
    """重启对账：上个进程里 running 的运行标 interrupted（queued 留在队列）。"""
    ts = now_iso()
    with _lock, _connect() as conn:
        cur = conn.execute(
            "UPDATE automation_runs SET status = ?, outcome = ?, finished_at = ?,"
            " error = CASE WHEN error = '' THEN ? ELSE error END"
            " WHERE status = ?",
            (RUN_STATUS_INTERRUPTED, RUN_STATUS_INTERRUPTED, ts,
             "进程重启时运行未结束", RUN_STATUS_RUNNING),
        )
    return cur.rowcount


# ---------------------------------------------------------------------------
# 已处理邮件去重（mail_processed）
# ---------------------------------------------------------------------------


def mail_seen(message_id: str) -> bool:
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM mail_processed WHERE message_id = ?", (message_id,)
        ).fetchone()
    return row is not None


def mark_mail_processed(message_id: str, subject: str = "",
                        run_id: Optional[str] = None) -> None:
    with _lock, _connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO mail_processed"
            " (message_id, subject, processed_at, run_id) VALUES (?, ?, ?, ?)",
            (message_id, subject, now_iso(), run_id),
        )


# ---------------------------------------------------------------------------
# 项目本地 .env 设置
# ---------------------------------------------------------------------------


def local_env_path() -> Path:
    """项目本地 .env（``{cwd}/<数据目录>/.env``）。"""
    from doclens.web_v2.config_store import resolve_env_path

    return resolve_env_path("local")


def _to_int(raw: Any, default: int, minimum: int | None = None) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        value = default
    if minimum is not None and value < minimum:
        value = minimum
    return value


def _to_bool(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    s = str(raw).strip().lower()
    if s == "":
        return default
    return s in ("1", "true", "yes", "on")


def read_settings() -> dict:
    """读项目本地 .env 的自动化设置（每次现读文件，热生效）。"""
    from doclens.web_v2.config_store import read_env_values

    try:
        values, _ = read_env_values(local_env_path(), SETTING_ENV_KEYS)
    except Exception:  # noqa: BLE001 — 文件不可读 -> 默认值
        values = {}
    keywords = (values.get(ENV_MAIL_POLL_KEYWORDS) or "").strip()
    return {
        "max_concurrent": _to_int(
            values.get(ENV_MAX_CONCURRENT), DEFAULT_MAX_CONCURRENT, minimum=1),
        "mail_poll_enabled": _to_bool(values.get(ENV_MAIL_POLL_ENABLED), False),
        "mail_poll_interval_seconds": _to_int(
            values.get(ENV_MAIL_POLL_INTERVAL_SECONDS),
            DEFAULT_MAIL_POLL_INTERVAL_SECONDS,
            minimum=MIN_MAIL_POLL_INTERVAL_SECONDS,
        ),
        "mail_poll_keywords": keywords or DEFAULT_MAIL_POLL_KEYWORDS,
        "mail_poll_days": _to_int(
            values.get(ENV_MAIL_POLL_DAYS), DEFAULT_MAIL_POLL_DAYS, minimum=1),
    }


def write_settings(updates: dict) -> dict:
    """把设置写入项目本地 .env（走 config_store 统一写入口）。返回最新设置。"""
    from doclens.web_v2.config_store import write_env_values

    env_updates: dict[str, str] = {}
    if "max_concurrent" in updates:
        env_updates[ENV_MAX_CONCURRENT] = str(int(updates["max_concurrent"]))
    if "mail_poll_enabled" in updates:
        env_updates[ENV_MAIL_POLL_ENABLED] = (
            "true" if updates["mail_poll_enabled"] else "false"
        )
    if "mail_poll_interval_seconds" in updates:
        env_updates[ENV_MAIL_POLL_INTERVAL_SECONDS] = str(
            int(updates["mail_poll_interval_seconds"])
        )
    if "mail_poll_keywords" in updates:
        env_updates[ENV_MAIL_POLL_KEYWORDS] = str(updates["mail_poll_keywords"])
    if "mail_poll_days" in updates:
        env_updates[ENV_MAIL_POLL_DAYS] = str(int(updates["mail_poll_days"]))
    if env_updates:
        write_env_values(local_env_path(), env_updates)
    return read_settings()
