"""Pydantic models for /api/automation（ADR-0138 自动化编排）。"""
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

ScheduleKind = Literal["once", "daily", "weekly", "hourly", "interval"]


class AutomationTaskCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    instruction: str = Field(..., min_length=1, max_length=50000,
                             description="任务指令（原样作为自动编排会话的首条消息）")
    schedule_kind: ScheduleKind
    schedule: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class AutomationTaskUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    instruction: Optional[str] = Field(default=None, min_length=1, max_length=50000)
    schedule_kind: Optional[ScheduleKind] = None
    schedule: Optional[dict[str, Any]] = None
    enabled: Optional[bool] = None


class AutomationTaskOut(BaseModel):
    id: str
    name: str
    instruction: str
    schedule_kind: str
    schedule: dict[str, Any]
    next_run_at: Optional[str] = None
    last_run_at: Optional[str] = None
    enabled: bool
    expired: bool
    created_at: str
    updated_at: str


class AutomationRunOut(BaseModel):
    id: str
    task_id: Optional[str] = None
    origin: str
    title: str
    instruction: str
    mail_message_id: Optional[str] = None
    mail_subject: Optional[str] = None
    status: str
    session_id: Optional[str] = None
    outcome: str = ""
    error: str = ""
    notice_created: str = ""
    notice_finished: str = ""
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class AutomationSettingsOut(BaseModel):
    max_concurrent: int
    mail_poll_enabled: bool
    mail_poll_interval_seconds: int
    mail_poll_keywords: str
    mail_poll_days: int


class AutomationSettingsUpdate(BaseModel):
    max_concurrent: Optional[int] = Field(default=None, ge=1, le=50)
    mail_poll_enabled: Optional[bool] = None
    mail_poll_interval_seconds: Optional[int] = Field(default=None, ge=60)
    mail_poll_keywords: Optional[str] = Field(default=None, max_length=1000)
    mail_poll_days: Optional[int] = Field(default=None, ge=1, le=365)


class AutomationOverview(BaseModel):
    tasks: list[AutomationTaskOut]
    running: list[AutomationRunOut]
    queued: list[AutomationRunOut]
    recent: list[AutomationRunOut]
    settings: AutomationSettingsOut
    imap_configured: bool
