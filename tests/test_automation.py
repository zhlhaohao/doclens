"""自动化编排（ADR-0138）：调度计算 / 队列 / 邮件轮询 / 自动模式 / API。"""
from __future__ import annotations

import asyncio
import email
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.policy import default as email_policy
from pathlib import Path
from types import SimpleNamespace

import pytest

from doclens.web_v2 import automation_runner as runner
from doclens.web_v2 import automation_store as store
from doclens.web_v2.api import automation as api
from doclens.web_v2.api.errors import CortexAPIError
from doclens.web_v2.models.automation import (
    AutomationSettingsUpdate,
    AutomationTaskCreate,
    AutomationTaskUpdate,
)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    db = str(tmp_path / "sessions.db")
    monkeypatch.setattr(store, "_db_path", lambda: db)
    monkeypatch.setattr(store, "local_env_path", lambda: tmp_path / ".env")
    runner._main_loop = None
    yield


def _local(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm).astimezone()


def _utc(dt):
    return dt.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# 调度规则
# ---------------------------------------------------------------------------


def test_daily_next_run_before_and_after():
    after = _local(2026, 12, 15, 8, 0)
    assert runner.compute_next_run("daily", {"time": "09:30"}, _utc(after)) == _utc(
        _local(2026, 12, 15, 9, 30)
    )
    after2 = _local(2026, 12, 15, 10, 0)
    assert runner.compute_next_run("daily", {"time": "09:30"}, _utc(after2)) == _utc(
        _local(2026, 12, 16, 9, 30)
    )


def test_weekly_next_run():
    after = _local(2026, 12, 15, 10, 0)  # 周二
    target_wd = (after.weekday() + 1) % 7  # 周三
    nxt = runner.compute_next_run(
        "weekly", {"weekday": target_wd, "time": "09:00"}, _utc(after)
    )
    assert nxt.astimezone().weekday() == target_wd
    assert nxt > _utc(after)
    # 同一天但时刻已过 → 下周一整周
    same_wd = after.weekday()
    nxt2 = runner.compute_next_run(
        "weekly", {"weekday": same_wd, "time": "09:00"}, _utc(after)
    )
    assert (nxt2 - _utc(after)) == timedelta(days=7) - timedelta(hours=1)


def test_hourly_and_interval_and_once():
    after = _local(2026, 12, 15, 10, 20)
    assert runner.compute_next_run("hourly", {"minute": 30}, _utc(after)) == _utc(
        _local(2026, 12, 15, 10, 30)
    )
    after2 = _local(2026, 12, 15, 10, 40)
    assert runner.compute_next_run("hourly", {"minute": 30}, _utc(after2)) == _utc(
        _local(2026, 12, 15, 11, 30)
    )
    base = _utc(after)
    assert runner.compute_next_run("interval", {"minutes": 45}, base) == base + timedelta(minutes=45)
    run_at = "2026-12-20T08:00:00+00:00"
    assert runner.compute_next_run("once", {"run_at": run_at}, base) == datetime.fromisoformat(run_at)


def test_validate_schedule_errors():
    with pytest.raises(ValueError):
        runner.validate_schedule("daily", {"time": "25:00"})
    with pytest.raises(ValueError):
        runner.validate_schedule("weekly", {"weekday": 7, "time": "09:00"})
    with pytest.raises(ValueError):
        runner.validate_schedule("hourly", {"minute": 60})
    with pytest.raises(ValueError):
        runner.validate_schedule("interval", {"minutes": 0})
    with pytest.raises(ValueError):
        runner.validate_schedule("once", {})
    with pytest.raises(ValueError):
        runner.next_run_for_task("once", {"run_at": "2020-01-01T00:00:00+00:00"})


def test_next_run_for_task_returns_utc_iso():
    iso = runner.next_run_for_task("interval", {"minutes": 10})
    assert iso.endswith("+00:00")
    dt = datetime.fromisoformat(iso)
    assert dt > datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# 存储与队列
# ---------------------------------------------------------------------------


def test_task_crud_and_due():
    t = store.create_task(
        name="日报", instruction="写日报", schedule_kind="daily",
        schedule={"time": "09:00"}, next_run_at="2020-01-01T00:00:00+00:00",
    )
    assert t["enabled"] and not t["expired"]
    assert store.get_task(t["id"])["name"] == "日报"
    assert [x["id"] for x in store.due_tasks()] == [t["id"]]
    store.update_task(t["id"], enabled=False)
    assert store.due_tasks() == []
    upd = store.update_task(t["id"], schedule={"time": "10:00"})
    assert upd["schedule"] == {"time": "10:00"}
    assert store.delete_task(t["id"]) is True
    assert store.get_task(t["id"]) is None


def test_runs_lifecycle_and_interrupted_on_startup():
    r1 = store.create_run(origin="schedule", title="A", instruction="do A")
    r2 = store.create_run(origin="mail", title="B", instruction="do B")
    assert [r["id"] for r in store.queued_runs()] == [r1["id"], r2["id"]]
    store.update_run(r1["id"], status=store.RUN_STATUS_RUNNING, started_at=store.now_iso())
    assert [r["id"] for r in store.running_runs()] == [r1["id"]]
    assert len(store.queued_runs()) == 1
    n = store.mark_running_interrupted_on_startup()
    assert n == 1
    assert store.get_run(r1["id"])["status"] == store.RUN_STATUS_INTERRUPTED
    assert store.get_run(r2["id"])["status"] == store.RUN_STATUS_QUEUED


def test_active_run_for_task():
    t = store.create_task(
        name="T", instruction="i", schedule_kind="interval",
        schedule={"minutes": 5}, next_run_at=None,
    )
    assert store.active_run_for_task(t["id"]) is None
    r = store.create_run(task_id=t["id"], origin="schedule", title="T", instruction="i")
    assert store.active_run_for_task(t["id"])["id"] == r["id"]
    store.update_run(r["id"], status=store.RUN_STATUS_COMPLETED)
    assert store.active_run_for_task(t["id"]) is None


# ---------------------------------------------------------------------------
# 调度 worker 行为
# ---------------------------------------------------------------------------


def test_tick_enqueues_due_task_and_advances(monkeypatch):
    monkeypatch.setattr(runner, "_dispatch_queued", lambda now_s: 0)
    t = store.create_task(
        name="周期", instruction="跑", schedule_kind="interval",
        schedule={"minutes": 30}, next_run_at="2020-01-01T00:00:00+00:00",
    )
    worker = runner.AutomationWorker()
    worker._tick()
    runs = store.list_runs()
    assert len(runs) == 1 and runs[0]["task_id"] == t["id"] and runs[0]["status"] == "queued"
    upd = store.get_task(t["id"])
    assert upd["next_run_at"] > store.now_iso()


def test_tick_once_task_expires_after_enqueue(monkeypatch):
    monkeypatch.setattr(runner, "_dispatch_queued", lambda now_s: 0)
    t = store.create_task(
        name="单次", instruction="跑", schedule_kind="once",
        schedule={"run_at": "2020-01-01T00:00:00+00:00"},
        next_run_at="2020-01-01T00:00:00+00:00",
    )
    runner.AutomationWorker()._tick()
    upd = store.get_task(t["id"])
    assert upd["expired"] is True and upd["enabled"] is False and upd["next_run_at"] is None
    assert len(store.list_runs()) == 1


def test_tick_skips_periodic_task_when_previous_active(monkeypatch):
    monkeypatch.setattr(runner, "_dispatch_queued", lambda now_s: 0)
    t = store.create_task(
        name="周期", instruction="跑", schedule_kind="interval",
        schedule={"minutes": 30}, next_run_at="2020-01-01T00:00:00+00:00",
    )
    active = store.create_run(task_id=t["id"], origin="schedule", title="周期", instruction="跑")
    store.update_run(active["id"], status=store.RUN_STATUS_RUNNING)
    runner.AutomationWorker()._tick()
    runs = store.list_runs()
    assert len(runs) == 1  # 没有新 run
    assert store.get_task(t["id"])["next_run_at"] > store.now_iso()


def test_reconcile_discards_missed_triggers():
    t_daily = store.create_task(
        name="日", instruction="i", schedule_kind="daily",
        schedule={"time": "09:00"}, next_run_at="2020-01-01T00:00:00+00:00",
    )
    t_once = store.create_task(
        name="一次", instruction="i", schedule_kind="once",
        schedule={"run_at": "2020-01-01T00:00:00+00:00"},
        next_run_at="2020-01-01T00:00:00+00:00",
    )
    fixed = runner.reconcile_tasks_on_startup()
    assert fixed == 2
    assert store.get_task(t_daily["id"])["next_run_at"] > store.now_iso()
    expired = store.get_task(t_once["id"])
    assert expired["expired"] is True and expired["next_run_at"] is None
    assert store.list_runs() == []  # 丢弃不补：不创建任何 run


def test_dispatch_respects_max_concurrent(monkeypatch):
    store.write_settings({"max_concurrent": 1})
    r1 = store.create_run(origin="schedule", title="A", instruction="a")
    r2 = store.create_run(origin="schedule", title="B", instruction="b")

    submitted = []

    class FakeLoop:
        def is_closed(self):
            return False

    def fake_submit(coro, loop):
        submitted.append(coro)
        coro.close()
        return None

    monkeypatch.setattr(runner, "_main_loop", FakeLoop())
    monkeypatch.setattr(runner.asyncio, "run_coroutine_threadsafe", fake_submit)

    started = runner._dispatch_queued(store.now_iso())
    assert started == 1
    assert store.get_run(r1["id"])["status"] == "running"
    assert store.get_run(r2["id"])["status"] == "queued"
    # 槽已满，不再出队
    assert runner._dispatch_queued(store.now_iso()) == 0
    assert store.get_run(r2["id"])["status"] == "queued"


def test_dispatch_without_loop_marks_failed():
    store.write_settings({"max_concurrent": 2})
    r = store.create_run(origin="schedule", title="A", instruction="a")
    started = runner._dispatch_queued(store.now_iso())
    assert started == 0
    assert store.get_run(r["id"])["status"] == "failed"


def test_execute_run_creates_session_auto_mode_and_marks_completed(monkeypatch, tmp_path):
    """_execute_run：新会话 + 编排技能 hint + 自动模式（无 ask_user_question）+ 结局落库。"""
    import logging

    from doclens.web_v2.sessions_store import SessionType, SessionsStore

    st = SessionsStore(str(tmp_path / "sessions.db"))
    cfg = SimpleNamespace(
        planify_context_window=100000, planify_max_tokens=4096,
        planify_max_tool_rounds=0, planify_thinking_depth="auto",
        model_id="m", base_url="", workdir=str(tmp_path),
        active_llm_preset="", fallback_window_used_pct=80, fallback_balance_min=10.0,
    )
    runtime = SimpleNamespace(
        config=cfg,
        tools=[{"name": "read_file"}, {"name": "ask_user_question"}],
        tool_handlers={"read_file": lambda **k: "", "ask_user_question": lambda **k: ""},
        client=object(), model="m", todo_mgr=None, bg_mgr=None, bus=None,
        skills=None, logger=logging.getLogger("test"), runtime_id="r1",
    )
    agent = SimpleNamespace(workdir=str(tmp_path), runtime=runtime)

    captured = {}

    class FakeEmitter:
        def __init__(self, queue=None, context_window=0):
            self.tool_calls = []
            self.usages = []
            self.error = None
            self.text_parts = []

        def get_full_text(self):
            return "最终回答：全部完成"

    class FakeSA:
        def __init__(self, **kwargs):
            captured["tools"] = [t["name"] for t in kwargs["tools"]]
            captured["system_extra"] = kwargs.get("system_prompt_extra", "")
            self.emitter = kwargs["emitter"]
            self.round_start_index = 0
            self.last_compaction = None
            self.round_cleared_tool_use_ids = []

        async def run_stream(self, history, message, session_id, images=None):
            captured["history_before"] = [dict(m) for m in history]
            captured["message"] = message
            history.append({"role": "user", "content": message})
            history.append({"role": "assistant", "content": "最终回答：全部完成"})
            self.emitter.text_parts.append("最终回答：全部完成")
            return history

    monkeypatch.setattr(st, "get_sessions_store", lambda: st, raising=False)
    monkeypatch.setattr("doclens.web_v2.deps.get_sessions_store", lambda: st)
    monkeypatch.setattr("doclens.web_v2.deps.get_agent", lambda: agent)
    monkeypatch.setattr("doclens.web_v2.deps.get_config", lambda: cfg)
    monkeypatch.setattr("planify.streaming.runner.StreamingAgent", FakeSA)
    monkeypatch.setattr("doclens.web_v2.api._chat_emitter.ChatEventEmitter", FakeEmitter)
    monkeypatch.setattr("doclens.web_v2.round_finalizer.persist_round",
                        lambda *a, **k: SimpleNamespace(error=None))
    monkeypatch.setattr("doclens.web_v2.skill_refs.curate_skill_references",
                        lambda text, *a, **k: text)
    monkeypatch.setattr("planify.core.llm.LLMTracer.create", lambda **k: None)
    monkeypatch.setattr("planify.streaming.waiter.get_global_waiter", lambda: None)
    # 兜底解析器构造读预设库——桩空（避免碰用户全局预设）
    monkeypatch.setattr("doclens.web_v2.presets_store.get_fallback_order", lambda: [])
    monkeypatch.setattr("doclens.web_v2.presets_store.list_presets", lambda kind=None: [])
    monkeypatch.setattr("doclens.web_v2.presets_store.get_preset_raw", lambda pid: None)

    run = store.create_run(origin="schedule", title="每日简报", instruction="写今天的简报")
    store.update_run(run["id"], status=store.RUN_STATUS_RUNNING, started_at=store.now_iso())

    asyncio.run(runner._execute_run(store.get_run(run["id"])))

    updated = store.get_run(run["id"])
    assert updated["status"] == "completed"
    assert updated["session_id"]
    assert updated["finished_at"]

    # 自动模式：ask_user_question 不在工具表；编排五工具在
    assert "ask_user_question" not in captured["tools"]
    assert "dispatch_employee" in captured["tools"]
    assert "wait_assignment" in captured["tools"]
    assert "自动编排模式" in captured["system_extra"]

    # 消息原文不动；历史里有编排技能 hint
    assert captured["message"] == "写今天的简报"
    hist_text = "\n".join(str(m.get("content")) for m in captured["history_before"])
    assert 'slash-skill-hint name="employee-orchestrator"' in hist_text

    # 新会话：auto 标题前缀 + 出现在会话列表
    sess = st.get(updated["session_id"])
    assert sess is not None
    assert sess.title.startswith("自动编排 · ")
    assert sess.mode == "skill"
    assert sess.type == SessionType.CHAT


# ---------------------------------------------------------------------------
# 工具过滤 / 自动模式
# ---------------------------------------------------------------------------


def test_filter_auto_mode_tools_removes_ask_user_question():
    tools = [
        {"name": "read_file"}, {"name": "ask_user_question"},
        {"name": "dispatch_employee"}, {"name": "wait_assignment"},
    ]
    names = [t["name"] for t in runner.filter_auto_mode_tools(tools)]
    assert "ask_user_question" not in names
    assert names == ["read_file", "dispatch_employee", "wait_assignment"]
    assert "ask_user_question" in runner.AUTO_MODE_GUIDANCE or "用户交互" in runner.AUTO_MODE_GUIDANCE
    assert "派活前的用户同意" in runner.AUTO_MODE_GUIDANCE


# ---------------------------------------------------------------------------
# 邮件轮询与通知
# ---------------------------------------------------------------------------


def _raw_mail(*, sender: str, subject: str, body: str, message_id: str) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "me@example.com"
    msg["Subject"] = subject
    msg["Message-ID"] = message_id
    msg.set_content(body)
    return msg.as_bytes()


class FakeIMAP:
    def __init__(self, raws: list[bytes]):
        self.raws = raws

    def select(self, mailbox, readonly=False):
        return ("OK", [b"1"])

    def uid(self, cmd, *args):
        if cmd == "search":
            uids = [str(i + 1).encode() for i in range(len(self.raws))]
            return ("OK", [b" ".join(uids)])
        if cmd == "fetch":
            uid = args[0]
            uid_s = uid.decode() if isinstance(uid, (bytes, bytearray)) else str(uid)
            raw = self.raws[int(uid_s) - 1]
            if "HEADER" in args[1]:
                raw = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
            return ("OK", [(b"1 (BODY)", raw), b")"])
        return ("OK", [b""])

    def logout(self):
        return None


def _fake_cfg(**over):
    base = dict(
        imap_host="imap.example.com", imap_port=993, imap_security="ssl",
        imap_user="me@example.com", imap_password="pw", imap_timeout=30.0,
        smtp_from="me@example.com", smtp_user="me@example.com",
    )
    base.update(over)
    return SimpleNamespace(**base)


def test_extract_body_text_plain_and_html():
    raw = _raw_mail(sender="me@example.com", subject="s", body="正文内容", message_id="<1@x>")
    msg = email.message_from_bytes(raw, policy=email_policy)
    assert runner.extract_body_text(msg) == "正文内容"

    html = EmailMessage()
    html["From"] = "me@example.com"
    html["Subject"] = "s"
    html.set_content("<p>第一段</p><p>第二段</p>", subtype="html")
    msg2 = email.message_from_bytes(html.as_bytes(), policy=email_policy)
    text = runner.extract_body_text(msg2)
    assert "第一段" in text and "第二段" in text and "<p>" not in text


def test_mail_poll_filters_and_dedupes(monkeypatch):
    raws = [
        _raw_mail(sender="me@example.com", subject="请工蜂整理这份资料",
                  body="整理一下这个 repo", message_id="<m1@x>"),
        _raw_mail(sender="other@example.com", subject="员工编排无关",
                  body="x", message_id="<m2@x>"),
        _raw_mail(sender="me@example.com", subject="普通邮件",
                  body="y", message_id="<m3@x>"),
    ]
    monkeypatch.setattr(runner, "_imap_connect", lambda cfg: FakeIMAP(raws))
    monkeypatch.setattr("doclens.web_v2.deps.get_config", lambda: _fake_cfg())
    notices = []

    def fake_notice(*, subject, body):
        notices.append((subject, body))
        return "sent"

    monkeypatch.setattr(runner, "_send_notification", fake_notice)

    settings = {
        "max_concurrent": 1, "mail_poll_enabled": True,
        "mail_poll_interval_seconds": 300, "mail_poll_keywords": "工蜂,员工编排",
        "mail_poll_days": 7,
    }
    created = runner.poll_mail_once(settings)
    assert created == 1
    runs = store.list_runs()
    assert len(runs) == 1
    run = runs[0]
    assert run["origin"] == "mail"
    assert run["instruction"] == "整理一下这个 repo"  # 仅正文，不含主题
    assert run["mail_subject"] == "请工蜂整理这份资料"
    assert run["notice_created"] == "sent"
    assert len(notices) == 1
    assert "整理" in notices[0][1] or "请工蜂整理这份资料" in notices[0][1]
    assert "当前任务队列" in notices[0][1]
    assert store.mail_seen("<m1@x>") is True
    assert store.mail_seen("<m2@x>") is False

    # 第二次轮询不会重复建任务
    assert runner.poll_mail_once(settings) == 0
    assert len(store.list_runs()) == 1


def test_mail_poll_skips_own_notice_emails(monkeypatch):
    """自己发的通知邮件（【自动化编排】前缀）即使命中关键词也不再触发任务。"""
    raws = [
        _raw_mail(
            sender="me@example.com",
            subject="【自动化编排】任务已创建：数字员工编排任务",
            body="自动编排任务已创建（邮件触发）。",
            message_id="<notice@x>",
        ),
        _raw_mail(
            sender="me@example.com", subject="请工蜂整理",
            body="真的任务正文", message_id="<real@x>",
        ),
    ]
    monkeypatch.setattr(runner, "_imap_connect", lambda cfg: FakeIMAP(raws))
    monkeypatch.setattr("doclens.web_v2.deps.get_config", lambda: _fake_cfg())
    monkeypatch.setattr(runner, "_send_notification", lambda **kw: "sent")
    settings = {
        "max_concurrent": 1, "mail_poll_enabled": True,
        "mail_poll_interval_seconds": 300, "mail_poll_keywords": "工蜂,员工编排",
        "mail_poll_days": 7,
    }
    created = runner.poll_mail_once(settings)
    assert created == 1
    runs = store.list_runs()
    assert len(runs) == 1
    assert runs[0]["mail_message_id"] == "<real@x>"
    assert runs[0]["mail_subject"] == "请工蜂整理"
    assert store.mail_seen("<notice@x>") is False


def test_imap_connect_sends_id_after_login(monkeypatch):
    """163 等邮箱要求登录后先发 IMAP ID 才能 SELECT（EXAMINE 返回 Unsafe Login）。"""
    import imaplib

    calls: list[tuple] = []

    class FakeImap:
        def __init__(self, host, port, timeout=None):
            calls.append(("connect", host, port))

        def login(self, user, pw):
            calls.append(("login", user))
            return ("OK", [b"LOGIN completed"])

        def xatom(self, *args):
            calls.append(("xatom",) + args)
            return ("OK", [b"ID completed"])

    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeImap)
    cfg = _fake_cfg(imap_security="ssl")
    runner._imap_connect(cfg)
    kinds = [c[0] for c in calls]
    assert kinds == ["connect", "login", "xatom"]
    assert calls[2][1] == "ID"


def test_mail_poll_skips_without_imap_host(monkeypatch):
    monkeypatch.setattr("doclens.web_v2.deps.get_config", lambda: _fake_cfg(imap_host=None))
    assert runner.poll_mail_once({"max_concurrent": 1, "mail_poll_enabled": True,
                                  "mail_poll_interval_seconds": 300,
                                  "mail_poll_keywords": "工蜂", "mail_poll_days": 7}) == 0


def test_created_notice_includes_queue_and_updates_flag(monkeypatch):
    captured = []
    monkeypatch.setattr(runner, "_send_notification",
                        lambda **kw: (captured.append(kw), "sent")[1])
    r1 = store.create_run(origin="mail", title="作业A", instruction="做A", mail_subject="主题A")
    r2 = store.create_run(origin="mail", title="作业B", instruction="做B")
    store.update_run(r2["id"], status=store.RUN_STATUS_RUNNING, started_at=store.now_iso())
    status = runner.send_created_notice(r1, {"max_concurrent": 2})
    assert status == "sent"
    body = captured[0]["body"]
    assert "排队位置" in body and "第 1 位" in body
    assert "作业B" in body and "运行中" in body
    assert store.get_run(r1["id"])["notice_created"] == "sent"


def test_finished_notice_contains_status_and_queue(monkeypatch):
    captured = []
    monkeypatch.setattr(runner, "_send_notification",
                        lambda **kw: (captured.append(kw), "sent")[1])
    r = store.create_run(origin="mail", title="作业A", instruction="做A")
    store.update_run(r["id"], status=store.RUN_STATUS_COMPLETED, finished_at=store.now_iso())
    runner.send_finished_notice(store.get_run(r["id"]), status="completed")
    assert captured and "已结束" in captured[0]["subject"]
    assert "completed" in captured[0]["body"] or "已完成" in captured[0]["body"]
    assert "当前任务队列" in captured[0]["body"]
    assert store.get_run(r["id"])["notice_finished"] == "sent"


# ---------------------------------------------------------------------------
# 设置（项目本地 .env）
# ---------------------------------------------------------------------------


def test_settings_roundtrip_local_env():
    defaults = store.read_settings()
    assert defaults["max_concurrent"] == 1
    assert defaults["mail_poll_enabled"] is False
    assert defaults["mail_poll_interval_seconds"] == 300
    assert defaults["mail_poll_keywords"] == "工蜂,员工编排"
    assert defaults["mail_poll_days"] == 7

    updated = store.write_settings({
        "max_concurrent": 3, "mail_poll_enabled": True,
        "mail_poll_interval_seconds": 120, "mail_poll_keywords": "工蜂",
        "mail_poll_days": 3,
    })
    assert updated["max_concurrent"] == 3
    assert updated["mail_poll_enabled"] is True
    assert updated["mail_poll_interval_seconds"] == 120
    assert updated["mail_poll_keywords"] == "工蜂"
    assert updated["mail_poll_days"] == 3
    text = store.local_env_path().read_text(encoding="utf-8")
    assert "CORTEX_AUTOMATION_MAX_CONCURRENT=3" in text
    assert "CORTEX_MAIL_POLL_ENABLED=true" in text
    assert "CORTEX_MAIL_POLL_KEYWORDS=工蜂" in text


def test_interval_floor_clamped():
    store.write_settings({"mail_poll_interval_seconds": 5})
    assert store.read_settings()["mail_poll_interval_seconds"] == 60


# ---------------------------------------------------------------------------
# API 映射
# ---------------------------------------------------------------------------


def test_api_create_update_delete_task(monkeypatch):
    created = asyncio.run(api.create_task(AutomationTaskCreate(
        name="日报", instruction="写日报", schedule_kind="daily", schedule={"time": "09:00"},
    )))
    assert created.name == "日报" and created.next_run_at
    assert created.enabled is True

    updated = asyncio.run(api.update_task(created.id, AutomationTaskUpdate(name="新名字", enabled=False)))
    assert updated.name == "新名字" and updated.enabled is False

    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(api.create_task(AutomationTaskCreate(
            name="坏", instruction="x", schedule_kind="daily", schedule={"time": "99:99"},
        )))
    assert ei.value.status == 400 and ei.value.code == "INVALID_SCHEDULE"

    with pytest.raises(CortexAPIError) as ei2:
        asyncio.run(api.update_task("nope", AutomationTaskUpdate(name="x")))
    assert ei2.value.status == 404

    assert asyncio.run(api.delete_task(created.id)) == {"ok": True}
    with pytest.raises(CortexAPIError) as ei3:
        asyncio.run(api.delete_task(created.id))
    assert ei3.value.status == 404


def test_api_settings_and_overview(monkeypatch):
    monkeypatch.setattr("doclens.web_v2.deps.get_config", lambda: SimpleNamespace(imap_host="imap.x"))
    out = asyncio.run(api.update_settings(AutomationSettingsUpdate(
        max_concurrent=2, mail_poll_enabled=True, mail_poll_keywords="工蜂",
        mail_poll_interval_seconds=120, mail_poll_days=5,
    )))
    assert out.max_concurrent == 2 and out.mail_poll_enabled is True
    r = store.create_run(origin="schedule", title="T", instruction="i")
    ov = asyncio.run(api.overview())
    assert ov.imap_configured is True
    assert ov.settings.max_concurrent == 2
    assert [x.id for x in ov.queued] == [r["id"]]
    assert ov.running == []

    monkeypatch.setattr("doclens.web_v2.deps.get_config", lambda: SimpleNamespace(imap_host=None))
    assert asyncio.run(api.overview()).imap_configured is False


def test_api_stop_run_queued_and_terminal():
    r = store.create_run(origin="schedule", title="T", instruction="i")
    res = asyncio.run(api.stop_run(r["id"]))
    assert res["stopped"] is True
    assert res["run"].status == "canceled"
    res2 = asyncio.run(api.stop_run(r["id"]))
    assert res2["stopped"] is False
    with pytest.raises(CortexAPIError) as ei:
        asyncio.run(api.stop_run("missing"))
    assert ei.value.status == 404
