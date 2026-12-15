"""自动化编排 API（ADR-0138）。

- GET  /api/automation                       总览（任务 / 运行中 / 排队 / 最近结束 / 设置）
- POST /api/automation/tasks                 新建定时任务
- PUT  /api/automation/tasks/{task_id}       修改（含启停）
- DELETE /api/automation/tasks/{task_id}     删除
- PUT  /api/automation/settings              并发上限与邮件轮询设置（写项目本地 .env）
- POST /api/automation/runs/{run_id}/stop    停止运行中 / 取消排队中
"""
import logging
from datetime import datetime, timezone

from fastapi import APIRouter

from doclens.web_v2 import automation_runner as runner
from doclens.web_v2 import automation_store as store
from doclens.web_v2.api.errors import CortexAPIError
from doclens.web_v2.models.automation import (
    AutomationOverview,
    AutomationRunOut,
    AutomationSettingsOut,
    AutomationSettingsUpdate,
    AutomationTaskCreate,
    AutomationTaskOut,
    AutomationTaskUpdate,
)

logger = logging.getLogger(__name__)
router = APIRouter()

_RECENT_STATUSES = (
    store.RUN_STATUS_COMPLETED,
    store.RUN_STATUS_FAILED,
    store.RUN_STATUS_STOPPED,
    store.RUN_STATUS_INTERRUPTED,
    store.RUN_STATUS_CANCELED,
)


@router.get("/automation", response_model=AutomationOverview)
async def overview():
    from doclens.web_v2.deps import get_config

    settings = store.read_settings()
    try:
        imap_configured = bool(getattr(get_config(), "imap_host", None))
    except Exception:  # noqa: BLE001 — 配置未初始化时按未配置呈现
        imap_configured = False
    running = [AutomationRunOut(**r) for r in store.running_runs()]
    queued = [AutomationRunOut(**r) for r in store.queued_runs()]
    recent = [
        AutomationRunOut(**r)
        for r in store.list_runs(limit=100)
        if r["status"] in _RECENT_STATUSES
    ][:30]
    return AutomationOverview(
        tasks=[AutomationTaskOut(**t) for t in store.list_tasks()],
        running=running,
        queued=queued,
        recent=recent,
        settings=AutomationSettingsOut(**settings),
        imap_configured=imap_configured,
    )


@router.post("/automation/tasks", response_model=AutomationTaskOut, status_code=201)
async def create_task(req: AutomationTaskCreate):
    try:
        next_at = runner.next_run_for_task(req.schedule_kind, req.schedule)
    except ValueError as e:
        raise CortexAPIError(400, "INVALID_SCHEDULE", str(e))
    task = store.create_task(
        name=req.name.strip(),
        instruction=req.instruction.strip(),
        schedule_kind=req.schedule_kind,
        schedule=req.schedule,
        next_run_at=next_at,
        enabled=req.enabled,
    )
    return AutomationTaskOut(**task)


@router.put("/automation/tasks/{task_id}", response_model=AutomationTaskOut)
async def update_task(task_id: str, req: AutomationTaskUpdate):
    existing = store.get_task(task_id)
    if existing is None:
        raise CortexAPIError(404, "TASK_NOT_FOUND", f"定时任务不存在：{task_id}")
    updates = {
        k: v for k, v in req.model_dump(exclude_unset=True).items() if v is not None
    }
    if "name" in updates:
        updates["name"] = updates["name"].strip()
    if "instruction" in updates:
        updates["instruction"] = updates["instruction"].strip()

    kind = updates.get("schedule_kind", existing["schedule_kind"])
    schedule = updates.get("schedule", existing["schedule"])
    now = datetime.now(timezone.utc)
    schedule_changed = "schedule_kind" in updates or "schedule" in updates
    if schedule_changed:
        try:
            updates["next_run_at"] = runner.next_run_for_task(kind, schedule, now)
        except ValueError as e:
            raise CortexAPIError(400, "INVALID_SCHEDULE", str(e))
        updates["expired"] = False

    enabled_now = updates.get("enabled", existing["enabled"])
    if enabled_now and not schedule_changed and (
        existing.get("expired")
        or not existing.get("next_run_at")
        or existing.get("next_run_at") <= store.now_iso()
    ):
        # 重新启用：过期标记清掉；下次执行时间从当前重算（错过的触发不补）
        try:
            updates["next_run_at"] = runner.next_run_for_task(kind, schedule, now)
        except ValueError as e:
            raise CortexAPIError(400, "INVALID_SCHEDULE", str(e))
        updates["expired"] = False

    updated = store.update_task(task_id, **updates)
    return AutomationTaskOut(**updated)


@router.delete("/automation/tasks/{task_id}")
async def delete_task(task_id: str):
    if not store.delete_task(task_id):
        raise CortexAPIError(404, "TASK_NOT_FOUND", f"定时任务不存在：{task_id}")
    return {"ok": True}


@router.put("/automation/settings", response_model=AutomationSettingsOut)
async def update_settings(req: AutomationSettingsUpdate):
    updates = req.model_dump(exclude_none=True)
    if not updates:
        return AutomationSettingsOut(**store.read_settings())
    settings = store.write_settings(updates)
    return AutomationSettingsOut(**settings)


@router.post("/automation/runs/{run_id}/stop")
async def stop_run(run_id: str):
    run = store.get_run(run_id)
    if run is None:
        raise CortexAPIError(404, "RUN_NOT_FOUND", f"运行不存在：{run_id}")
    if run["status"] not in (store.RUN_STATUS_QUEUED, store.RUN_STATUS_RUNNING):
        return {"stopped": False, "run": AutomationRunOut(**run)}
    updated = runner.stop_run(run_id)
    return {"stopped": True, "run": AutomationRunOut(**updated)}
