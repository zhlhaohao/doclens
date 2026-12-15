"""自动化编排运行器（ADR-0138）。

- 调度：定时任务到期 → 入队一次「自动编排运行」（单位 = 运行，不是员工派活）；
  周期任务上一轮未结束则跳过本轮；错过的触发丢弃不补（启动时对账重算）。
- 队列：并发上限（项目本地 .env 的 CORTEX_AUTOMATION_MAX_CONCURRENT）限制同时
  running 的运行数，超出的 queued 等待，空槽即出队。
- 执行：每次运行新建普通主会话，后台加载 employee-orchestrator 技能跑一个
  回合（自动模式：禁用 ask_user_question，注入自动模式指令，跳过确认环节）。
- 邮件轮询：IMAP 拉取最近 N 天来自本人的邮件，主题命中关键词且 Message-ID
  未处理 → 邮件正文作为一次性运行入队；仅邮件触发的运行发送「已创建 / 已结束」
  通知邮件（旁路：失败只记日志与面板标记）。
"""
from __future__ import annotations

import asyncio
import email
import imaplib
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from email.policy import default as _email_policy
from email.utils import parseaddr
from typing import Any, Optional

from doclens.web_v2 import automation_store as store

logger = logging.getLogger(__name__)

SCHEDULE_KINDS = ("once", "daily", "weekly", "hourly", "interval")

#: 通知邮件的主题前缀——邮件轮询必须跳过它们（否则自发的「已创建/已结束」
#: 通知会被当成新邮件再次触发，形成自我循环）
NOTICE_SUBJECT_PREFIX = "【自动化编排】"

#: 自动模式指令（追加在系统提示词尾部；无人在场，跳过确认环节）
AUTO_MODE_GUIDANCE = """

## 自动编排模式（无人值守）

本次会话由自动化任务触发，**没有人在场**：
- 用户交互工具已被禁用（没有 ask_user_question）。不要尝试向用户提问。
- 任务文本本身就是用户已经下达的指令：**跳过派活前的用户同意与可数要求的逐条确认**——
  直接按 employee-orchestrator 技能的规则，从任务文本提取可数要求（requirements，
  没有就传 []）与验收标准（acceptance_criteria），自主 list_employees 选人并
  dispatch_employee。
- 仍然必须用 wait_assignment 等到全部派活有结局后再给出最终回答，不提前收尾。
- 跨工作目录的访问会被门禁直接拦截（无交互渠道 fail-closed）：换工作目录内的方案。
"""

# ---------------------------------------------------------------------------
# 调度规则：校验 + 下次执行时间计算
# ---------------------------------------------------------------------------


def parse_dt(value: str) -> datetime:
    """ISO 时间串 → aware UTC。naive 视为本机本地时（datetime-local 输入）。"""
    dt = datetime.fromisoformat(str(value).strip())
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _as_int(value: Any, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是整数") from None


def _parse_hhmm(value: Any) -> tuple[int, int]:
    text = str(value or "").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})$", text)
    if not m:
        raise ValueError("time 须为 HH:MM 格式")
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError("time 超出范围")
    return hh, mm


def validate_schedule(kind: str, schedule: dict) -> None:
    """校验调度规则的结构；不合法抛 ValueError（API 层转 400）。"""
    if kind not in SCHEDULE_KINDS:
        raise ValueError(f"schedule_kind 非法：{kind!r}")
    schedule = schedule or {}
    if kind == "once":
        raw = schedule.get("run_at")
        if not raw:
            raise ValueError("「单次」须提供 run_at")
        try:
            parse_dt(raw)
        except Exception:  # noqa: BLE001
            raise ValueError("run_at 不是合法时间") from None
    elif kind == "daily":
        _parse_hhmm(schedule.get("time"))
    elif kind == "weekly":
        wd = _as_int(schedule.get("weekday"), "weekday")
        if not (0 <= wd <= 6):
            raise ValueError("weekday 须在 0–6（0=周一）")
        _parse_hhmm(schedule.get("time"))
    elif kind == "hourly":
        minute = _as_int(schedule.get("minute"), "minute")
        if not (0 <= minute <= 59):
            raise ValueError("minute 须在 0–59")
    elif kind == "interval":
        minutes = _as_int(schedule.get("minutes"), "minutes")
        if minutes < 1:
            raise ValueError("间隔至少 1 分钟")


def compute_next_run(kind: str, schedule: dict, after: datetime) -> datetime:
    """按调度规则计算 ``after`` 之后的下一次执行时间（返回 aware UTC）。"""
    schedule = schedule or {}
    if kind == "once":
        return parse_dt(schedule["run_at"])
    local = after.astimezone()
    if kind == "daily":
        hh, mm = _parse_hhmm(schedule.get("time"))
        cand = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if cand <= local:
            cand += timedelta(days=1)
        return cand.astimezone(timezone.utc)
    if kind == "weekly":
        wd = _as_int(schedule.get("weekday"), "weekday")
        hh, mm = _parse_hhmm(schedule.get("time"))
        cand = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        days_ahead = (wd - cand.weekday()) % 7
        cand += timedelta(days=days_ahead)
        if cand <= local:
            cand += timedelta(days=7)
        return cand.astimezone(timezone.utc)
    if kind == "hourly":
        minute = _as_int(schedule.get("minute"), "minute")
        cand = local.replace(minute=minute, second=0, microsecond=0)
        if cand <= local:
            cand += timedelta(hours=1)
        return cand.astimezone(timezone.utc)
    if kind == "interval":
        minutes = _as_int(schedule.get("minutes"), "minutes")
        return after + timedelta(minutes=minutes)
    raise ValueError(f"schedule_kind 非法：{kind!r}")


def next_run_for_task(kind: str, schedule: dict, now: Optional[datetime] = None) -> str:
    """创建/修改任务时计算 next_run_at（校验规则 + 单次拒绝过去时间）。"""
    validate_schedule(kind, schedule)
    now = now or datetime.now(timezone.utc)
    if kind == "once":
        run_at = compute_next_run(kind, schedule, now)
        if run_at <= now:
            raise ValueError("单次任务的时间已过")
        return _iso(run_at)
    return _iso(compute_next_run(kind, schedule, now))


# ---------------------------------------------------------------------------
# 邮件轮询（IMAP）
# ---------------------------------------------------------------------------


def _html_to_text(html: str) -> str:
    import html as _html

    text = re.sub(r"<style.*?</style>", "", html, flags=re.S | re.I)
    text = re.sub(r"<script.*?</script>", "", text, flags=re.S | re.I)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(?:p|div|li|tr|h[1-6])>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return _html.unescape(text).strip()


def extract_body_text(msg: Any) -> str:
    """邮件正文 → 纯文本（优先 text/plain，只有 HTML 时去标签）。"""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
    except Exception:  # noqa: BLE001 — 畸形邮件按无正文处理
        part = None
    if part is None:
        return ""
    try:
        content = part.get_content()
    except Exception:  # noqa: BLE001
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        content = payload.decode(charset, errors="replace")
    if not isinstance(content, str):
        content = str(content)
    if part.get_content_type() == "text/html":
        content = _html_to_text(content)
    return content.strip()


def _imap_connect(cfg: Any) -> imaplib.IMAP4:
    host = getattr(cfg, "imap_host", None)
    if not host:
        raise RuntimeError("未配置 IMAP_HOST")
    port = int(getattr(cfg, "imap_port", 993) or 993)
    security = (getattr(cfg, "imap_security", "ssl") or "ssl").lower()
    timeout = float(getattr(cfg, "imap_timeout", 30.0) or 30.0)
    if security == "ssl":
        client: imaplib.IMAP4 = imaplib.IMAP4_SSL(host, port, timeout=timeout)
    else:
        client = imaplib.IMAP4(host, port, timeout=timeout)
        if security == "starttls":
            client.starttls()
    user = getattr(cfg, "imap_user", None)
    if user:
        client.login(user, getattr(cfg, "imap_password", None) or "")
        # IMAP ID 扩展（RFC 2971）：网易 163 等邮箱要求登录后先发 ID 才允许
        # SELECT（否则 EXAMINE 返回「Unsafe Login. Please contact kefu@188.com」）。
        # 服务器不支持 ID 时忽略（xatom 抛错/返回 NO 都不影响后续）。
        try:
            client.xatom("ID", '("name" "doclens" "version" "1.0" "vendor" "doclens")')
        except Exception as e:  # noqa: BLE001
            logger.debug("IMAP ID not supported/ignored: %s", e)
    return client


def _fetch_bytes(data: Any) -> bytes:
    for item in data or []:
        if (
            isinstance(item, tuple)
            and len(item) >= 2
            and isinstance(item[1], (bytes, bytearray))
        ):
            return bytes(item[1])
    return b""


def _self_addresses(cfg: Any) -> set[str]:
    addrs = {
        (getattr(cfg, "imap_user", None) or "").strip().lower(),
        (getattr(cfg, "smtp_from", None) or "").strip().lower(),
        (getattr(cfg, "smtp_user", None) or "").strip().lower(),
    }
    return {a for a in addrs if "@" in a}


def _keyword_list(raw: str) -> list[str]:
    return [k.strip().lower() for k in re.split(r"[,，;；]+", raw or "") if k.strip()]


def poll_mail_once(settings: Optional[dict] = None) -> int:
    """轮询一次邮箱：命中关键词的本人邮件 → 建一次性运行并入队。返回新建数量。"""
    from doclens.web_v2.deps import get_config

    cfg = get_config()
    settings = settings or store.read_settings()
    if not getattr(cfg, "imap_host", None):
        logger.info("mail poll skipped: IMAP_HOST not configured")
        return 0
    keywords = _keyword_list(settings.get("mail_poll_keywords") or "")
    if not keywords:
        logger.info("mail poll skipped: no keywords")
        return 0
    days = int(settings.get("mail_poll_days") or 7)
    self_addrs = _self_addresses(cfg)
    if not self_addrs:
        logger.info("mail poll skipped: no self address (IMAP_USER/SMTP_FROM/SMTP_USER)")
        return 0

    created = 0
    client = _imap_connect(cfg)
    try:
        typ, _ = client.select("INBOX", readonly=True)
        if typ != "OK":
            raise RuntimeError("无法打开 INBOX")
        since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
        typ, data = client.uid("search", None, f'(SINCE "{since}")')
        if typ != "OK" or not data or not data[0]:
            return 0
        uids = data[0].split()
        for uid in uids:
            uid_s = uid.decode() if isinstance(uid, (bytes, bytearray)) else str(uid)
            try:
                typ, hdr_data = client.uid("fetch", uid, "(BODY.PEEK[HEADER])")
                if typ != "OK":
                    continue
                hdr = email.message_from_bytes(
                    _fetch_bytes(hdr_data), policy=_email_policy
                )
                from_addr = parseaddr(str(hdr.get("From") or ""))[1].strip().lower()
                if from_addr not in self_addrs:
                    continue
                subject = str(hdr.get("Subject") or "")
                if subject.strip().startswith(NOTICE_SUBJECT_PREFIX):
                    continue  # 自己发出的通知邮件，防止回环
                subj_low = subject.lower()
                if not any(k in subj_low for k in keywords):
                    continue
                message_id = (
                    str(hdr.get("Message-ID") or "").strip()
                    or f"imap-uid:{uid_s}"
                )
                if store.mail_seen(message_id):
                    continue
                typ, full_data = client.uid("fetch", uid, "(BODY.PEEK[])")
                if typ != "OK":
                    continue
                msg = email.message_from_bytes(
                    _fetch_bytes(full_data), policy=_email_policy
                )
                body = extract_body_text(msg)
                if not body.strip():
                    store.mark_mail_processed(message_id, subject=subject)
                    logger.info("mail poll: empty body, skipped (%s)", subject[:60])
                    continue
                title = subject.strip()[:80] or body.strip()[:20] or "邮件任务"
                run = store.create_run(
                    origin="mail", instruction=body, title=title,
                    mail_message_id=message_id, mail_subject=subject,
                )
                store.mark_mail_processed(message_id, subject=subject, run_id=run["id"])
                send_created_notice(run, settings)
                created += 1
                logger.info("mail poll: created automation run %s (%s)", run["id"], title[:60])
            except Exception as e:  # noqa: BLE001 — 单封邮件失败不影响其余
                logger.warning("mail poll: message %s failed: %s", uid_s, e)
                continue
    finally:
        try:
            client.logout()
        except Exception:  # noqa: BLE001
            pass
    return created


# ---------------------------------------------------------------------------
# 通知邮件（仅邮件触发的运行；旁路失败不阻塞）
# ---------------------------------------------------------------------------


def _send_notification(*, subject: str, body: str) -> str:
    """发通知邮件给本人。返回 'sent' | 'failed'（失败只记日志）。"""
    try:
        from doclens.web_v2.deps import get_config
        from doclens.mailer.client import send_mail

        cfg = get_config()
        to = (getattr(cfg, "smtp_from", None) or getattr(cfg, "smtp_user", None) or "").strip()
        if not to:
            logger.info("automation notice skipped: SMTP_FROM/SMTP_USER not configured")
            return "failed"
        send_mail(cfg=cfg, to=[to], subject=subject, body=body, html=False, signature=False)
        return "sent"
    except Exception as e:  # noqa: BLE001
        logger.warning("automation notice send failed: %s", e)
        return "failed"


def _queue_lines(exclude_run_id: Optional[str] = None) -> list[str]:
    lines: list[str] = []
    for r in store.running_runs():
        if r["id"] == exclude_run_id:
            continue
        lines.append(f"- [运行中] {r['title'] or r['id']}（开始于 {r['started_at'] or '-'}）")
    for r in store.queued_runs():
        if r["id"] == exclude_run_id:
            continue
        lines.append(f"- [排队中] {r['title'] or r['id']}")
    if not lines:
        lines.append("- （无）")
    return lines


def send_created_notice(run: dict, settings: Optional[dict] = None) -> str:
    """邮件触发运行的「已创建」通知（含排队位置与当前队列）。"""
    settings = settings or store.read_settings()
    all_q = store.queued_runs()
    pos = next((i + 1 for i, r in enumerate(all_q) if r["id"] == run["id"]), 1)
    body = "\n".join([
        "自动编排任务已创建（邮件触发）。",
        "",
        f"任务：{run['title']}",
        f"邮件主题：{run.get('mail_subject') or ''}",
        f"排队位置：第 {pos} 位（并发上限 {settings['max_concurrent']}）",
        "",
        "当前任务队列：",
        *_queue_lines(),
    ])
    status = _send_notification(
        subject=f"{NOTICE_SUBJECT_PREFIX}任务已创建：{run['title']}",
        body=body,
    )
    store.update_run(run["id"], notice_created=status)
    return status


def _session_output_excerpt(session_id: Optional[str], limit: int = 2000) -> str:
    if not session_id:
        return ""
    try:
        from doclens.web_v2.deps import get_sessions_store

        s = get_sessions_store()
        for item in reversed(s.get_detail(session_id)):
            if item.kind == "message_ai":
                try:
                    import json

                    payload = json.loads(item.payload)
                except Exception:  # noqa: BLE001
                    continue
                content = payload.get("content", "") if isinstance(payload, dict) else ""
                if content:
                    return str(content)[:limit]
    except Exception as e:  # noqa: BLE001
        logger.warning("automation output excerpt failed: %s", e)
    return ""


def send_finished_notice(run: dict, *, status: str, error: str = "") -> str:
    """邮件触发运行的「已结束」通知（结局 + 会话 + 输出摘要 + 当前队列）。"""
    lines = [
        "自动编排任务已结束（邮件触发）。",
        "",
        f"任务：{run['title']}",
        f"结局：{status}",
    ]
    if error:
        lines.append(f"错误：{error}")
    if run.get("session_id"):
        lines.append(f"会话：{run['session_id']}")
    excerpt = _session_output_excerpt(run.get("session_id"))
    if excerpt:
        lines += ["", "输出摘要：", excerpt]
    lines += ["", "当前任务队列：", *_queue_lines(exclude_run_id=run["id"])]
    status_s = _send_notification(
        subject=f"{NOTICE_SUBJECT_PREFIX}任务已结束：{run['title']}（{status}）",
        body="\n".join(lines),
    )
    store.update_run(run["id"], notice_finished=status_s)
    return status_s


# ---------------------------------------------------------------------------
# 一次自动编排运行（后台主会话回合，自动模式）
# ---------------------------------------------------------------------------

#: 自动模式禁用的用户交互工具（ask_user_question 是 GUI 唯一交互通道）
AUTO_DISABLED_TOOLS = frozenset({"ask_user_question"})


def filter_auto_mode_tools(tools: list[dict]) -> list[dict]:
    """自动模式工具过滤：去掉用户交互工具，其余保持原序。"""
    return [t for t in tools if t.get("name") not in AUTO_DISABLED_TOOLS]


async def _execute_run(run: dict) -> None:
    """执行一个自动编排运行：新建主会话 + 加载编排技能 + 自动模式回合。"""
    from doclens.agent_prompt import (
        KB_SYSTEM_PROMPT_EXTRA,
        kb_root_guidance,
        tool_round_limit_kwargs,
    )
    from doclens.memory import memory_guidance
    from doclens.web_v2 import chat_runner
    from doclens.web_v2.api._chat_emitter import ChatEventEmitter
    from doclens.web_v2.api._chat_markers import LOADED_SKILL_MARKER
    from doclens.web_v2.api._chat_slash import slash_hint_content
    from doclens.web_v2.chat_interrupt import (
        register_interrupt,
        register_interrupt_hook,
        unregister_interrupt,
        unregister_interrupt_hook,
    )
    from doclens.web_v2.conversation_turn import base_streaming_config
    from doclens.web_v2.deps import get_agent, get_config, get_sessions_store
    from doclens.web_v2.employee_service import ORCHESTRATOR_SKILL
    from doclens.web_v2.fallback_resolver import QuotaFallbackResolver, preset_label
    from doclens.web_v2.round_finalizer import persist_round
    from doclens.web_v2.sessions_store import SessionSummary, SessionType
    from doclens.web_v2.skill_refs import curate_skill_references
    from doclens.web_v2.turn_extensions import TurnContext, build_turn_extensions
    from planify.core.llm import LLMTracer
    from planify.streaming.runner import StreamingAgent
    from planify.streaming.waiter import get_global_waiter

    run_id = run["id"]
    instruction = run["instruction"]
    store_ = get_sessions_store()

    async def _finish(status: str, *, error: str = "", excerpt: str = "") -> None:
        upd = store.update_run(run_id, status=status, outcome=status,
                               error=error[:2000], finished_at=store.now_iso())
        if run.get("origin") == "mail" and upd is not None:
            try:
                await asyncio.to_thread(send_finished_notice, upd, status=status, error=error)
            except Exception as e:  # noqa: BLE001
                logger.warning("automation finish notice failed: %s", e)

    try:
        agent = get_agent()
        runtime = agent.runtime
    except Exception as e:  # noqa: BLE001
        logger.exception("automation run %s: agent unavailable: %s", run_id, e)
        await _finish("failed", error=f"agent 不可用：{e}")
        return

    # 新建主会话（普通 chat 会话、mode=skill → 提取式引文；出现在历史列表）
    title_core = (run.get("title") or instruction[:20]).strip()[:20]
    session_id = store_.new_session_id()
    now = datetime.now(timezone.utc)
    try:
        store_.create(SessionSummary(
            id=session_id, type=SessionType.CHAT,
            title=f"自动编排 · {title_core}", preview=instruction[:120],
            mode="skill", created_at=now, updated_at=now,
        ))
        store_.ensure_message_user(session_id, instruction)
        store.update_run(run_id, session_id=session_id)
        run["session_id"] = session_id
    except Exception as e:  # noqa: BLE001
        logger.exception("automation run %s: create session failed: %s", run_id, e)
        await _finish("failed", error=f"创建会话失败：{e}")
        return

    history = store_.get_chat_history(session_id)
    if history and history[-1].get("role") == "user" and history[-1].get("content") == instruction:
        history.pop()
    # 后台加载编排技能：与手动斜杠调用同一条 hint 消息对（不改用户消息原文）
    history.append({"role": "user", "content": slash_hint_content(ORCHESTRATOR_SKILL)})
    history.append({"role": "assistant", "content": "Noted."})

    turn_extensions = build_turn_extensions()
    turn_ctx = TurnContext(
        session_id=session_id, message=instruction,
        slash_skill=ORCHESTRATOR_SKILL, history=history, store=store_,
        loaded_skills=lambda: set(),
    )
    try:
        contribution = turn_extensions.prepare(turn_ctx)
    except Exception as e:  # noqa: BLE001
        logger.warning("automation run %s: turn extensions prepare failed: %s", run_id, e)
        contribution = None
    if contribution is not None and contribution.history_prefix:
        history.extend(contribution.history_prefix)

    interrupt = register_interrupt(session_id)

    def _kill_shells() -> None:
        try:
            from planify.tools.basic import kill_session_shell_procs

            kill_session_shell_procs(session_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("automation run %s: kill shells failed: %s", run_id, e)

    def _business_stop() -> None:
        if contribution is not None and contribution.stop_hook is not None:
            try:
                contribution.stop_hook()
            except Exception as e:  # noqa: BLE001
                logger.warning("automation run %s: stop hook failed: %s", run_id, e)

    register_interrupt_hook(session_id, _kill_shells)
    if contribution is not None and contribution.stop_hook is not None:
        register_interrupt_hook(session_id, _business_stop)

    emitter = ChatEventEmitter(
        queue=None, context_window=runtime.config.planify_context_window,
    )
    tool_handlers = {**runtime.tool_handlers}
    # 自动模式：禁用用户交互（ask_user_question 不注册、handler 摘除）
    tool_handlers.pop("ask_user_question", None)
    if contribution is not None and contribution.active:
        turn_extensions.bind_handlers(turn_ctx, tool_handlers)
    runtime_tools = filter_auto_mode_tools(runtime.tools)
    tools_for_turn = runtime_tools + (contribution.tools if contribution is not None else [])
    turn_limits = tool_round_limit_kwargs(runtime.config)
    turn_limits["parallel_safe_tools"] = frozenset(
        turn_limits.get("parallel_safe_tools") or ()
    ) | (contribution.parallel_safe_tools if contribution is not None else frozenset())

    # 兜底模型（与主会话 chat.py 同口径）
    try:
        cfg = get_config()
        preset_name = getattr(cfg, "active_llm_preset", "") or ""
        fallback_resolver = QuotaFallbackResolver(
            current_model_id=getattr(runtime.config, "model_id", "") or "",
            current_base_url=getattr(runtime.config, "base_url", "") or "",
            window_pct=getattr(cfg, "fallback_window_used_pct", 80),
            balance_min=getattr(cfg, "fallback_balance_min", 10.0),
            thinking_depth=getattr(runtime.config, "planify_thinking_depth", None),
            current_preset_name=preset_name,
        )
        fallback_base_label = preset_label({
            "name": preset_name,
            "model_id": getattr(runtime.config, "model_id", "") or "",
        })
    except Exception as e:  # noqa: BLE001
        logger.warning("automation run %s: fallback resolver init failed: %s", run_id, e)
        fallback_resolver = None
        fallback_base_label = ""

    system_extra = (
        KB_SYSTEM_PROMPT_EXTRA
        + kb_root_guidance(agent.workdir)
        + memory_guidance()
        + AUTO_MODE_GUIDANCE
    )

    from planify.core.config import injection_ack_enabled

    sa = StreamingAgent(
        client=runtime.client,
        model=runtime.model,
        tools=tools_for_turn,
        tool_handlers=tool_handlers,
        emitter=emitter,
        config=base_streaming_config(
            runtime, injection_ack=injection_ack_enabled(), **turn_limits,
        ),
        waiter=get_global_waiter(),
        todo_manager=runtime.todo_mgr,
        bg_manager=runtime.bg_mgr,
        bus=runtime.bus,
        skills_loader=runtime.skills,
        logger_instance=runtime.logger,
        runtime=runtime,
        interrupt_event=interrupt,
        system_prompt_extra=system_extra,
        tracer=LLMTracer.create(label="main", session_key=session_id, workdir=agent.workdir),
        fallback_resolver=fallback_resolver,
        fallback_base_label=fallback_base_label,
        pending_work_check=(
            turn_extensions.pending_work_check(turn_ctx)
            if contribution is not None else None
        ),
    )

    current_task = asyncio.current_task()
    if current_task is not None:
        if not chat_runner.try_register(session_id, current_task, emitter=emitter):
            unregister_interrupt(session_id, interrupt)
            unregister_interrupt_hook(session_id, _kill_shells)
            await _finish("failed", error="会话登记失败")
            return

    round_start = len(history)
    curated_text: Optional[str] = None
    status = "completed"
    error = ""
    try:
        try:
            await sa.run_stream(history, instruction, session_id)
            try:
                curated_text = curate_skill_references(
                    emitter.get_full_text(), runtime.config.workdir,
                    list(emitter.tool_calls),
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("automation run %s: curate refs failed: %s", run_id, e)
                curated_text = emitter.get_full_text()
            if emitter.error:
                status = "failed"
                error = str(emitter.error)
        except asyncio.CancelledError:
            status = "stopped" if interrupt.is_set() else "interrupted"
            raise
        except Exception as e:  # noqa: BLE001
            logger.exception("automation run %s: turn crashed: %s", run_id, e)
            status = "failed"
            error = f"{type(e).__name__}: {e}"
    finally:
        if interrupt.is_set() and status == "completed":
            status = "stopped"
        try:
            persist_round(
                store_, session_id, history=history, message=instruction,
                agent=sa, emitter=emitter, round_start=round_start,
                loaded_skill_marker=LOADED_SKILL_MARKER,
                display_text=curated_text, interrupt_event=interrupt,
            )
        except BaseException as e:  # noqa: BLE001 — 收尾不得因取消/异常丢状态
            logger.warning("automation run %s: persist round failed: %s", run_id, e)
        # 先落结局（DB + 结束通知），再做可被取消打断的 await 清理
        try:
            await _finish(status, error=error)
        except BaseException as e:  # noqa: BLE001
            logger.warning("automation run %s: finish bookkeeping failed: %s", run_id, e)
        unregister_interrupt(session_id, interrupt)
        unregister_interrupt_hook(session_id, _kill_shells)
        if contribution is not None and contribution.stop_hook is not None:
            unregister_interrupt_hook(session_id, _business_stop)
        if contribution is not None and contribution.active:
            try:
                await turn_extensions.finish(turn_ctx, contribution)
            except BaseException:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# 调度 / 队列 worker 线程
# ---------------------------------------------------------------------------

_main_loop: Optional[asyncio.AbstractEventLoop] = None


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    """绑定 ASGI 主事件循环（lifespan 启动时调用）。"""
    global _main_loop
    _main_loop = loop


def _advance_task(task: dict, now: datetime) -> None:
    """任务执行/跳过后推进 next_run_at；单次任务出队后标过期并停用。"""
    if task["schedule_kind"] == "once":
        store.update_task(
            task["id"], next_run_at=None, enabled=False, expired=True,
            last_run_at=_iso(now),
        )
        return
    try:
        nxt = compute_next_run(task["schedule_kind"], task["schedule"], now)
        nxt_iso = _iso(nxt)
    except Exception as e:  # noqa: BLE001 — 规则坏掉时不无限重试
        logger.warning("automation task %s: next_run compute failed: %s", task["id"], e)
        nxt_iso = None
    store.update_task(task["id"], next_run_at=nxt_iso, last_run_at=_iso(now))


def reconcile_tasks_on_startup() -> int:
    """启动对账：错过的触发丢弃不补——周期任务重算下次，单次任务标过期。"""
    now = datetime.now(timezone.utc)
    now_s = now.isoformat(timespec="seconds")
    fixed = 0
    for task in store.list_tasks():
        if not task["enabled"] or task["expired"]:
            continue
        if task["next_run_at"] and task["next_run_at"] > now_s:
            continue
        if task["schedule_kind"] == "once":
            store.update_task(task["id"], next_run_at=None, enabled=False, expired=True)
        else:
            try:
                nxt = compute_next_run(task["schedule_kind"], task["schedule"], now)
            except Exception:  # noqa: BLE001
                nxt = None
            store.update_task(task["id"], next_run_at=_iso(nxt) if nxt else None)
        fixed += 1
    return fixed


def _dispatch_queued(now_s: str) -> int:
    """有空槽就出队：把 queued 的运行标 running 并在主循环上启动执行任务。"""
    settings = store.read_settings()
    running = store.running_runs()
    free = max(0, int(settings["max_concurrent"]) - len(running))
    if free <= 0:
        return 0
    loop = _main_loop
    started = 0
    for run in store.queued_runs()[:free]:
        store.update_run(run["id"], status=store.RUN_STATUS_RUNNING, started_at=now_s)
        if loop is None or loop.is_closed():
            store.update_run(
                run["id"], status=store.RUN_STATUS_FAILED,
                outcome="failed", error="事件循环不可用", finished_at=now_s,
            )
            continue
        try:
            asyncio.run_coroutine_threadsafe(_execute_run(run), loop)
            started += 1
        except Exception as e:  # noqa: BLE001
            logger.warning("automation run %s: schedule on loop failed: %s", run["id"], e)
            store.update_run(
                run["id"], status=store.RUN_STATUS_FAILED,
                outcome="failed", error=str(e), finished_at=now_s,
            )
    return started


class AutomationWorker:
    """常驻调度线程：定时到点入队 + 邮件轮询 + 队列出队。"""

    def __init__(self) -> None:
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_mail_poll_at = 0.0
        self._lifecycle_lock = threading.Lock()
        from doclens.worker_lifecycle import WorkerStopState

        self._lifecycle = WorkerStopState()

    def start(self) -> bool:
        if not self._lifecycle.can_start("AutomationWorker", self._thread):
            return False
        if self._thread is not None:
            self._thread = None
        self._lifecycle.clear()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="automation-worker", daemon=True
        )
        self._thread.start()
        logger.info("AutomationWorker started")
        return True

    def stop(self, timeout: float = 5.0) -> bool:
        from doclens.worker_lifecycle import join_thread

        self._stop_event.set()
        if not join_thread(self._thread, timeout):
            self._lifecycle.begin()
            logger.warning("AutomationWorker stop timeout (%.1fs)", timeout)
            return False
        self._thread = None
        self._lifecycle.clear()
        return True

    @property
    def stopping(self) -> bool:
        return self._lifecycle.stopping

    def _run(self) -> None:
        try:
            n = store.mark_running_interrupted_on_startup()
            if n:
                logger.info("automation: marked %d interrupted run(s) on startup", n)
            fixed = reconcile_tasks_on_startup()
            if fixed:
                logger.info("automation: reconciled %d missed task trigger(s)", fixed)
        except Exception as e:  # noqa: BLE001
            logger.warning("automation startup reconcile failed: %s", e)
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception as e:  # noqa: BLE001 — 循环永不因单次异常退出
                logger.exception("AutomationWorker tick error: %s", e)
            self._stop_event.wait(1.0)

    def _tick(self) -> None:
        now = datetime.now(timezone.utc)
        now_s = now.isoformat(timespec="seconds")
        # 1. 定时任务到点 → 入队（周期任务上一轮未结束则跳过本轮）
        for task in store.due_tasks(now_s):
            active = store.active_run_for_task(task["id"])
            if active is not None:
                logger.info(
                    "automation task %s (%s) skipped: previous run still active",
                    task["id"], task["name"],
                )
                _advance_task(task, now)
                continue
            try:
                store.create_run(
                    task_id=task["id"], origin="schedule",
                    title=task["name"], instruction=task["instruction"],
                )
            except Exception as e:  # noqa: BLE001
                logger.warning("automation task %s: enqueue failed: %s", task["id"], e)
            _advance_task(task, now)
        # 2. 邮件轮询（项目本地开关；同机多实例各开各的）
        settings = store.read_settings()
        if settings["mail_poll_enabled"]:
            now_mono = time.monotonic()
            interval = float(settings["mail_poll_interval_seconds"] or 300)
            if self._last_mail_poll_at == 0.0 or now_mono - self._last_mail_poll_at >= interval:
                self._last_mail_poll_at = now_mono
                try:
                    poll_mail_once(settings)
                except Exception as e:  # noqa: BLE001
                    logger.warning("automation mail poll failed: %s", e)
        # 3. 队列出队
        _dispatch_queued(now_s)


# 单例（由 app lifespan / deps 启动与停止）
_worker: Optional[AutomationWorker] = None
_worker_lock = threading.Lock()


def get_worker() -> Optional[AutomationWorker]:
    return _worker


def start_worker() -> bool:
    global _worker
    with _worker_lock:
        if _worker is not None and _worker.stopping:
            logger.warning("AutomationWorker stopping, refuse to start another")
            return False
        if _worker is not None and _worker._thread is not None and _worker._thread.is_alive():
            return False
        w = AutomationWorker()
        ok = w.start()
        if ok:
            _worker = w
        return ok


def stop_worker(timeout: float = 5.0) -> bool:
    global _worker
    with _worker_lock:
        w = _worker
    if w is None:
        return True
    ok = w.stop(timeout=timeout)
    if ok:
        with _worker_lock:
            if _worker is w:
                _worker = None
    return ok


def stop_run(run_id: str) -> Optional[dict]:
    """停止指定运行：queued → canceled；running → 中断信号 + 取消任务。"""
    from doclens.web_v2 import chat_interrupt, chat_runner

    run = store.get_run(run_id)
    if run is None:
        return None
    if run["status"] == store.RUN_STATUS_QUEUED:
        store.update_run(
            run_id, status=store.RUN_STATUS_CANCELED,
            outcome="canceled", finished_at=store.now_iso(),
        )
        return store.get_run(run_id)
    if run["status"] != store.RUN_STATUS_RUNNING:
        return run
    sid = run.get("session_id")
    if sid:
        chat_interrupt.request_stop(sid)
        task = chat_runner.get_task(sid)
        if task is not None and not task.done():
            task.cancel()
    return store.get_run(run_id)
