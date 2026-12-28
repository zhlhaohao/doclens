"""数字员工派活循环（ADR-0070/0063/0066）。

一个派活 = 一个独立会话里的自驱循环，直至达标 / 轮数耗尽 / 评审失败 /
用户停止 / 已中断。两种工作模式（员工配置 ``work_mode``）：

- ``work_first``（缺省）：工作回合 → 评审回合 → 返工指令。
- ``review_first``（ADR-0071）：预检（不计迭代）→ 零 issues 且达标则直接结束，
  否则修复指令 → 修复 → 复审 → 返工…。写入边界 = 知识库工作目录
  （问题导向写入），非产物目录。

模块分两层：

- **纯函数层**（可单测，无 I/O 副作用）：``resolve_tools``、``build_system_extra``、
  ``build_brief``、``build_rework_order``、``list_artifacts``、``has_deliverable``、
  ``collect_review_material``、``build_review_messages``、``parse_review``、
  ``bind_write_boundary``、``tool_catalog``。
- **运行时层**：``dispatch``（启动后台 task）、``stop``、``running_for``、
  ``mark_interrupted_on_startup``。

状态留档：派活开始 / 每次评审 / 派活结束各落一条自定义 kind 条目
（``assignment_start`` / ``review`` / ``assignment_end``），回放层忽略、
展示层渲染；进程重启后「有开始无结束」的派活补记中断结局。

停止复用既有 ``POST /chat/stop``：派活 task 经 ``chat_runner.try_register``
登记、中断事件经 ``register_interrupt`` 登记——信号 + 杀 shell + cancel 三层
语义零改动可用；``POST /chat`` 的 409 预检天然实现「派活中禁发消息」。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from doclens.web_v2 import employee_requirements as reqs
from doclens.web_v2.chat_interrupt import register_interrupt, request_stop, unregister_interrupt
from doclens.web_v2.chat_runner import get_task, try_register
from doclens.web_v2.fallback_resolver import QuotaFallbackResolver
from doclens.web_v2.round_finalizer import persist_round

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

SESSION_MODE = "employee"          # sessions.mode 标记
KIND_START = "assignment_start"
KIND_REVIEW = "review"
KIND_END = "assignment_end"
KIND_DELIVERY = "delivery"
REWORK_TAG = "rework-order"
PRE_REVIEW_TAG = "pre-review-order"
FIX_TAG = "fix-order"

#: 工作模式（ADR-0071）
MODE_WORK_FIRST = "work_first"
MODE_REVIEW_FIRST = "review_first"

#: 评审阶段（review payload.phase）：预检 | 评审/复审
PHASE_REVIEW = "review"
PHASE_PRE_REVIEW = "pre_review"

DELIVERY_TOOL_SCHEMA = {
    "name": "submit_deliverables",
    "description": (
        "在工作回合完成交付后调用，申报交付物路径与用途。路径相对知识库工作目录；"
        "先评后做还须列出实际修改的既有文件。此工具只负责交接，不代替后续评审。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "summary": {"type": "string", "description": "一两句话说明交付内容"},
            "deliverables": {
                "type": "array", "items": {"type": "object", "properties": {
                    "path": {"type": "string", "description": "相对知识库工作目录的文件或目录路径"},
                    "kind": {"type": "string", "description": "产物类型或格式"},
                    "description": {"type": "string", "description": "用途，供后续编排步骤使用"},
                }, "required": ["path", "description"]},
            },
            "modified_files": {"type": "array", "items": {"type": "string"},
                               "description": "先评后做实际修改的既有文件（相对工作目录）"},
        },
        "required": ["summary", "deliverables"],
    },
}

#: 对全部数字员工无条件不可用的工具（ADR-0063）：向人提问、子代理、后台任务、
#: 技能加载（走预加载）、团队协作、手动压缩、任务管理。
FORBIDDEN_TOOLS: frozenset[str] = frozenset({
    "ask_user_question", "ask_user", "user_confirm",
    "task",
    "background_run", "check_background",
    # ADR-0067：递归派活禁止；主会话工具从不进共享 runtime，这里再 fail-closed。
    "list_employees", "dispatch_employee", "get_assignment", "wait_assignment", "stop_assignment",
    "spawn_teammate", "list_teammates", "send_message", "read_inbox", "broadcast",
    "shutdown_request", "plan_approval", "idle",
    "compress",
    "TodoWrite",
})

#: 有写入能力的内置 shell 工具（授权界面提示「写入不受产物目录硬保证」）
SHELL_TOOLS: frozenset[str] = frozenset({"bash", "powershell"})

#: 注入型工具：**不在全局注册表**（``runtime.tools``）、只在员工派活时由宿主
#: 现造 schema + handler 塞进工具表（见 :func:`build_vision_injection`）。
#:
#: 为什么要单列（2026-12-15）：``resolve_tools`` 对空白名单取「全部已注册
#: 工具」，注入型工具没注册就不在「全部」里——ADR-0134「空白名单 = 能给的
#: 都给」对它们落空。空白名单时把这张表一并放行；黑名单 / FORBIDDEN_TOOLS
#: 仍照常生效。
#:
#: 2026-12-21 起为空：唯一的成员 ``inspect_image`` 已改为全局注册（ADR-0073
#: 二次修订，见 agent_integration 阶段 5）。常量与 resolve_tools 分支保留——
#: 机制本身仍对将来「只给员工、不给普通对话」的工具有效。
INJECTED_TOOLS: frozenset[str] = frozenset()

#: doclens 注入的知识库工具（工具目录分组用；定义见 kb_tools.py / grep_tools.py）
KB_TOOL_NAMES: frozenset[str] = frozenset({"search_kb", "read_document", "file_info", "kb_grep"})

#: 宿主内置工具名（技能正文引用校验用）：只收这些名字，避免把技能里的
#: 普通英文单词（search / read / write）误判为工具引用。
KNOWN_BUILTIN_TOOLS: frozenset[str] = frozenset({
    "read_file", "write_file", "edit_file", "grep", "glob",
    "bash", "powershell", "load_skill", "inspect_image",
    *KB_TOOL_NAMES,
})

#: 产物目录内的临时文件子目录
SCRATCH_SUBDIR = "tmp"

#: 流水线形态的产物根（相对知识库工作目录）：``员工产物/<会话id前6位>/<员工名>/<request_id>/``。
#: 与各员工 ``artifact_root``（``员工产物/<员工>/``）同在 ``员工产物/`` 下；单次派活形态不受影响。
PIPELINE_ARTIFACT_ROOT = "员工产物"

#: 会话目录名取 ULID **后 6 位**（纯随机段）——路径短、字母数字混合、字母开头。
#: **不能取前 6 位**：ULID 前 10 位是毫秒时间戳，取前 6 位等于取时间戳高 30 bit，
#: 同一 4.4 分钟（2^18 ms）内的所有会话**前缀全同**；而流水线会话天然成簇，同一时段开两条必撞。
#: 后 6 位是 80 bit 随机段的低 30 bit：1000 个会话碰撞率约 0.023%，且碰撞只导致产物并列
#: （员工名 / request_id 仍区分），不覆盖。
PIPELINE_SESSION_DIR_LEN = 6

#: 产物目录内的任务原文文件名（目录名是哈希，语义在这份文件里）
TASK_NOTE = "_task.md"

#: 产物目录名的任务哈希长度（sha1 前 N 位十六进制）
HASH_LEN = 6

#: 内置 arXiv MCP 的下载类工具（参数级写入边界）：``output_dir`` 缺省或越界时
#: 强制指向产物目录——MCP 工具在独立子进程写文件，handler 层拦不住，只能管参数。
ARXIV_DOWNLOAD_TOOLS: frozenset[str] = frozenset({
    "mcp__arxiv__download", "mcp__arxiv__download_pdf", "mcp__arxiv__download_many",
})
#: 产物目录下放下载论文的子目录名
ARXIV_PAPERS_SUBDIR = "论文"



_SLUG_MAX = 40

# ---------------------------------------------------------------------------
# 结局与评审结果
# ---------------------------------------------------------------------------

OUTCOME_PASSED = "passed"
OUTCOME_EXHAUSTED = "exhausted"
OUTCOME_REVIEW_FAILED = "review_failed"
OUTCOME_STOPPED = "stopped"
OUTCOME_INTERRUPTED = "interrupted"
OUTCOME_BUDGET = "budget_exhausted"
OUTCOMES = (OUTCOME_PASSED, OUTCOME_EXHAUSTED, OUTCOME_REVIEW_FAILED,
            OUTCOME_STOPPED, OUTCOME_INTERRUPTED, OUTCOME_BUDGET)


@dataclass
class ReviewResult:
    """一次评审的结果。``score=None`` 表示未评审（无产物预检 / 评审失败）。"""

    score: Optional[int]
    passed: bool
    issues: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    summary: str = ""
    checks: list[dict] = field(default_factory=list)
    kind: str = "review"   # review | failed
    error: str = ""
    phase: str = PHASE_REVIEW   # review | pre_review（ADR-0071）
    recovered_by_submission: bool = False  # 调查未交卷，经独立提交回合恢复
    measures: Optional[dict] = None   # 宿主度量（ADR-0072）；None = 本次未度量
    raw_score: Optional[int] = None   # 封顶前的模型原分；None = 未封顶
    unconditional: bool = False       # 免检通过（ADR-0134）：分数未参与达标判定

    def to_payload(self, iteration: int, threshold: int) -> dict:
        return {
            "iteration": iteration,
            "kind": self.kind,
            "phase": self.phase,
            "score": self.score,
            "threshold": threshold,
            "passed": self.passed,
            "issues": list(self.issues),
            "suggestions": list(self.suggestions),
            "summary": self.summary,
            "checks": list(self.checks),
            "error": self.error,
            "recovered_by_submission": self.recovered_by_submission,
            "measures": self.measures,
            "raw_score": self.raw_score,
            "unconditional": self.unconditional,
        }


class DispatchError(Exception):
    def __init__(self, msg: str, code: str = "DISPATCH_ERROR", status: int = 400):
        super().__init__(msg)
        self.code, self.status = code, status


# ---------------------------------------------------------------------------
# 派活留档（实验数据）
# ---------------------------------------------------------------------------

#: 派活结束时落盘的结构化记录文件名（写进产物目录）。
ASSIGNMENT_RECORD_FILENAME = "assignment_record.json"


def _turn_record(kind: str, index: int, emitter, tokens: int, *,
                 error: str = "", extra: Optional[dict] = None) -> dict:
    """单回合留档：标量指标 + 工具调用计数（不存原始调用与输出，体积可控）。"""
    calls = getattr(emitter, "tool_calls", None) or []
    by_name: dict[str, int] = {}
    for c in calls:
        if isinstance(c, dict) and c.get("name"):
            by_name[str(c["name"])] = by_name.get(str(c["name"]), 0) + 1
    return {
        "index": index,
        "kind": kind,
        "tokens": int(tokens),
        "tool_calls": len(calls),
        "tool_calls_by_name": by_name,
        "error": str(error or "")[:500],
        **(extra or {}),
    }


def write_assignment_record(artifact_dir: Path, *, session_id: str, employee: dict,
                            task: str, work_mode: str, outcome: str, score: Optional[int],
                            iterations: int, tokens_spent: int, token_budget: int,
                            threshold: int, max_iterations: int, turn_log: list[dict],
                            requirements: Optional[list[dict]] = None,
                            declared: Optional[list[str]] = None,
                            error: str = "") -> Optional[Path]:
    """派活结束落盘结构化记录（实验数据源）。

    失败不抛——留档是观测手段，不能影响派活结局。
    """
    try:
        record = {
            "schema": 1,
            "session_id": session_id,
            "employee_id": employee.get("id"),
            "employee_name": employee.get("name"),
            "work_mode": work_mode,
            "task": task,
            "outcome": outcome,
            "score": score,
            "threshold": threshold,
            "iterations": iterations,
            "max_iterations": max_iterations,
            "tokens_spent": tokens_spent,
            "token_budget": token_budget,
            "declared": list(declared or []),
            "requirements": list(requirements or []),
            "turns": turn_log,
            "error": str(error or "")[:1000],
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        path = Path(artifact_dir) / ASSIGNMENT_RECORD_FILENAME
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return path
    except Exception as e:  # noqa: BLE001
        logger.warning("[%s] 派活留档失败: %s", session_id, e)
        return None


def _aggregate_turn_log(turn_log: list[dict]) -> dict:
    """回合日志 → 汇总指标（供留档与论文统计）。"""
    reviews = [t for t in turn_log if t.get("kind") in ("review", "pre_review")]
    return {
        "n_turns": len(turn_log),
        "n_work_turns": sum(1 for t in turn_log if t.get("kind") == "work"),
        "n_review_turns": len(reviews),
        "n_capped": sum(1 for t in reviews if t.get("capped")),
        "n_recovered_by_submission": sum(1 for t in reviews if t.get("recovered_by_submission")),
        "n_review_failed": sum(1 for t in reviews if t.get("result_kind") == "failed"),
        "n_unmet_rounds": sum(1 for t in reviews if t.get("unmet")),
        "scores": [t.get("score") for t in reviews if t.get("score") is not None],
        "raw_scores": [t.get("raw_score") for t in reviews if t.get("raw_score") is not None],
    }


# ---------------------------------------------------------------------------
# 纯函数层：授权与提示词
# ---------------------------------------------------------------------------


def resolve_tools(all_tools: list[dict], allow: list[str], deny: list[str]) -> list[str]:
    """有效工具名 = (白名单 or 全部) − 黑名单 − 禁用工具（黑名单优先）。

    白名单里的名字即使不在 ``all_tools``（= ``runtime.tools``）也保留：
    有些工具**不在全局注册**、只在员工派活时注入（:data:`INJECTED_TOOLS`，
    2026-12-21 起为空）。若按 ``all_tools`` 过滤，白名单写了也拿不到。

    白名单为空（= 全部授权，ADR-0063 / ADR-0134）时，:data:`INJECTED_TOOLS`
    一并放行——「能给的都给」必须覆盖注入型工具，否则它们对通用型员工
    永远不可见（见常量注释）。
    """
    names = [t.get("name") for t in all_tools if t.get("name")]
    allow_set = set(allow)
    base = [n for n in names if n in allow_set] if allow else list(names)
    if allow:
        # 注入型工具：白名单显式要、但全局未注册的名字
        base = base + [n for n in allow if n not in set(base) and n not in set(names)]
    else:
        # 空白名单 = 全部授权：注入型工具也在「全部」之内
        base = base + [n for n in INJECTED_TOOLS if n not in set(base)]
    deny_set = set(deny)
    return [n for n in base if n not in deny_set and n not in FORBIDDEN_TOOLS]


def is_writing_tool(name: str) -> bool:
    """有写入能力：文件写工具、shell、以及全部 MCP 工具（无法判定，保守计）。"""
    return name in SHELL_TOOLS or name in {"write_file", "edit_file"} or name.startswith("mcp__")


def slugify(text: str, max_len: int = _SLUG_MAX) -> str:
    """任务文本 → 目录安全 slug（保留 CJK；去路径非法字符；空则 fallback）。

    **产物目录已改用哈希命名**（见 :func:`assignment_dir`），本函数保留给
    需要人读短名的场合（如派活卡标题、日志）。不再用于建目录。
    """
    s = re.sub(r"[\\/:*?\"<>|\r\n\t]+", " ", text).strip()
    s = re.sub(r"\s+", "-", s)
    s = s[:max_len].strip("-_ ")
    return s or "task"


#: 产物目录内 request_id 子目录名的最大长度（防极端 request_id 撑爆路径）
_REQUEST_ID_DIR_MAXLEN = 64


def _request_id_segment(request_id: str) -> Optional[str]:
    """``request_id`` → 目录安全段；空 / 清洗后为空 → None（调用方回落日期哈希）。

    只保留 ``[A-Za-z0-9._-]``，其余替换为 ``-``；首尾的 ``-`` / ``.`` 剥掉（防 ``..`` 与
    隐藏目录）；超过 :data:`_REQUEST_ID_DIR_MAXLEN` 截断。清洗后必须仍非空且不是纯 ``.``。
    """
    rid = (request_id or "").strip()
    if not rid:
        return None
    seg = re.sub(r"[^A-Za-z0-9._-]+", "-", rid)
    seg = seg.strip("-.")[:_REQUEST_ID_DIR_MAXLEN].strip("-.")
    if not seg or seg == "." or seg == "..":
        return None
    return seg


def origin_session_id(origin_scope: str) -> str:
    """``origin_scope="session:<id>"`` → ``<id>``；其他前缀（http / mcp / 空）→ ``""``。"""
    scope = (origin_scope or "").strip()
    if not scope.startswith("session:"):
        return ""
    sid = scope[len("session:"):].strip()
    # 会话 id 是 ULID（[0-9A-Z]），防御性清洗：目录名不能含路径分隔符或 ..
    if not sid or not re.fullmatch(r"[0-9A-Za-z_-]+", sid):
        return ""
    return sid


def assignment_dir(workdir: Path, artifact_root: str, task: str,
                   now: Optional[datetime] = None, *,
                   employee_name: str = "", request_id: str = "",
                   origin_scope: str = "") -> Path:
    """产物目录（绝对路径）。两种形态，按来源分流：

    1. **流水线形态**（``origin_scope`` 是 ``session:<id>``）：
       ``员工产物/<会话id后6位>/<员工名>/<request_id>/``——**一次流水线一个会话目录**，各员工产物
       按员工名并列其下，不管员工的 ``artifact_root`` 配成什么。下游只需「会话目录 + 上游员工名 +
       request_id」就能定位上游，编排者不必在 task 里抄绝对路径；用户打开 ``员工产物/<会话目录>/``
       就能看到一次完整流程的全部产物。``request_id`` 缺失或清洗后为空时回落 ``<日期>-<hash6>``。
       根固定为 ``<workdir>/员工产物``（:data:`PIPELINE_ARTIFACT_ROOT`）——与各员工的 ``artifact_root``
       同一层，但会话目录（ULID **后** 6 位，纯随机段，字母数字混合）与旧形态 ``YYYYMMDD-``（8 位数字开头）
       的目录名形态差异明显，不需要再隔一层。取后 6 位而非前 6 位的原因见 :data:`PIPELINE_SESSION_DIR_LEN`。
    2. **单次派活形态**（无主会话来源——设置页直派 / http / mcp）：
       ``<artifact_root>/<YYYYMMDD>-<hash6>``。2026-12-11 定的形态，保留。
    3. 更旧的 ``<YYYYMMDD>-<中文 slug>`` 目录不受影响（不新建，只兼容读取）。

    员工名段只做目录安全清洗（非 ``[A-Za-z0-9_.-]`` 的字符替换为 ``-``），不是归一化——两个清洗后同名的员工
    会共用目录段，但 ``request_id`` 子目录仍区分；碰撞时追加 ``-2`` / ``-3``。

    写入边界不变：员工仍只能写自己的 ``artifact_dir``（宿主按它 bind），会话目录下其他员工的
    子目录对它可读不可写。
    """
    now = now or datetime.now()
    sid = origin_session_id(origin_scope)
    if sid:
        name_seg = re.sub(r"[^\w.-]+", "-", employee_name or "").strip("-.")[:_REQUEST_ID_DIR_MAXLEN].strip("-.")
        if not name_seg or name_seg in (".", ".."):
            name_seg = "employee"
        leaf = _request_id_segment(request_id) or f"{now.strftime('%Y%m%d')}-{_task_hash(task)}"
        base = workdir / PIPELINE_ARTIFACT_ROOT / sid[-PIPELINE_SESSION_DIR_LEN:] / name_seg / leaf
    else:
        root = Path(artifact_root)
        root = root if root.is_absolute() else workdir / root
        base = root / f"{now.strftime('%Y%m%d')}-{_task_hash(task)}"
    candidate, n = base, 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{n}")
        n += 1
    return candidate


def _task_hash(task: str) -> str:
    """任务文本 sha1 前 :data:`HASH_LEN` 位（纯 ``[0-9a-f]``，定长）。"""
    return hashlib.sha1((task or "").encode("utf-8")).hexdigest()[:HASH_LEN]


def task_note_path(artifact_dir: Path) -> Path:
    """产物目录内的任务原文文件路径（``_task.md``）。"""
    return artifact_dir / TASK_NOTE


def write_task_note(artifact_dir: Path, *, task: str, employee: dict,
                    request_id: str, origin_scope: str,
                    now: Optional[datetime] = None) -> None:
    """把任务原文写进产物目录（``_task.md``）。

    目录名是哈希，语义在这里：任务全文、员工、派活键、来源会话、开始时间。
    失败不抛——写不进去不影响派活本身（正文与留档里都有任务）。
    """
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    body = (
        f"# 派活任务原文\n\n"
        f"- 员工：{employee.get('name', '')}（{employee.get('id', '')}）\n"
        f"- request_id：{request_id}\n"
        f"- 来源会话：{origin_scope}\n"
        f"- 开始时间：{stamp}\n"
        f"- 产物目录：{artifact_dir.name}\n\n"
        f"## 任务\n\n{(task or '').strip()}\n"
    )
    try:
        task_note_path(artifact_dir).write_text(body, encoding="utf-8")
    except OSError as e:  # noqa: BLE001
        logger.warning("写任务原文失败 %s: %s", artifact_dir, e)


def build_system_extra(prompt: str, workdir: Path, artifact_dir: Path,
                       work_skills: list[str], mode: str = MODE_WORK_FIRST,
                       review_scope: str = "",
                       requirements: Optional[list[reqs.Requirement]] = None,
                       skill_tools_available: list[str] | None = None,
                      workdir_write: bool = False) -> str:
    """专属提示词 + 员工工作规则（追加在精简基础提示词之后；技能按需加载不预载）。

    ``requirements``（ADR-0072 / ADR-0133）：编排者提取并经用户确认的可数要求。其中有
    图表要求时追加出图规则——出图能力由要求驱动，不进员工配置；**与度量同源**（同一份
    列表），不会再出现「提示词要求画图、度量却不查图」的口径不一致。

    ``skill_tools_available``：技能正文点名、且运行时确实注册了的工具。显式
    告知员工可避免它误判「这些工具不存在」而改用 ``bash`` 自建通道——那会绕过
    宿主的工具调用计数，使检索量等度量系统性失效（2026-12-08 真机教训）。

    ``workdir_write``（ADR-0134）：全库可写。工作规则改述为「可写整个知识库」，
    产物目录降级为临时文件与留档的落点；并要求申报交付物路径——全库可写下
    评审不再能靠产物目录定位交付物，申报是唯一可靠线索（见「交付物线索」）。
    """
    parts: list[str] = ["# Your role\n\n" + prompt.strip()]
    if mode == MODE_REVIEW_FIRST:
        rules = [
            "# 数字员工工作规则（先评后做）\n\n",
            f"- 工作目录：`{workdir.as_posix()}`；审查范围（既有对象所在）：`{review_scope}`；"
            f"本次派活工作台：`{artifact_dir.as_posix()}`。",
            "- 你的交付物 = **对既有对象的修改**，不是工作台里的新文件。",
            "- 你可以修改审查范围内及预检问题所涉及的文件（含审查范围外的关联文件）；"
            "**不要修改与问题无关的文件**，复审会用 diff 核实改动面。",
            f"- 临时脚本、预检报告、评审笔记放工作台下的 `{SCRATCH_SUBDIR}/` 或工作台根。",
            "- 完成后用一两句话说明改了哪些既有文件（路径）。",
        ]
    elif workdir_write:
        rules = [
            "# 数字员工工作规则（可写整个知识库）\n\n",
            f"- 工作目录：`{workdir.as_posix()}`；本次任务的产物目录：`{artifact_dir.as_posix()}`。",
            "- 你**可以修改知识库工作目录内的任何文件**，也可以在任务指定的位置新建文件。",
            "- 产物目录只放临时文件与留档，**不是交付物必须所在的位置**；交付物放任务要求的地方。",
            f"- 临时脚本与中间文件放产物目录下的 `{SCRATCH_SUBDIR}/`。",
            "- 只做任务要求的事，**不要顺手改动与任务无关的文件**。",
            "- 完成后调用 `submit_deliverables` **申报每一份交付物的路径**——评审与编排者靠它找到"
            "你做了什么；全库可写下不申报，评审只能在整个知识库里猜哪些是这次的改动。",
            "- 完成后用一两句话说明产出了哪些文件（路径）。",
        ]
    else:
        rules = [
            "# 数字员工工作规则\n\n",
            f"- 工作目录：`{workdir.as_posix()}`；本次任务的产物目录：`{artifact_dir.as_posix()}`。",
            "- 你的全部工作成果**必须落盘到产物目录**（或任务指定的位置）。只写在对话里的内容不算交付。",
            "- 你**只能写入产物目录**（含其子目录）；写别处会被工具拒绝。",
            f"- 临时脚本与中间文件放产物目录下的 `{SCRATCH_SUBDIR}/`。",
            "- 完成后用一两句话说明产出了哪些文件（路径）。",
        ]
    rules.append(
        "- 每个工作/修复回合完成交付时调用 `submit_deliverables`，申报交付物的相对路径与用途；"
        "先评后做还须填写 `modified_files`。申报只用于交接，后续仍会评审。"
    )
    if mode != MODE_REVIEW_FIRST:
        rules.append(
            "- 任务里写明的字数、章节数等可数要求，宿主会确定性度量并交给评审；"
            "**首轮就按要求数量写够**——返工扩写远比一次写足昂贵（真机实测：分三轮凑字数烧了 7 倍预算）。"
        )
        fig_reqs = [r for r in (requirements or []) if r.kind == "figures"]
        if fig_reqs:
            want = "、".join(r.label for r in fig_reqs)
            rules.append(build_figure_rules(want))
    if work_skills:
        rules.append(
            "- 工作技能（任务开始前先 load_skill 加载）：" + ", ".join(f"`{s}`" for s in work_skills)
            + "。白名单外的技能不可用。"
        )
    if skill_tools_available:
        rules.append(
            "- 技能提到的这些工具**已授权且在本运行时确实可用**："
            + ", ".join(f"`{t}`" for t in skill_tools_available)
            + "。**优先直接调用它们**，不要因为「不确定是否可用」而改用 `bash` 写脚本"
            "自建通道——宿主按工具调用统计检索量等度量，走 bash 会让这些工作不被计入。"
        )
    parts.append("\n".join(rules))
    return "\n\n".join(parts)


def build_figure_rules(want: str) -> str:
    """出图规则（任务里有图表要求时注入）：matplotlib 路线，不用生图模型、不用 Mermaid。

    不依赖 bash——员工可能只有 write_file；脚本写进产物目录 ``tmp/`` 后，需要
    shell 才能运行。没有 shell 时明确告知替代路径（宿主代跑），避免员工用
    生图工具或 ASCII 图蒙混。
    """
    return (
        "# 出图规则\n\n"
        f"任务要求：{want}。图表用 **matplotlib** 画，**不要用文生图工具、不要用 Mermaid / ASCII 图**。\n"
        f"- 绘图脚本写到产物目录的 `{SCRATCH_SUBDIR}/`（如 `{SCRATCH_SUBDIR}/fig1.py`），"
        "用 `python` 运行；图片保存为 PNG 到产物目录（如 `figures/fig1-市场规模.png`）。\n"
        "- 脚本里固定写 `import matplotlib; matplotlib.use('Agg')`（无显示环境）；"
        "中文标题 / 轴标签前设置字体：`plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei'];"
        " plt.rcParams['axes.unicode_minus'] = False`。\n"
        "- 每张图必须承载正文里的真实数据（同一组数字），配图注（图 N：…）与数据来源 [n]；"
        "**不要为了凑数重复画同一组数据**，不要画装饰图。\n"
        "- 图画好后，在报告正文相应位置用 `![图 N：说明](figures/xxx.png)` 引用——"
        "宿主按「产物目录里的图片文件 + 正文引用」统计图数，两者都有才算一张完整的图。\n"
        "- matplotlib 未安装时（`ModuleNotFoundError`）：先试 `pip install matplotlib`；"
        "装不上就如实写进产物的「局限与待补充」，不要换别的绘图方式。"
    )


def build_brief(task: str, artifact_dir: Path, has_template: bool, threshold: int,
                criteria: str, max_iterations: int,
                mode: str = MODE_WORK_FIRST, review_scope: str = "",
                is_git_repo: bool = False, workdir_write: bool = False,
                unconditional_pass: bool = False,
                acceptance_criteria: str = "") -> str:
    """首条用户消息：派活说明（系统段）+ 用户原话。

    review_first（ADR-0071）：说明里写「先预检 → 按问题修复 → 复审」流程与
    **问题导向写入授权**（权限不告知员工不敢改、范围不约束员工顺手改）；
    本消息后紧跟预检指令连续落库、中间不跑模型，故此处不写「等待预检」。

    ``workdir_write`` / ``unconditional_pass`` / ``acceptance_criteria``（ADR-0134）：
    全库可写的写入授权告知、免检通过的评审说明、本次派活的验收标准。
    """
    if mode == MODE_REVIEW_FIRST:
        return (
            "<assignment>\n"
            f"工作模式：先评后做——先对既有对象做一次预检，预检提出的问题即你的工作清单；"
            f"修复后由评审复审，达到 {threshold} 分才算完成；最多 {max_iterations} 次修复，"
            f"未达标会收到返工意见。若预检未发现问题且达到分数要求，任务直接完成。\n"
            f"审查范围（既有对象所在目录）：{review_scope}\n"
            f"工作台（临时文件、预检报告、评审笔记放这里）：{artifact_dir.as_posix()}\n"
            f"临时文件：工作台下的 {SCRATCH_SUBDIR}/\n"
            f"知识库{'是' if is_git_repo else '不是'} git 仓库。\n"
            "写入权限：你可以修改审查范围内及预检问题所涉及的文件（包括审查范围外的关联文件）；"
            "不要修改与问题无关的文件，复审会核实改动面。\n"
            f"<criteria>\n{criteria.strip()}\n</criteria>\n"
            "</assignment>\n\n"
            f"{task.strip()}"
        )
    tpl = (
        "产物目录内已放置模板拷贝，请在其基础上填写/改写，不要另起文件名。"
        if has_template else "本次无模板。"
    )
    write_note = (
        "写入权限：你可以修改知识库工作目录内的任何文件、在任务指定的位置新建文件；"
        "产物目录只放临时文件与留档。只做任务要求的事，不要顺手改动与任务无关的文件。"
        if workdir_write else
        f"写入权限：只能写入产物目录（含其子目录）；工作成果必须落盘到产物目录。"
    )
    if unconditional_pass:
        review_note = (
            "评审：你的产物会由评审打分并列出问题，但**分数不决定任务是否完成**——"
            "评审提交即结束，不会返工。分数与问题会原样给用户看。"
        )
    else:
        review_note = (
            f"评审：你的产物将由评审按以下标准打分，达到 {threshold} 分才算完成；"
            f"最多 {max_iterations} 轮，未达标会收到返工意见。"
        )
    extra_criteria = (
        f"\n本次验收标准（编排者提、用户已确认；与上述评审标准一并适用）:\n{acceptance_criteria.strip()}\n"
        if acceptance_criteria.strip() else ""
    )
    return (
        "<assignment>\n"
        f"产物目录：{artifact_dir.as_posix()}\n"
        f"模板：{tpl}\n"
        f"临时文件：产物目录下的 {SCRATCH_SUBDIR}/（不参与评审）\n"
        f"知识库{'是' if is_git_repo else '不是'} git 仓库。\n"
        f"{write_note}\n"
        f"{review_note}\n"
        f"<criteria>\n{criteria.strip()}\n</criteria>\n"
        f"{extra_criteria}"
        "</assignment>\n\n"
        f"{task.strip()}"
    )


def build_fix_order(review: ReviewResult, artifact_dir: Path) -> str:
    """修复指令（ADR-0071）：预检 issues 驱动的工作回合消息——不是返工（无未达标语义）。"""
    lines = [f'<{FIX_TAG}>']
    lines.append("预检发现以下问题，即你的工作清单：")
    for i, issue in enumerate(review.issues, 1):
        lines.append(f"{i}. {issue}")
    if review.suggestions:
        lines.append("修改建议：")
        for s in review.suggestions:
            lines.append(f"- {s}")
    if review.summary:
        lines.append(f"预检总评：{review.summary}")
    if not review.issues and not review.suggestions and not review.summary:
        lines.append("预检未给出具体意见。请按任务要求自查既有对象后完善。")
    lines.append("请根据以上问题修改既有对象。临时文件与笔记放工作台 "
                 f"`{artifact_dir.as_posix()}`，不要把它当交付物。")
    lines.append(f"</{FIX_TAG}>")
    return "\n".join(lines)


def build_rework_order(review: ReviewResult, threshold: int, artifact_dir: Path) -> str:
    """返工指令：以用户消息形态落库（带标签），包裹评审意见。

    宿主度量的未达标明确要求（ADR-0072）排在模型意见**之前**——它们是
    确定性的、员工必须先补齐的；并带实测值，员工知道差多少。
    """
    score_attr = "" if review.score is None else str(review.score)
    lines = [f'<{REWORK_TAG} score="{score_attr}" threshold="{threshold}">']
    host_lines = rework_lines_from_measures(review.measures)
    if review.kind == "no_artifact":
        lines.append("评审未执行：产物目录为空（模板拷贝与 tmp/ 不计）。")
        lines.append(f"你的工作成果必须写入产物目录 `{artifact_dir.as_posix()}`，请把成果落盘。")
    else:
        if review.raw_score is not None and review.score is not None and review.raw_score != review.score:
            lines.append(f"评审意见（评审员给出 {review.raw_score} 分，但任务明示要求未达标，按 {review.score} 分计；需 {threshold} 分）：")
        else:
            lines.append(f"评审意见（本次 {review.score} 分，需 {threshold} 分）：")
        lines.extend(host_lines)
        for i, issue in enumerate(review.issues, 1):
            lines.append(f"{i}. {issue}")
        if review.suggestions:
            lines.append("修改建议：")
            for s in review.suggestions:
                lines.append(f"- {s}")
        if review.summary:
            lines.append(f"评审总结：{review.summary}")
        if not review.issues and not review.suggestions and not review.summary:
            lines.append("评审未给出具体意见。请自查产物是否满足评审标准后完善。")
        lines.append("请根据以上意见修改产物目录中的文件。")
    lines.append(f"</{REWORK_TAG}>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 纯函数层：评审回合（ADR-0065）
# ---------------------------------------------------------------------------

REVIEW_ORDER_TAG = "review-order"

#: 评审回合的结束契约：模型调用它提交结果；未调用即评审失败
REVIEW_TOOL_SCHEMA = {
    "name": "submit_review",
    "description": (
        "提交评审结果并结束评审。这是评审回合唯一被接受的结束方式：分析完成后必须调用它，"
        "不要以文字总结结束。score 为 0-100 整数；issues 是员工返工的依据，每条要指向具体位置并说明期望。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "score": {"type": "integer", "minimum": 0, "maximum": 100,
                      "description": "0-100 的单个总分"},
            "passed": {"type": "boolean", "description": "是否达到通过阈值（仅作参考，达标判定以分数为准）"},
            "issues": {"type": "array", "items": {"type": "string"},
                       "description": "必须修正的问题（给返工用，具体可执行）"},
            "suggestions": {"type": "array", "items": {"type": "string"},
                            "description": "可选的改进建议"},
            "summary": {"type": "string", "description": "一两句话的总体评价"},
            "checks": {"type": "array",
                       "description": "逐项检查明细（可选）：评审技能跑脚本/核对得到的逐项结果",
                       "items": {"type": "object",
                                 "properties": {"name": {"type": "string"},
                                                "value": {"type": "string"},
                                                "pass": {"type": "boolean"}}}},
        },
        "required": ["score", "issues"],
    },
}


def build_review_order(skill: str, artifact_dir: Path, task: str, criteria: str,
                       threshold: int, tool_rounds: int = 0,
                       phase: str = PHASE_REVIEW, review_scope: str = "",
                       work_mode: str = MODE_WORK_FIRST,
                       measures: Optional[dict] = None,
                       acceptance_criteria: str = "", unconditional_pass: bool = False,
                       workdir_write: bool = False, declared: Optional[list[str]] = None,
                       is_git_repo: bool = False) -> str:
    """评审/预检指令（ADR-0065/0066）：以用户消息形态落库（带标签），驱动评审回合。

    ``tool_rounds`` > 0 时在指令里明示本回合的工具调用上限——让模型据此规划
    （把调用留给核实、尽早提交），并在评审 agent 上以 force_answer_rounds 强制执行。
    真机教训（2026-11-26）：评审模型把「抽查」做成「审计」，29 次 bash 仍未提交，
    上限不明示时模型不会自己收敛。

    ``phase=pre_review``（先评后做的预检）：标签换为 pre-review-order，**不带阈值判定语**
    （分数仅供参考），且给**审查范围 + 工作台双路径**；复审同形但带阈值与达标判定。
    复审文案只由员工配置的 ``work_mode`` 决定；``review_scope`` 是所有员工都有的
    审查范围，不能用来推断工作模式。

    ``measures``（ADR-0072）：宿主对任务明示要求的度量结果，渲染成
    ``<host-measures>`` 段附在指令末尾；空 / None 则不附（机制静默）。

    ``acceptance_criteria`` / ``unconditional_pass`` / ``workdir_write`` / ``declared``
    （ADR-0134）：本次派活的验收标准、免检通过、全库可写与员工已申报的交付物。
    全库可写时**产物目录不再是交付物线索**——线索改为申报路径，未申报则范围是
    整个知识库；三种情形都告知是否 Git 仓库，评审可用 ``git status`` 缩小查找范围。
    """
    cap = (
        f"工具调用上限：本评审回合最多 {tool_rounds} 次工具调用（达到即强制结束，"
        "届时未调用 submit_review 视为评审失败）——请把调用留给核实，**尽早调用 submit_review 提交结果**。\n"
        if tool_rounds else ""
    )
    hm = format_measures(measures) if measures else ""
    hm_block = (f"\n{hm}\n" if hm else "")
    ac = (acceptance_criteria or "").strip()
    ac_line = f"- 本次验收标准（编排者提、用户已确认；与评审标准一并适用）：{ac}\n" if ac else ""
    git_line = f"- 知识库{'是' if is_git_repo else '不是'} git 仓库" + (
        "（可用 `git status` / `git diff` 查看本次改动了哪些文件）。\n" if is_git_repo else "。\n")
    pass_line = (
        "- 达标判定：**本次不做门槛判定**——分数只作参考，照实给分并列出问题；"
        "评审提交即结束，不会返工。\n"
        if unconditional_pass else f"- 通过阈值：{threshold} 分\n"
    )
    if phase == PHASE_PRE_REVIEW:
        return (
            f"<{PRE_REVIEW_TAG} skill=\"{skill}\">\n"
            "请使用评审技能对既有对象做预检：\n"
            f"- 评审技能：`{skill}`（先 load_skill 加载，按其方法评审）\n"
            f"- 审查范围（评审对象所在目录）：{review_scope}\n"
            f"- 工作台（预检报告与笔记放这里）：{artifact_dir.as_posix()}\n"
            f"- 原始任务：{task.strip()}\n"
            f"- 评审标准：{criteria.strip()}\n"
            "- 本阶段分数仅供参考、不作达标判定；**issues 就是接下来的修复清单**，每条要指向具体位置。\n"
            "要求：用工具核实，不凭印象。不要修改被评审的对象。"
            "**这是抽查不是审计**：核实 2–4 处即可，不要逐条核对每个数字。\n"
            "分析完成后**调用 submit_review 提交结果**——这是预检回合唯一被接受的结束方式。\n"
            f"{cap}"
            f"</{PRE_REVIEW_TAG}>"
        )
    if work_mode == MODE_REVIEW_FIRST:
        # 先评后做的复审：双路径，核实修复 + 改动面。不能改成 if review_scope：
        # work_first 也有固定 review_scope，误用会把普通产物评审写成既有对象复审。
        return (
            f"<{REVIEW_ORDER_TAG} skill=\"{skill}\" threshold=\"{threshold}\">\n"
            "请使用评审技能复审修复后的既有对象：\n"
            f"- 评审技能：`{skill}`（先 load_skill 加载，按其方法评审）\n"
            f"- 审查范围（评审对象所在目录）：{review_scope}\n"
            f"- 工作台（预检报告与笔记在此）：{artifact_dir.as_posix()}\n"
            f"- 原始任务：{task.strip()}\n"
            f"- 评审标准：{criteria.strip()}\n"
            f"{ac_line}"
            f"{pass_line}"
            f"{git_line}"
            "要求：用工具核实，不凭印象；每条意见指向具体位置。不要修改被评审的对象。\n"
            "**核实改动面**：检查本次修复是否只动了预检问题相关的文件"
            "（可用 git diff 或文件对比，非 git 目录用别的方法），把结果写进 checks。\n"
            "**这是抽查不是审计**：核实 2–4 处即可，不要逐条核对每个数字。\n"
            "分析完成后**调用 submit_review 提交结果**——这是评审回合唯一被接受的结束方式。\n"
            f"{cap}"
            f"</{REVIEW_ORDER_TAG}>"
        )
    if workdir_write:
        # 全库可写（ADR-0134）：产物目录不是交付物线索。以申报为准；未申报则评审自寻。
        if declared:
            lead = (
                "- 交付物（员工申报，评审对象）：\n"
                + "".join(f"  - `{p}`\n" for p in declared)
                + "- 产物目录不是交付物所在，不要去那里找。\n"
            )
        else:
            lead = (
                "- 交付物：员工**未申报**。请结合原始任务**在知识库工作目录内**查找本次改动"
                "（下面注明了是否 git 仓库——是的话用 `git status` / `git diff` 最快）。"
                "找不到明确的改动时，如实写进 issues，不要凭空评一个分数。\n"
            )
        return (
            f"<{REVIEW_ORDER_TAG} skill=\"{skill}\" threshold=\"{threshold}\">\n"
            "请使用评审技能评审本次交付物：\n"
            f"- 评审技能：`{skill}`（先 load_skill 加载，按其方法评审）\n"
            f"{lead}"
            f"- 产物目录（仅临时文件与留档）：{artifact_dir.as_posix()}\n"
            f"- 原始任务：{task.strip()}\n"
            f"- 评审标准：{criteria.strip()}\n"
            f"{ac_line}"
            f"{pass_line}"
            f"{git_line}"
            "要求：用工具核实，不凭印象；每条意见指向具体位置。不要修改被评审的交付物。"
            "**这是抽查不是审计**：核实 2–4 处即可，不要逐条核对每个数字。\n"
            "分析完成后**调用 submit_review 提交结果**——这是评审回合唯一被接受的结束方式。\n"
            f"{cap}"
            f"{hm_block}"
            f"</{REVIEW_ORDER_TAG}>"
        )
    return (
        f"<{REVIEW_ORDER_TAG} skill=\"{skill}\" threshold=\"{threshold}\">\n"
        "请使用评审技能评审本次产物：\n"
        f"- 评审技能：`{skill}`（先 load_skill 加载，按其方法评审）\n"
        f"- 产物目录：{artifact_dir.as_posix()}\n"
        f"- 原始任务：{task.strip()}\n"
        f"- 评审标准：{criteria.strip()}\n"
        f"{ac_line}"
        f"{pass_line}"
        f"{git_line}"
        "要求：用工具核实，不凭印象；每条意见指向具体位置。不要修改被评审的交付物。"
        "**这是抽查不是审计**：核实 2–4 处即可，不要逐条核对每个数字。\n"
        "分析完成后**调用 submit_review 提交结果**——这是评审回合唯一被接受的结束方式。\n"
        f"{cap}"
        f"{hm_block}"
        f"</{REVIEW_ORDER_TAG}>"
    )


def format_measures(measures: dict) -> str:
    """宿主度量 → 评审指令里的「宿主度量」段（ADR-0072 §7）。

    明确要求未达标 → 声明「不得判为达标」；弹性 / 泛称只报事实；模糊要求
    原话转述。检索量多一句「你无法也无需核实，不要自己去下载」。
    """
    m = reqs.Measures.from_payload(measures)
    if not m.requirements:
        return ""
    lines: list[str] = ["<host-measures>", "宿主度量（任务明示要求，代码统计，你无需重复核实）："]
    vague: list[str] = []
    for r in m.requirements:
        if r.tier == "vague":
            vague.append(r.quote)
            continue
        if r.kind == "length" and m.length:
            val = m.length["words"] if r.unit == "words" else m.length["cjk"]
            unit = "词" if r.unit == "words" else "字"
            files = "；".join(
                f"{f['path']} {f.get('cjk', 0)}/{f.get('words', 0)}"
                if "skipped" not in f else f"{f['path']}（{f['skipped']}）"
                for f in (m.length.get("files") or [])
            )
            line = f"- 字数：{val:,} {unit}（{files}）。要求：{r.label}。"
        elif r.kind == "sections" and m.sections:
            s = m.sections
            lv = " / ".join(f"{k} {v}" for k, v in (s.get("levels") or {}).items()) or "无标题"
            hs = "；".join(f"{'#' * h[0]} {h[1]}" for h in (s.get("headings") or [])[:40])
            line = (f"- 章节：{lv}。标题清单：{hs}。要求：{r.label}。"
                    "（章节怎么数由你判断：通常指文档标题之下的主要分节，"
                    "来源 / 附录是否计入按任务语义定。）")
        elif r.kind == "sources" and m.sources:
            s = m.sources
            line = (f"- 已下载互联网资料：论文 {s['arxiv']} 篇、网页 {s['web']} 个，合计 {s['total']}。"
                    f"要求：{r.label}。此数由宿主根据工具调用记录统计，"
                    "**你无法也无需核实，不要自己去下载资料**。")
        elif r.kind == "figures" and m.figures:
            s = m.figures
            items = s.get("items") or []
            in_art = s.get("embedded_in_artifact")
            if in_art is None:   # 旧事件兼容：按 items 推
                in_art = sum(1 for x in items if x.get("embedded") and x.get("in_artifact", True))
            outside = s.get("embedded", 0)
            files = "；".join(x["path"].split("/")[-1] for x in items[:12])
            line = (f"- 图表：合计 {s['total']} 张——产物目录内图片文件 {s['files']} 张"
                    f"（其中 {in_art} 张已被正文 `![]()` 引用）"
                    + (f"、正文另引用产物目录外的既有图片 {outside} 张" if outside else "")
                    + f"。清单：{files}{'…' if len(items) > 12 else ''}。"
                    f"要求：{r.label}。数量由宿主统计，**你无需数图**；"
                    "图是否与正文数据对应、是否有图注，请用 read_file 看引用处判断。"
                    "**不要因「引用数」产生疑问而要求返工**——落盘的图与正文引用去重后计入合计。")
            if s.get("error"):
                line += f"（{s['error']}）"
        else:
            continue
        if r.tier == "strict" and r.label in m.unmet:
            line += "**未达标，不得判为达标。**"
        lines.append(line)
    if vague:
        lines.append("任务里另有未量化的要求，请你自行判断：" + "；".join(f"「{v}」" for v in vague) + "。")
    lines.append("</host-measures>")
    return "\n".join(lines)


def rework_lines_from_measures(measures: Optional[dict]) -> list[str]:
    """返工指令里的宿主度量行：只列**未达标的明确要求**，带实测值与差值。"""
    m = reqs.Measures.from_payload(measures)
    if not m or not m.unmet:
        return []
    out: list[str] = []
    for r in m.requirements:
        if r.tier != "strict" or r.label not in m.unmet:
            continue
        if r.kind == "length" and m.length:
            val = m.length["words"] if r.unit == "words" else m.length["cjk"]
            unit = "词" if r.unit == "words" else "字"
            if r.max is not None and val > r.max:
                out.append(f"【任务要求】{r.label}：实测 {val:,} {unit}，超出 {val - r.max:,} {unit}，请删减。")
            elif r.min is not None and val < r.min:
                out.append(f"【任务要求】{r.label}：实测 {val:,} {unit}，还差 {r.min - val:,} {unit}，请补足。")
        elif r.kind == "sections" and m.sections:
            s = m.sections
            lv = " / ".join(f"{k} {v}" for k, v in (s.get("levels") or {}).items()) or "无标题"
            out.append(f"【任务要求】{r.label}：实测主要分节 {s.get('top_content_count', 0)} 个"
                       f"（各层 {lv}），请补足章节。")
        elif r.kind == "sources" and m.sources:
            s = m.sources
            val = s["arxiv"] if r.unit == "arxiv" else s["web"] if r.unit == "web" else s["total"]
            what = "篇论文" if r.unit == "arxiv" else "个网页" if r.unit == "web" else "份互联网资料"
            out.append(f"【任务要求】{r.label}：实测 {val} {what}，还差 {r.min - val} {what}，"
                       f"请用下载 / 抓取工具补足后再申报。")
        elif r.kind == "figures" and m.figures:
            s = m.figures
            unit = "张图" if "图" in r.label else "张"
            if r.min is not None and s["total"] < r.min:
                out.append(f"【任务要求】{r.label}：实测 {s['total']} {unit}，还差 {r.min - s['total']} {unit}。"
                           f"用 matplotlib 再画 {r.min - s['total']} 张，保存到产物目录，"
                           "并在正文相应位置用 `![图注](路径)` 引用；"
                           "图必须承载正文里的真实数据，不要重复已有的图。")
            elif r.max is not None and s["total"] > r.max:
                out.append(f"【任务要求】{r.label}：实测 {s['total']} {unit}，超出 {s['total'] - r.max} {unit}，请删减。")
    return out


def build_budget_warning(used: int, budget: int) -> str:
    """预算预警（作为返工指令前缀）。"""
    pct = int(used * 100 / budget) if budget else 0
    return f"⚠️ 预算已用 {pct}%（{used:,} / {budget:,} token），请尽快收尾。\n"


def build_vision_injection(
    allowed: set[str],
    workdir: Path,
    artifact_dir: Path,
) -> tuple[list[dict], dict[str, Any]]:
    """数字员工的 ``inspect_image`` handler 覆盖（按产物目录解析相对路径）。

    ``inspect_image`` 自 2026-12-21 起**全局注册**（``agent_integration`` 阶段 5，
    ADR-0073 二次修订）：schema 已在 ``runtime.tools`` 里，员工白名单按常规
    路径就能拿到。本函数只覆盖 **handler**——全局 handler 以 workdir 为唯一
    根，员工在产物目录里工作时脚本/技能以产物目录为根描述相对路径，需要
    ``artifact_dir`` 二级回退（与 ``validate_delivery_declaration`` 同口径）。

    是否覆盖由 :func:`resolve_tools` 决定的 ``allowed`` 控制：黑名单可禁。

    Returns:
        ``([], {"inspect_image": handler} | {})``——``allowed`` 不含该工具时返回
        两个空容器。schema 列表恒为空（已在 runtime.tools 里，保留解包形态）。
    """
    if "inspect_image" not in allowed:
        return [], {}
    from doclens.vision_tools import build_vision_tools

    _, handlers = build_vision_tools(workdir, artifact_dir=artifact_dir)
    return [], handlers


def sum_usage(usages: list[dict]) -> int:
    """一次回合的 token 消耗：**只算新消耗的 input + output**。

    缓存字段（``cache_read_input_tokens`` / ``cache_creation_input_tokens``）
    **不计入**——它们是同一段上下文被反复读取，不代表「在做新的贵的事」。
    旧口径四字段全算会把缓存读取全额计入，虚假撑爆预算与结局卡数字
    （2026-12-07 真机：实际新消耗 100 万，四字段口径报 1620 万）。

    预算的目的是防失控，而失控的信号是新消耗的 token；cache_read 量再大
    也不代表在做新的贵的事，用它当基准会误拦正常任务。``context_window``
    占用仍按四字段（那是上下文长度语义，与消耗不同）。
    """
    total = 0
    for u in usages or []:
        if not isinstance(u, dict):
            continue
        for k in ("input_tokens", "output_tokens"):
            v = u.get(k)
            if isinstance(v, (int, float)):
                total += int(v)
    return total


def build_skill_allowlist_handler(original_handler, allow: set[str]):
    """包装 load_skill：只允许白名单内的技能名，其余明确拒绝。"""

    def _h(name: str = "", **kw):
        n = (name or kw.get("name") or "").strip()
        if n not in allow:
            return (
                f"Error: 技能 `{n}` 不在你的白名单内，无法加载。"
                f"可用技能：{', '.join(sorted(allow)) or '（无）'}。请如实说明并停止，不要绕过。"
            )
        return original_handler(name=n, **kw) if original_handler else f"Error: 技能 `{n}` 不存在"

    return _h


# ---------------------------------------------------------------------------
# 纯函数层：写入边界与工具目录
# ---------------------------------------------------------------------------


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _extract_paths(arg: Any) -> list[Path]:
    """从工具入参里取路径（file tools：path/file_path；递归 dict/list）。"""
    out: list[Path] = []
    if isinstance(arg, dict):
        for k, v in arg.items():
            if k in ("path", "file_path", "target", "dest", "destination", "to") and isinstance(v, str):
                out.append(Path(v))
            else:
                out.extend(_extract_paths(v))
    elif isinstance(arg, list):
        for v in arg:
            out.extend(_extract_paths(v))
    return out


_PATH_IN_CMD = re.compile(
    r"""(?x)
    (?P<abs>[A-Za-z]:[\\/][^\s"'`|;&]+ | /(?!\S*/dev/)[^\s"'`|;&]+)   # 绝对路径
  | (?P<rel>(?<![\w\-./\\])[^\s"'`|;&()\[\]{}<>$*?=]+(?:[\\/][^\s"'`|;&()\[\]{}<>$*?=]+)*)  # 裸相对路径（可含子目录）
    """
)
_WRITE_SIGNAL = re.compile(
    r"""(?x)(>>|(?<![>&<])>(?![&<])|\btee\b|\bmv\b|\bcp\b|\brm\b|\bdel\b|\bmove\b|\bcopy\b|
        \bremove-item\b|\bset-content\b|\badd-content\b|\bmkdir\b|\bmd\b|\btouch\b|\bri\b|
        \bwrite\b|\bsave\b|\bexport\b|\bconvertto\b|\bout-file\b|\bnew-item\b)"""
)


def shell_write_targets(cmd: str) -> list[str]:
    """从 shell 命令里粗提取「写信号之后」的路径 token（纵深防御，非沙箱）。

    只看重定向 ``>``/``>>`` 紧随的那个 token，以及写命令词（mv/cp/tee/mkdir…）
    后面的参数；不解析 shell 语法（管道/变量/子 shell 均不覆盖）。
    """
    targets: list[str] = []
    # 重定向目标
    for m in re.finditer(r">>?\s*([^\s|;&\"'`]+)", cmd):
        targets.append(m.group(1))
    # 写命令词后的参数（跳过选项）
    for m in re.finditer(r"\b(mv|cp|copy|move|tee|mkdir|md|touch|rm|del|ri|remove-item|"
                         r"set-content|add-content|out-file|new-item|save|export|write)\b\s+(.*)", cmd, re.I):
        for tok in m.group(2).split():
            if tok.startswith("-") or tok in ("=",):
                continue
            targets.append(tok)
            break
    return [t for t in targets if t]


def bind_write_boundary(tool_handlers: dict[str, Any], root: Path, workdir: Path) -> dict[str, Any]:
    """返回浅拷贝的 handlers：写类工具与 shell 写入产物目录外一律拒绝。

    结构化工具（write_file / edit_file）：**硬检查**入参路径在 root 内。
    shell（bash / powershell）：**纵深防御**——命令里出现写信号且引用了工作目录内
    的路径而该路径不在 root 内时拒绝；不确定放行（与外部访问门禁同一局限：
    脚本内部拼接的写入会漏检，已在授权界面明示）。
    MCP 工具在独立进程写文件，**不经此处**——但内置 arXiv 下载类工具的落盘位置
    由 ``output_dir`` 参数决定，此处对其做参数级约束（缺省/越界 → 产物目录下 ``论文/``）。
    其余 MCP 写入不受边界约束。
    """
    root_abs = root.resolve()
    wd_abs = workdir.resolve()

    def _outside(path_str: str) -> bool:
        p = Path(path_str)
        abs_p = p if p.is_absolute() else (wd_abs / p)
        return not _inside(abs_p, root_abs)

    def _reject(path_str: str) -> str:
        return (
            f"Error: 写入被拒绝——数字员工只能写入本次产物目录 `{root_abs}`；"
            f"`{path_str}` 在其之外。请把成果写进产物目录。"
        )

    def _wrap_file(fn):
        def _paths(*a, **kw):
            # 关键字入参：按名字挑路径字段；位置入参：只有第一个是路径
            # （write_file/edit_file 的 path 居首），内容/旧新文本不当路径。
            for p in _extract_paths(kw):
                yield str(p)
            if a and isinstance(a[0], (str, Path)):
                yield str(a[0])

        def _h(*a, **kw):
            for ps in _paths(*a, **kw):
                if _outside(ps):
                    return _reject(ps)
            return fn(*a, **kw)
        return _h

    def _wrap_shell(fn):
        def _h(*a, **kw):
            cmd = ""
            if a and isinstance(a[0], str):
                cmd = a[0]
            cmd = cmd or str(kw.get("command") or kw.get("cmd") or "")
            if cmd:
                for raw in shell_write_targets(cmd):
                    p = Path(raw)
                    abs_p = p if p.is_absolute() else (wd_abs / p)
                    # 只拦「工作目录内、产物目录外」的明确路径；家目录/临时目录等不拦
                    if _inside(abs_p, wd_abs) and not _inside(abs_p, root_abs):
                        return (
                            f"Error: 命令被拒绝——它似乎要写入产物目录 `{root_abs}` 之外的位置"
                            f"（{raw}）。数字员工只能写入本次产物目录。"
                        )
            return fn(*a, **kw)
        return _h

    def _wrap_arxiv(fn):
        def _h(*a, **kw):
            od = kw.get("output_dir")
            if od:
                p = Path(od)
                abs_p = p if p.is_absolute() else (wd_abs / p)
                if _inside(abs_p, root_abs):
                    return fn(*a, **kw)
            # 缺省（落知识库 论文/arXiv/）或越界：强制指向产物目录下的 论文/
            kw = {**kw, "output_dir": str(root_abs / ARXIV_PAPERS_SUBDIR)}
            return fn(*a, **kw)
        return _h

    out = dict(tool_handlers)
    for name in ("write_file", "edit_file"):
        if name in out:
            out[name] = _wrap_file(out[name])
    for name in SHELL_TOOLS:
        if name in out:
            out[name] = _wrap_shell(out[name])
    for name in ARXIV_DOWNLOAD_TOOLS:
        if name in out:
            out[name] = _wrap_arxiv(out[name])
    return out


def tool_catalog(all_tools: list[dict]) -> list[dict]:
    """设置页表单的工具目录：分组、是否可写、是否禁用。"""
    out = []
    for t in all_tools:
        name = t.get("name") or ""
        if not name:
            continue
        if name.startswith("mcp__"):
            rest = name[5:]
            group, server = "mcp", (rest.split("__", 1)[0] if "__" in rest else "")
        elif name in KB_TOOL_NAMES:
            group, server = "kb", None
        else:
            group, server = "builtin", None
        out.append({
            "name": name,
            "group": group,
            "server": server,
            "writable": is_writing_tool(name),
            "forbidden": name in FORBIDDEN_TOOLS,
        })
    return out


# ---------------------------------------------------------------------------
# 运行时层
# ---------------------------------------------------------------------------


@dataclass
class AssignmentState:
    """进程内进行中的派活（注册表条目）。"""

    session_id: str
    employee_id: str
    employee_name: str
    artifact_dir: Path
    started_at: str
    iteration: int = 0
    interrupt: threading.Event = field(default_factory=threading.Event)
    stop_requested: bool = False
    origin_scope: str = ""
    request_id: str = ""
    #: 最后一次评审结果（循环函数回填，供 _loop 的结束条目留档免检标记与评审要点）
    last_review: Optional["ReviewResult"] = None


_active: dict[str, AssignmentState] = {}       # session_id -> state
_lock = threading.Lock()


def running_for(employee_id: str) -> Optional[AssignmentState]:
    with _lock:
        for st in _active.values():
            if st.employee_id == employee_id:
                return st
    return None


def active_count() -> int:
    """当前进行中的派活总数（ADR-0139 自更新 prepare 自报 busy 用；与 chat_runner.active_count 对称）。"""
    with _lock:
        return len(_active)


def get_active(session_id: str) -> Optional[AssignmentState]:
    with _lock:
        return _active.get(session_id)


def is_assignment(session_id: str) -> bool:
    with _lock:
        return session_id in _active


def stop(session_id: str) -> bool:
    """停止派活：复用 /chat/stop 的三层语义（信号 + 杀 shell + cancel）。"""
    with _lock:
        st = _active.get(session_id)
        if st is not None:
            st.stop_requested = True
    hit = st is not None
    request_stop(session_id)
    task = get_task(session_id)
    if task is not None and not task.done():
        task.cancel()
    return hit


def _kill_shells_hook(session_id: str):
    def _hook():
        try:
            from planify.tools.basic import kill_session_shell_procs

            kill_session_shell_procs(session_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("kill session shell procs failed for %s: %s", session_id, e)
    return _hook


def _make_provider(preset: dict, thinking_depth: str):
    from planify.core.llm import create_provider

    return create_provider({
        "protocol": preset.get("protocol") or "",
        "base_url": preset.get("base_url") or "",
        "model_id": preset.get("model_id") or "",
        "api_key": preset.get("api_key") or "",
        "thinking_depth": thinking_depth or "auto",
    })


def _preset_or_none(preset_id: Optional[str]) -> Optional[dict]:
    if not preset_id:
        return None
    from doclens.web_v2 import presets_store

    try:
        return presets_store.get_preset_raw(preset_id) or None
    except Exception:  # noqa: BLE001
        return None


def _active_preset() -> Optional[dict]:
    """主会话当前生效的模型预设（员工 ``model_preset_id`` 为空时跟随它）。

    解析顺序：
    1. ``CORTEX_ACTIVE_LLM_PRESET`` 物化的是**预设名**，按名在全部 LLM 预设里反查；
    2. 按名查不到（预设被改名 / 删除）→ 用 runtime 的实际连接配置合成一个临时预设，
       保证技能仍能派活——跟随语义是「用主会话正在用的模型」，不是「找得到同名预设」。

    返回的预设结构与 ``presets_store.get_preset_raw`` 同形（id / name / model_id /
    base_url / protocol / api_key），可直接喂 :func:`_make_provider` 与兜底解析器。
    """
    from doclens.web_v2 import presets_store

    name = ""
    try:
        from doclens.web_v2.deps import get_config

        name = str(getattr(get_config(), "active_llm_preset", "") or "").strip()
    except Exception:  # noqa: BLE001 — deps 未初始化（测试 / 早期启动）
        name = ""
    if name:
        try:
            for p in presets_store.list_presets("llm"):
                if str(p.get("name") or "").strip().lower() == name.lower():
                    raw = presets_store.get_preset_raw(p["id"])
                    if raw:
                        return raw
        except Exception as e:  # noqa: BLE001
            logger.warning("按名解析主会话预设失败（%s）: %s", name, e)
    try:
        from doclens.web_v2.deps import get_agent

        rc = get_agent().runtime.config
        model_id = getattr(rc, "model_id", "") or ""
        if not model_id:
            return None
        return {
            "id": "", "kind": "llm", "name": name or "主会话模型",
            "model_id": model_id,
            "base_url": getattr(rc, "base_url", "") or "",
            "protocol": getattr(rc, "protocol", "") or "",
            "api_key": getattr(rc, "api_key", "") or "",
        }
    except Exception as e:  # noqa: BLE001
        logger.warning("按 runtime 配置合成主会话预设失败: %s", e)
        return None


def _work_preset_for(cfg: dict) -> tuple[Optional[dict], bool]:
    """员工的工作预设与实际来源。

    返回 ``(preset, follows_main)``。``model_preset_id`` 为空 = **跟随主会话**
    当前激活的模型（2026-12-11 用户决策）——员工不必各自绑定预设，主会话换模型时
    员工一并跟随。非空则仍按 id 解析，查不到返回 ``(None, False)``（配置错误）。
    """
    pid = str(cfg.get("model_preset_id") or "").strip()
    if not pid:
        return _active_preset(), True
    return _preset_or_none(pid), False


class _EmployeeFallback(QuotaFallbackResolver):
    """员工侧的兜底解析器：额外记住「切换到了哪个预设」。

    base 类只返回 ``FallbackCandidate``（provider / model_id / label），
    但员工下一个回合要用**新预设的 base_url / api_key** 重建解析器
    （否则每回合都从额度已耗尽的旧模型重新撞一次）。``_make_provider``
    是 base 类指定的候选构造点，在这里顺手记下 entry.preset。
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.chosen_provider: Any = None
        self.chosen_preset: Optional[dict] = None
        self.chosen_label: str = ""

    def _make_provider(self, entry) -> Any:  # type: ignore[override]
        provider = super()._make_provider(entry)
        if provider is not None:
            self.chosen_provider = provider
            self.chosen_preset = entry.preset
            self.chosen_label = entry.label
        return provider


def _employee_fallback(preset: Optional[dict], depth: str) -> tuple[Any, str]:
    """按员工预设构造兜底解析器；未配置兜底清单时返回 ``(None, "")``。

    阈值与主会话同源（``fallback_window_used_pct`` / ``fallback_balance_min``）；
    ``current_preset_name`` 用预设名——base 类按名反查 id 后跳过当前预设与
    同账号候选（额度按 key 计，同 key 换模型照样被拒）。
    """
    if not preset:
        return None, ""
    from doclens.web_v2.deps import get_config
    from doclens.web_v2.fallback_resolver import preset_label

    try:
        cfg = get_config()
        resolver = _EmployeeFallback(
            current_model_id=preset.get("model_id") or "",
            current_base_url=preset.get("base_url") or "",
            # 员工工作回合按文本处理；带图派活不在当前范围内
            require_vision=False,
            window_pct=getattr(cfg, "fallback_window_used_pct", 80),
            balance_min=getattr(cfg, "fallback_balance_min", 10.0),
            thinking_depth=depth or "auto",
            current_preset_name=preset.get("name") or "",
        )
    except Exception as e:  # noqa: BLE001 — 兜底构造失败不得阻断派活
        logger.warning("员工兜底解析器构造失败，按无兜底继续: %s", e)
        return None, ""
    if not resolver.enabled:
        return None, ""
    return resolver, preset_label(preset)


# ---- 派活预处理 ----


def _copy_template(template_path: Optional[str], artifact_dir: Path, workdir: Path) -> tuple[bool, set[str]]:
    """把模板整体拷入产物目录。返回 (是否有模板, 模板文件名集合)。"""
    if not template_path:
        return False, set()
    src = Path(template_path)
    src = src if src.is_absolute() else workdir / src
    if not src.exists():
        raise DispatchError(f"产物模板不存在：{template_path}", "TEMPLATE_MISSING", 400)
    names: set[str] = set()
    if src.is_dir():
        shutil.copytree(src, artifact_dir, dirs_exist_ok=True)
        names = {p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()}
    else:
        shutil.copy2(src, artifact_dir / src.name)
        names = {src.name}
    return True, names


def internal_skill_loader():
    """内部技能库的独立加载器（与公开技能的全局单例互不可见）。目录不存在 → None。"""
    from planify.skills.skill_loader import SkillLoader
    from doclens.web_v2.employees_store import internal_skills_dir

    root = internal_skills_dir()
    if not root.exists():
        return None
    return SkillLoader(root, auto_refresh=False)


#: 技能正文里引用工具名的正则（``mcp__server__tool`` 与裸工具名）。
#: 技能文档常写「用 mcp__arxiv__search 检索」这类指引，派活前须核对该工具
#: 是否在员工授权内——否则员工会改用 ``bash`` 自建通道，绕过宿主的工具调用
#: 计数（2026-12-08 真机：文献综述员因此把 32 份抓取落盘记成 0 检索量，
#: 被封顶 4 轮耗尽）。
_SKILL_TOOL_REF = re.compile(r"\b((?:mcp__[a-zA-Z0-9_]+__[a-zA-Z0-9_]+)|(?:[a-z][a-z0-9_]{2,30}))\b")


def _skill_referenced_tools(loader, skill_names: list[str]) -> dict[str, set[str]]:
    """技能正文引用的候选工具名 → {技能名: {工具名}}。

    只收 ``mcp__*``（跨进程、不经写入边界、且宿主度量靠它计数）与已知内置
    工具名；普通英文单词不当作工具，避免技能正文里的「search」「read」误报。
    """
    from doclens.web_v2.employees_store import internal_skills_dir

    root = internal_skills_dir()
    out: dict[str, set[str]] = {}
    for name in skill_names:
        body_path = root / name / "SKILL.md"
        try:
            body = body_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        found = {m for m in _SKILL_TOOL_REF.findall(body)
                 if m.startswith("mcp__") or m in KNOWN_BUILTIN_TOOLS}
        if found:
            out[name] = found
    return out


def _check_internal_skills(cfg: dict, loader, runtime=None) -> None:
    """派活前校验：引用的内部技能必须存在，且技能正文点名的工具必须已授权。

    两者都**不静默降级**——技能缺失或工具未授权都直接拒绝派活。

    另校验工具是否**真在运行时注册**（2026-12-08 真机教训）：文献综述员
    被授权 ``mcp__arxiv__search``/``download`` 且内置 arxiv server 确实挂载，
    但它误判「这两个工具在本运行时不存在」，改用 ``bash`` + ``urllib`` 自建
    检索——请求绕过宿主的工具调用计数通道，32 份抓取落盘被记成 0 检索量，
    封顶 4 轮耗尽。派活前把「技能点名 → 授权 → 运行时注册」三层对齐，
    并在系统提示词里显式告知员工「这些工具可用」，可避免该误判。
    """
    from doclens.web_v2.employees_store import internal_skills_dir

    names = set(loader.skills.keys()) if loader is not None else set()
    wanted = list(cfg.get("skills_allow") or [])
    rs = cfg.get("review_skill")
    if rs:
        wanted.append(rs)
    missing = [n for n in wanted if n not in names]
    if missing:
        raise DispatchError(
            f"内部技能不存在：{', '.join(missing)}（内部技能库：{internal_skills_dir()}）",
            "SKILL_MISSING", 400,
        )

    # 技能正文点名的工具必须已授权（tools_allow 为空 = 全部授权，跳过校验）
    allow = set(cfg.get("tools_allow") or [])
    deny = set(cfg.get("tools_deny") or [])
    if not allow:
        return
    refs = _skill_referenced_tools(loader, [n for n in wanted if n in names])
    unauthorized: list[str] = []
    for skill, tools in sorted(refs.items()):
        for t in sorted(tools):
            if t in deny or (t.startswith("mcp__") and t not in allow):
                unauthorized.append(f"{skill} → {t}")
    if unauthorized:
        raise DispatchError(
            "技能正文点名的工具未授权："
            + "；".join(unauthorized)
            + "。请在员工授权里补上这些工具，或改写技能正文——"
            "否则员工会改用 bash 自建通道，绕过宿主的工具调用计数。",
            "TOOL_NOT_AUTHORIZED", 400,
        )
    # 运行时确实注册了哪些工具（用于系统提示词显式告知员工，避免误判不可用）
    if runtime is not None:
        available = {t.get("name") for t in (getattr(runtime, "tools", None) or [])}
        cfg["_skill_tools_available"] = sorted(
            {t for tools in refs.values() for t in tools if t in available}
        )


# ---- 回合执行 ----


async def _run_turn(store, session_id: str, message: str, *, runtime, workdir: Path, provider,
                    model: str, tools: list, handlers: dict, skills_loader, system_extra: str,
                    interrupt, tracer, max_tool_rounds: int,
                    keep_tools_on_force: tuple = (), required_terminal_tool: str = "",
                    terminal_tool_reminder: str = "",
                    fallback_resolver=None, fallback_base_label: str = "") -> Any:
    """跑一个回合（工作或评审通用）并落库。返回 (RoundOutcome, emitter)。

    ``fallback_resolver``（ADR-0061）：额度耗尽 / 瞬时故障时由 runner 自动换模型
    重发同一请求。员工此前没接——真机（2026-12-11）GLM 5 小时额度用尽后员工派活
    直接 ``review_failed``，而主会话同时段自动切换后照常作答。
    """
    from doclens.web_v2.api._chat_emitter import ChatEventEmitter
    from doclens.web_v2.conversation_turn import base_streaming_config, run_conversation_turn

    emitter = ChatEventEmitter(queue=None, context_window=runtime.config.planify_context_window)
    # 派活 emitter 登记（2026-12-04）：挂进 chat_runner._emitters，恢复态
    # 前端经 GET /api/chat/trace 才能取到本回合的 tool_calls 快照与思考流
    # 尾部——此前未登记，派活会话页只有静态「后台继续生成」占位。
    from doclens.web_v2 import chat_runner as _cr
    _cr.attach_emitter(session_id, emitter)
    try:
        kw = {}
        if max_tool_rounds:
            kw["force_answer_rounds"] = max_tool_rounds
            if keep_tools_on_force:
                kw["force_answer_keep_tools"] = tuple(keep_tools_on_force)
        history = store.get_chat_history(session_id)
        _, outcome = await run_conversation_turn(
            store=store, session_id=session_id, message=message, history=history,
            runtime=runtime, provider=provider, model=model, tools=tools,
            handlers=handlers, emitter=emitter,
            config=base_streaming_config(
                runtime, required_terminal_tool=required_terminal_tool or None,
                terminal_tool_reminder=terminal_tool_reminder or None, **kw,
            ),
            interrupt=interrupt, system_extra=system_extra, skills_loader=skills_loader,
            tracer=tracer, loaded_skill_marker=_loaded_skill_marker(), base_prompt="minimal",
            fallback_resolver=fallback_resolver,
            fallback_base_label=fallback_base_label or model,
        )
    finally:
        _cr.detach_emitter(session_id, emitter)
    return outcome, emitter


def _loaded_skill_marker() -> str:
    from doclens.web_v2.api._chat_markers import LOADED_SKILL_MARKER

    return LOADED_SKILL_MARKER


def validate_delivery_declaration(workdir: Path, data: dict, artifact_dir: Optional[Path] = None,
                                  workdir_write: bool = False) -> dict:
    """核验申报路径存在且在工作目录内；只验证交接事实，不判断质量。

    相对路径的解析基准（2026-12-11 修订，取代 2026-12-05 的「先试工作目录再试产物目录」）：
    **一律以产物目录为根**。员工的工作边界就是产物目录，它写「调研报告.md」时指的是
    产物目录下的文件。先按工作目录试是反的——根目录一旦存在同名文件就静默指错对象：
    真机上四次评审字数恒为 4325，读的全是知识库根的同名旧文件，员工实测 9929/10027。
    现在**找不到就报错**（``exists=false, error=路径不存在``），不悄悄换地方找。

    先评后做模式：``artifact_dir`` 是工作台，但员工的实际交付是对既有文件的修改
    （``modified_files``），那些路径以**工作目录**为根——员工在派活说明里看到的是绝对路径
    或工作目录相对路径。故该模式仍按工作目录解析。

    全库可写（``workdir_write``，ADR-0134）：交付物可能落在知识库任意位置，
    相对路径以**工作目录**为根——员工的写入边界就是工作目录，它写「README.md」时
    指的是知识库根的文件，而不是产物目录下的同名文件。
    """
    root = workdir.resolve()
    art = artifact_dir.resolve() if artifact_dir is not None else None

    def _check(raw: str, base: Path) -> tuple[str, bool, str]:
        text = str(raw or "").strip()
        if not text:
            return "", False, "空路径"
        candidate = Path(text)
        if not candidate.is_absolute():
            candidate = base / candidate
        try:
            resolved = candidate.resolve()
            relative = resolved.relative_to(root).as_posix()
        except (OSError, ValueError):
            return text, False, "路径超出知识库工作目录"
        if not resolved.exists():
            return relative, False, f"路径不存在（相对路径按 {base} 解析）"
        return relative, True, ""

    items = []
    deliverable_base = root if workdir_write else (art or root)
    for item in data.get("deliverables") or []:
        if not isinstance(item, dict):
            continue
        path, exists, error = _check(str(item.get("path") or ""), deliverable_base)
        if path:
            items.append({
                "path": path, "kind": str(item.get("kind") or ""),
                "description": str(item.get("description") or ""),
                "exists": exists, **({"error": error} if error else {}),
            })
    modified = []
    for raw in data.get("modified_files") or []:
        path, exists, error = _check(str(raw), root)
        if path:
            modified.append({"path": path, "exists": exists,
                             **({"error": error} if error else {})})
    return {
        "summary": str(data.get("summary") or ""),
        "deliverables": items, "modified_files": modified,
        "verified": bool(items) and all(x["exists"] for x in items)
                    and all(x["exists"] for x in modified),
    }


class _SubmitDeliveryCatcher:
    def __init__(self, store, session_id: str, workdir: Path, on_declare=None,
                 artifact_dir: Optional[Path] = None, workdir_write: bool = False):
        self.store, self.session_id, self.workdir = store, session_id, workdir
        self.artifact_dir = artifact_dir
        self.workdir_write = workdir_write
        self.on_declare = on_declare
        self.result: Optional[dict] = None

    def __call__(self, **kw):
        if self.result is None:
            self.result = validate_delivery_declaration(
                self.workdir, kw, self.artifact_dir, workdir_write=self.workdir_write)
            self.store.append_event(self.session_id, KIND_DELIVERY, self.result)
            if self.on_declare is not None:
                try:
                    self.on_declare([d.get("path") for d in self.result["deliverables"] if d.get("path")])
                except Exception:  # noqa: BLE001
                    pass
        return json.dumps(self.result, ensure_ascii=False)


class _SubmitReviewCatcher:
    """评审回合的 submit_review handler：收到入参即记录；重复调用以首次为准。"""

    def __init__(self):
        self.result: Optional[dict] = None

    def __call__(self, **kw):
        if self.result is None:
            # 非法交卷不写入 result：handler 抛错给 runner 形成可纠错的 tool_result，
            # 宿主再提供仅提交工具的补救回合，绝不把空参数当作评审通过。
            if not isinstance(kw.get("issues"), list):
                raise ValueError("submit_review 需要 issues 数组（无问题传 []）")
            score = kw.get("score")
            if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 100:
                raise ValueError("submit_review 需要 0–100 的数值 score")
            self.result = dict(kw)
            return "评审结果已提交。评审结束。"
        return "评审结果已提交过，无需重复。"


def _review_result_from_input(inp: dict, threshold: int) -> ReviewResult:
    try:
        score = int(round(float(inp.get("score"))))
    except (TypeError, ValueError):
        raise ValueError("评审结果缺少合法分数")
    score = max(0, min(100, score))
    issues = [str(x).strip() for x in (inp.get("issues") or []) if str(x).strip()]
    suggestions = [str(x).strip() for x in (inp.get("suggestions") or []) if str(x).strip()]
    checks = []
    for c in inp.get("checks") or []:
        if isinstance(c, dict):
            checks.append({"name": str(c.get("name", "")), "value": str(c.get("value", "")),
                           "pass": bool(c.get("pass"))})
    return ReviewResult(score=score, passed=score >= threshold, issues=issues,
                        suggestions=suggestions, summary=str(inp.get("summary") or ""),
                        checks=checks)


class _TurnRunner:
    """回合执行器：封装 work/review 回合的公共参数与预算累计（ADR-0071 抽出以便两模式复用）。"""

    def __init__(self, store, session_id: str, *, runtime, workdir: Path, provider, model: str,
                 tools: list, handlers: dict, skills_loader, system_extra: str,
                 interrupt, tracer, max_rounds: int, review_rounds: int,
                 review_provider, review_model, review_skill: str, task: str, criteria: str,
                 threshold: int, artifact_dir: Path, review_scope: str = "",
                 work_mode: str = MODE_WORK_FIRST,
                 tools_allow: list[str] | None = None, tools_deny: list[str] | None = None,
                 requirements: Optional[list[reqs.Requirement]] = None,
                 work_preset: Optional[dict] = None, review_preset: Optional[dict] = None,
                 thinking_depth: str = "auto", unconditional_pass: bool = False,
                 acceptance_criteria: str = "", workdir_write: bool = False):
        self.store = store
        self.session_id = session_id
        self.runtime, self.workdir = runtime, workdir
        self.provider, self.model = provider, model
        self.tools, self.handlers = tools, handlers
        self.skills_loader = skills_loader
        self.system_extra = system_extra
        self.interrupt, self.tracer = interrupt, tracer
        self.max_rounds, self.review_rounds = max_rounds, review_rounds
        self.review_provider, self.review_model = review_provider, review_model
        self.review_skill, self.task, self.criteria = review_skill, task, criteria
        self.threshold = threshold
        self.artifact_dir = artifact_dir
        self.review_scope = review_scope
        self.work_mode = work_mode
        # ADR-0134：免检通过（分数不做门槛判定）、本次派活的验收标准（编排者提、用户确认）、
        # 全库可写（交付物线索以申报为准）。
        self.unconditional_pass = bool(unconditional_pass)
        self.acceptance_criteria = (acceptance_criteria or "").strip()
        self.workdir_write = bool(workdir_write)
        self.spent = 0
        # 兜底模型（ADR-0061）：预设随切换更新，下回合以新预设重建解析器。
        self.work_preset = work_preset
        self.review_preset = review_preset
        self.thinking_depth = thinking_depth or "auto"
        # ADR-0072 / ADR-0133：任务明示要求由编排者提取、经用户确认后传入；宿主不解析
        # 任务文本，这里只持有已校验的列表（先评后做不度量，忽略传入值）。
        # 全派活累计的互联网检索记录见 source_tool_calls。
        self.requirements: list[reqs.Requirement] = (
            list(requirements or []) if work_mode == MODE_WORK_FIRST else []
        )
        self.source_tool_calls: list[dict] = []
        self.declared: Optional[list[str]] = None
        #: 授权清单（白名单 − 黑名单 − 禁用）。**空白名单 = 全部授权**（ADR-0063），
        #: 此时 ``None`` 表示「不限制」，封顶判定不得把要求当成不可完成。
        #: 封顶判定「要求是否机制上可完成」用它而非运行时 tools 列表——后者只反映
        #: 已注册 schema，不含注入型工具与 MCP 通道。
        self.authorized_tool_names: set[str] | None = (
            (set(tools_allow) - set(tools_deny or [])) if tools_allow else None
        )
        # 派活留档（实验数据）：逐回合累计，落盘 assignment_record.json。
        # 只累加标量与摘要，不存原始 tool_calls（体积大且含中间产物路径）。
        self.turn_log: list[dict] = []

    async def work(self, message: str, ensure: bool = True):
        """工作/修复回合。``ensure=False`` 用于首轮（首条消息已由 dispatch 落库）。"""
        if ensure:
            self.store.ensure_message_user(self.session_id, message)
        spent_before = self.spent
        started_model = self.model
        resolver, base_label = _employee_fallback(self.work_preset, self.thinking_depth)
        outcome, emitter = await _run_turn(
            self.store, self.session_id, message, runtime=self.runtime, workdir=self.workdir,
            provider=self.provider, model=self.model,
            tools=self.tools + [DELIVERY_TOOL_SCHEMA],
            handlers={**self.handlers, "submit_deliverables": _SubmitDeliveryCatcher(
                self.store, self.session_id, self.workdir, on_declare=self._remember_declared,
                artifact_dir=self.artifact_dir, workdir_write=self.workdir_write)},
            skills_loader=self.skills_loader, system_extra=self.system_extra,
            interrupt=self.interrupt, tracer=self.tracer, max_tool_rounds=self.max_rounds,
            keep_tools_on_force=("submit_deliverables",),
            fallback_resolver=resolver, fallback_base_label=base_label,
        )
        switched = self._absorb_fallback(resolver, work=True)
        self.spent += sum_usage(emitter.usages)
        self._collect_sources(emitter)
        self.turn_log.append(_turn_record(
            "work", len(self.turn_log), emitter, self.spent - spent_before,
            error=getattr(outcome, "error", None) or "",
            extra={"declared": bool(self.declared), "tool_rounds_cap": self.max_rounds,
                   "model": started_model, **({"fallback_to": self.model} if switched else {})},
        ))
        return outcome, emitter

    def _absorb_fallback(self, resolver, *, work: bool) -> bool:
        """回合结束后接住兜底切换：下回合用新预设（否则每次都从耗尽模型重撞）。

        返回是否真的发生了切换，供回合留档（``assignment_record.json``）记下
        本回合换了模型——派活失败复盘时要能看出是额度问题还是内容问题。
        """
        if resolver is None or getattr(resolver, "chosen_preset", None) is None:
            return False
        if work:
            self.provider = resolver.chosen_provider
            self.model = str(resolver.chosen_preset.get("model_id") or "")
            self.work_preset = resolver.chosen_preset
        else:
            self.review_provider = resolver.chosen_provider
            self.review_model = str(resolver.chosen_preset.get("model_id") or "")
            self.review_preset = resolver.chosen_preset
        logger.warning("[%s] 员工兜底切换（%s）→ %s", self.session_id,
                       "工作" if work else "评审", resolver.chosen_label)
        return True

    def _remember_declared(self, paths: list[str]) -> None:
        """记住员工最近一次申报的交付路径（ADR-0072 计数对象优先取申报文件）。"""
        if paths:
            self.declared = list(paths)

    def _collect_sources(self, emitter) -> None:
        """累计本回合的互联网下载 / 抓取 / S2 核实调用（ADR-0072 检索量证据）。"""
        if self.requirements and any(r.kind == "sources" for r in self.requirements):
            countable = (reqs.ARXIV_DOWNLOAD_TOOLS | reqs.ARXIV_VERIFY_TOOLS
                         | reqs.WEB_FETCH_TOOLS)
            calls = getattr(emitter, "tool_calls", None) or []
            self.source_tool_calls.extend(
                c for c in calls if isinstance(c, dict) and c.get("name") in countable
            )

    async def _measure(self) -> Optional[dict]:
        """评审前度量（worker 线程）。没有可度量要求 → None（机制静默）；
        度量本身抛错 → 记为失败、评审照常（ADR-0072 §8）。

        全库可写且未申报交付物时**跳过并注明**（ADR-0134）：产物目录里只有临时文件，
        退回扫目录等于对着一个几乎空的目录得出 0——那会把「没申报」误报成「字数不达标」。
        检索量不依赖文件，仍然照常统计。
        """
        if not self.requirements or not any(
                r.tier in reqs.MEASURABLE_TIERS for r in self.requirements):
            return None
        if self.workdir_write and not self.declared:
            only_sources = all(r.kind == "sources" for r in self.requirements)
            if only_sources:
                pass  # 检索量只看工具调用记录，不依赖交付物，照常度量
            else:
                src = None
                if any(r.kind == "sources" for r in self.requirements):
                    try:
                        src = reqs.count_sources(self.source_tool_calls)
                    except Exception:  # noqa: BLE001
                        src = None
                return {
                    "requirements": [r.__dict__ for r in self.requirements],
                    "length": None, "sections": None, "sources": src, "figures": None,
                    "unmet": [], "skipped": "全库可写且未申报交付物，字数 / 章节 / 图表未度量",
                }
        try:
            m = await asyncio.to_thread(
                reqs.measure, self.artifact_dir, self.workdir, self.requirements,
                self.declared, self.source_tool_calls,
            )
            return m.to_payload()
        except Exception as e:  # noqa: BLE001
            logger.warning("[%s] host measurement failed: %s", self.session_id, e)
            return {"requirements": [r.__dict__ for r in self.requirements],
                    "length": None, "sections": None, "sources": None, "figures": None,
                    "unmet": [], "error": f"度量失败：{type(e).__name__}"}

    def _unachievable_requirements(self) -> set[str]:
        """本派活在授权工具集下**机制上不可能完成**的要求标签。

        2026-12-08 真机教训：文献综述员被要求「检索至少 25 份互联网资料」，
        但它误判 arxiv MCP 不可用、改用 ``bash`` 自建检索，宿主计数通道看不见
        → 检索量恒为 0 → 封顶 4 轮耗尽、776,826 token 浪费。

        封顶规则原本是「未达标 → 阈值−1」，上限恰为阈值减一，因此**只要存在
        不可完成的要求，派活永远无法达标**。这里把这类要求排除在封顶之外
        （仍照常度量、照常在评审指令与返工指令里报告），只封「可完成但未完成」的。

        判定依据是**授权清单**（``tools_allow``/``tools_deny``），不是运行时
        ``tools`` 列表：后者只反映已注册的 schema，员工仍可能经注入型工具或
        MCP 通道完成工作；而授权清单为「白名单 − 黑名单 − 禁用」的结果，
        是派活前就确定的边界。
        """
        if not getattr(self, "requirements", None):
            return set()
        # 空白名单 = 全部授权（ADR-0063），不存在「机制上不可完成」的要求；
        # 属性缺失（测试直接构造 _TurnRunner）同样视为不限制。
        authorized = getattr(self, "authorized_tool_names", None)
        if authorized is None:
            return set()
        countable = (reqs.ARXIV_DOWNLOAD_TOOLS | reqs.ARXIV_VERIFY_TOOLS
                     | reqs.WEB_FETCH_TOOLS)
        out: set[str] = set()
        for r in self.requirements:
            if r.kind == "sources" and not (self.authorized_tool_names & countable):
                out.add(r.label)
        return out

    def _cap_if_unmet(self, result: ReviewResult, measures: Optional[dict]) -> ReviewResult:
        """封顶兜底（ADR-0072 §1）：明确要求未达标时分数按阈值−1 计，保留模型原分。

        **例外**：机制上不可完成的要求不参与封顶（见 :meth:`_unachievable_requirements`），
        否则分数上限恒为阈值−1，派活永远无法达标。
        """
        if result.kind == "failed" or result.score is None or not measures:
            return result
        m = reqs.Measures.from_payload(measures)
        blocking = [u for u in m.unmet if u not in self._unachievable_requirements()]
        if not blocking or result.score < self.threshold:
            return result
        result.raw_score = result.score
        result.score = max(0, self.threshold - 1)
        result.passed = False
        return result

    async def review(self, phase: str = PHASE_REVIEW, ensure: bool = True) -> ReviewResult:
        """评审/预检回合：构造指令 → 落库 → 跑 → 取 submit_review 结果。

        ``ensure=False`` 用于先评后做的预检回合（预检指令已由 dispatch 落库；
        ensure 的幂等只看「末条是否同内容 user」，此刻末条是 KIND_START 事件，
        再 ensure 会重复落——2026-11-25 已踩过的坑）。
        """
        catcher = _SubmitReviewCatcher()
        handlers = dict(self.handlers)
        handlers["submit_review"] = catcher
        tools = self.tools + [{"name": "submit_review",
                               "description": REVIEW_TOOL_SCHEMA["description"],
                               "input_schema": REVIEW_TOOL_SCHEMA["input_schema"]}]
        measures = await self._measure() if phase == PHASE_REVIEW else None
        order = build_review_order(
            self.review_skill, self.artifact_dir, self.task, self.criteria, self.threshold,
            self.review_rounds, phase=phase, review_scope=self.review_scope,
            work_mode=self.work_mode, measures=measures,
            acceptance_criteria=self.acceptance_criteria,
            unconditional_pass=self.unconditional_pass and phase == PHASE_REVIEW,
            workdir_write=self.workdir_write,
            declared=list(self.declared) if self.declared else None,
            is_git_repo=(self.workdir / ".git").exists(),
        )
        if ensure:
            self.store.ensure_message_user(self.session_id, order)
        started_model = self.review_model
        resolver, base_label = _employee_fallback(self.review_preset, self.thinking_depth)
        outcome, emitter = await _run_turn(
            self.store, self.session_id, order, runtime=self.runtime, workdir=self.workdir,
            provider=self.review_provider, model=self.review_model, tools=tools,
            handlers=handlers, skills_loader=self.skills_loader, system_extra=self.system_extra,
            interrupt=self.interrupt, tracer=self.tracer, max_tool_rounds=self.review_rounds,
            keep_tools_on_force=("submit_review",),
            required_terminal_tool="submit_review",
            fallback_resolver=resolver, fallback_base_label=base_label,
        )
        switched = self._absorb_fallback(resolver, work=False)
        self.spent += sum_usage(emitter.usages)
        label = "预检" if phase == PHASE_PRE_REVIEW else "评审"
        recovered = False
        submit_turn_tokens = 0
        if catcher.result is None and not outcome.error and not self.interrupt.is_set():
            recovered = True
            # 独立交卷兜底（ADR-0101，收窄 ADR-0065 §3「否决催一次」）：正常评审即便
            # 空响应/文字结束，也再给一次只含 submit_review 的机会。Planify
            # required_terminal_tool 会把交卷阶段的普通文本再拉回一次；此处不解析
            # 自然语言分数、不伪造通过、不重跑评审调查。
            logger.warning("[%s] %s未提交，启动独立 submit_review 交卷回合", self.session_id, label)
            submission_message = (
                "<review-submission-required>\n"
                "评审调查已结束。禁止继续检索、修改文件或用文字总结代替交卷。"
                "请仅根据已获得的证据立即调用 submit_review；未能核实的项目写入 issues/checks。"
                "提交后本回合立即结束。\n"
                "</review-submission-required>"
            )
            self.store.ensure_message_user(self.session_id, submission_message)
            submit_outcome, submit_emitter = await _run_turn(
                self.store, self.session_id, submission_message,
                runtime=self.runtime, workdir=self.workdir,
                provider=self.review_provider, model=self.review_model,
                tools=[{"name": "submit_review",
                        "description": REVIEW_TOOL_SCHEMA["description"],
                        "input_schema": REVIEW_TOOL_SCHEMA["input_schema"]}],
                handlers={"submit_review": catcher},
                skills_loader=None, system_extra=self.system_extra,
                interrupt=self.interrupt, tracer=self.tracer, max_tool_rounds=1,
                keep_tools_on_force=("submit_review",),
                required_terminal_tool="submit_review",
            )
            submit_turn_tokens = sum_usage(submit_emitter.usages)
            self.spent += submit_turn_tokens
            if submit_outcome.error:
                outcome = submit_outcome
        if catcher.result is None:
            result = ReviewResult(
                score=None, passed=False, kind="failed", phase=phase,
                error=(f"{label}回合未调用 submit_review 就结束。{('错误：' + outcome.error) if outcome.error else '员工最后说：' + (emitter.get_full_text() or '（无）')[:300]}"),
                measures=measures,
            )
            self._log_review(phase, emitter, submit_turn_tokens, result, recovered, measures,
                            started_model=started_model, switched=switched)
            return result
        try:
            r = _review_result_from_input(catcher.result, self.threshold)
            r.phase = phase
            r.recovered_by_submission = recovered
            r.measures = measures
            if self.unconditional_pass and phase == PHASE_REVIEW:
                # 免检通过（ADR-0134）：分数不做门槛判定，也不封顶——封顶的前提是
                # 「明确要求未达标就不许达标」，而这里本来就不以分数定去留。原分照记。
                r.unconditional = True
                capped = r
            else:
                capped = self._cap_if_unmet(r, measures)
            self._log_review(phase, emitter, submit_turn_tokens, capped, recovered, measures,
                             started_model=started_model, switched=switched)
            return capped
        except ValueError as e:
            result = ReviewResult(score=None, passed=False, kind="failed", phase=phase, error=str(e),
                                measures=measures)
            self._log_review(phase, emitter, submit_turn_tokens, result, recovered, measures,
                            started_model=started_model, switched=switched)
            return result

    def _log_review(self, phase: str, emitter, submit_turn_tokens: int,
                    result: ReviewResult, recovered: bool,
                    measures: Optional[dict], *, started_model: str = "",
                    switched: bool = False) -> None:
        """评审回合留档（含封顶前后分数与交卷兜底标记）。

        回合类型放在 ``kind``（review / pre_review，与工作回合的 work 对齐）；
        评审结果种类放 ``result_kind``（review / failed）——两者不可共用一个字段，
        否则失败回合会被记成 kind="failed" 而丢掉「这是评审回合」的信息。
        ``started_model`` / ``switched``：本回合起始模型与是否发生兜底切换。
        """
        self.turn_log.append(_turn_record(
            "review" if phase == PHASE_REVIEW else "pre_review",
            len(self.turn_log), emitter, sum_usage(emitter.usages) + submit_turn_tokens,
            error=result.error,
            extra={
                "score": result.score, "raw_score": result.raw_score,
                "passed": result.passed, "result_kind": result.kind,
                "threshold": self.threshold,
                "capped": result.raw_score is not None and result.raw_score != result.score,
                "recovered_by_submission": recovered,
                "submission_turn_tokens": submit_turn_tokens,
                "unmet": list((measures or {}).get("unmet") or []),
                "n_issues": len(result.issues), "n_checks": len(result.checks),
                "tool_rounds_cap": self.review_rounds,
                "model": started_model,
                **({"fallback_to": self.review_model} if switched else {}),
            },
        ))


def _pick_review_provider(cfg: dict, depth: str, provider, model, work_preset: Optional[dict] = None):
    """评审模型清单按序尝试（空清单 = 工作模型）。返回 (provider, model, preset)。"""
    rp, rm, rp_preset = provider, model, work_preset
    for pid in cfg.get("review_model_presets") or []:
        p = _preset_or_none(pid)
        if p is not None:
            try:
                rp = _make_provider(p, depth)
                rm = p.get("model_id") or ""
                rp_preset = p
                break
            except Exception as e:  # noqa: BLE001
                logger.warning("review preset %s unusable: %s", pid, e)
    return rp, rm, rp_preset


async def _loop(state: AssignmentState, cfg: dict, task: str, first_message: str,
                system_extra: str, pre_review_message: str = "",
                requirements: Optional[list[reqs.Requirement]] = None,
                acceptance_criteria: str = "") -> None:
    """派活主循环（后台 task）：按工作模式分支。

    work_first：工作回合 → 评审回合 → 返工指令，直至结局。
    review_first（ADR-0071）：预检 → （零 issues 且达标则直接结束）修复 → 复审 → 返工…
    """
    from doclens.web_v2.deps import get_agent, get_sessions_store
    from planify.core.llm.trace import LLMTracer
    store = get_sessions_store()
    agent = get_agent()
    runtime = agent.runtime
    workdir = Path(agent.workdir)
    session_id = state.session_id

    work_preset, follows_main = _work_preset_for(cfg)
    if work_preset is None:
        raise DispatchError(
            "员工的工作模型预设不存在" if not follows_main
            else "无法确定主会话模型（active_llm_preset / runtime 配置均不可用）",
            "MODEL_MISSING", 400,
        )
    depth = cfg.get("thinking_depth") or "auto"
    provider = _make_provider(work_preset, depth)
    model = work_preset.get("model_id") or ""

    mode = cfg.get("work_mode") or MODE_WORK_FIRST
    # 审查范围固定 = 工作目录（ADR-0071 修订）；员工配置的 review_scope 本期忽略
    review_scope = workdir.as_posix()
    threshold = int(cfg.get("score_threshold") or 90)
    max_iter = int(cfg.get("max_iterations") or 5)
    budget = int(cfg.get("token_budget") or 0)
    max_rounds = int(cfg.get("max_tool_rounds") or 0)
    review_rounds = int(cfg.get("review_tool_rounds") or 0)
    criteria = cfg.get("review_criteria") or ""
    review_skill = cfg.get("review_skill") or ""
    artifact_dir = state.artifact_dir

    allowed = set(resolve_tools(runtime.tools, cfg.get("tools_allow") or [], cfg.get("tools_deny") or []))
    # 员工需要 load_skill 才能按需加载内部技能；强制加入（白名单由 handler 校验）
    skill_names = set(cfg.get("skills_allow") or [])
    if review_skill:
        skill_names.add(review_skill)
    base_handlers = {k: v for k, v in runtime.tool_handlers.items() if k in allowed}
    # inspect_image 已全局注册（2026-12-21），这里只按产物目录覆盖 handler（见
    # build_vision_injection）。放在 bind_write_boundary 之前——它是只读工具，
    # 不参与写入边界。
    _, vision_handlers = build_vision_injection(allowed, workdir, artifact_dir)
    base_handlers.update(vision_handlers)
    # 写入边界的根（ADR-0134 把「流程顺序」与「能写哪里」解耦）：
    # - workdir_write：全库可写，任何工作模式下边界都是知识库工作目录；
    # - review_first（问题导向写入，ADR-0071）：边界同为知识库工作目录，
    #   「只改 issues 相关位置」是提示词约束，改动面由复审 diff 核实；
    # - 其余：仅本次产物目录。
    if bool(cfg.get("workdir_write")) or mode == MODE_REVIEW_FIRST:
        base_handlers = bind_write_boundary(base_handlers, workdir, workdir)
    else:
        base_handlers = bind_write_boundary(base_handlers, artifact_dir, workdir)
    loader = internal_skill_loader()
    if loader is None:
        raise DispatchError("内部技能库不存在", "SKILL_MISSING", 400)
    base_handlers["load_skill"] = build_skill_allowlist_handler(
        _internal_load_skill_handler(loader, runtime), skill_names,
    )
    base_tools = [t for t in runtime.tools if t.get("name") in allowed]
    if "load_skill" not in allowed:
        base_tools = [t for t in runtime.tools if t.get("name") == "load_skill"] + base_tools
    # 清单只列白名单内的内部技能：用 loader 的 disabled 机制（只影响 descriptions）
    loader.set_disabled(set(loader.skills.keys()) - skill_names)

    interrupt = state.interrupt
    tracer = LLMTracer.create(label="employee", session_key=session_id, workdir=agent.workdir)
    review_provider, review_model, review_preset = _pick_review_provider(
        cfg, depth, provider, model, work_preset)
    runner = _TurnRunner(
        store, session_id, runtime=runtime, workdir=workdir, provider=provider, model=model,
        tools=base_tools, handlers=base_handlers, skills_loader=loader, system_extra=system_extra,
        interrupt=interrupt, tracer=tracer, max_rounds=max_rounds, review_rounds=review_rounds,
        review_provider=review_provider, review_model=review_model, review_skill=review_skill,
        task=task, criteria=criteria, threshold=threshold, artifact_dir=artifact_dir,
        review_scope=review_scope, work_mode=mode,
        tools_allow=cfg.get("tools_allow") or [], tools_deny=cfg.get("tools_deny") or [],
        requirements=requirements,
        work_preset=work_preset, review_preset=review_preset, thinking_depth=depth,
        unconditional_pass=bool(cfg.get("unconditional_pass")),
        acceptance_criteria=acceptance_criteria,
        workdir_write=bool(cfg.get("workdir_write")),
    )

    store.append_event(session_id, KIND_START, {
        "employee_id": state.employee_id, "employee_name": state.employee_name,
        "artifact_dir": artifact_dir.as_posix(), "threshold": threshold,
        "max_iterations": max_iter, "token_budget": budget, "task": task,
        "work_mode": mode, "review_scope": review_scope,
        "origin_scope": state.origin_scope, "request_id": state.request_id,
        "requirements": [r.__dict__ for r in runner.requirements],
        "acceptance_criteria": runner.acceptance_criteria,
        "unconditional_pass": runner.unconditional_pass,
        "workdir_write": runner.workdir_write,
    })
    outcome: str = OUTCOME_INTERRUPTED
    final_score: Optional[int] = None
    last_review: Optional[ReviewResult] = None
    try:
        if mode == MODE_REVIEW_FIRST:
            outcome, final_score = await _loop_review_first(
                state, runner, first_message, pre_review_message, budget,
                max_iter, artifact_dir, review_scope,
            )
        else:
            outcome, final_score = await _loop_work_first(
                state, runner, first_message, budget, max_iter, artifact_dir,
            )
        if (state.stop_requested or interrupt.is_set()) and outcome != OUTCOME_PASSED:
            outcome = OUTCOME_STOPPED
    except asyncio.CancelledError:
        outcome = OUTCOME_STOPPED if (state.stop_requested or interrupt.is_set()) else OUTCOME_INTERRUPTED
        raise
    except DispatchError:
        raise
    except Exception as e:  # noqa: BLE001
        logger.exception("[employee:%s] assignment crashed: %s", state.employee_name, e)
        outcome = OUTCOME_REVIEW_FAILED
        last_review = ReviewResult(score=None, passed=False, kind="failed", error=str(e))
        store.append_event(session_id, KIND_REVIEW, last_review.to_payload(state.iteration, threshold))
    finally:
        # 循环正常返回时不经过上面的异常分支；免检标记与评审要点要从 state 上取。
        final_review = last_review if last_review is not None else state.last_review
        end_payload = {
            "outcome": outcome, "score": final_score, "iterations": state.iteration,
            "employee_id": state.employee_id, "tokens_spent": runner.spent, "token_budget": budget,
            "unconditional_pass": runner.unconditional_pass,
        }
        if final_review is not None and final_review.unconditional:
            # 免检通过（ADR-0134）：结局 passed 不蕴含分数过阈值，结束条带标记与评审要点，
            # 让结局卡与编排者能分辨「这是免检通过」而非「达阈值」。
            end_payload["unconditional"] = True
            end_payload["review_issues"] = list(final_review.issues)
            end_payload["review_summary"] = final_review.summary
        store.append_event(session_id, KIND_END, end_payload)
        # 派活留档（实验数据）：结局落定后写产物目录，失败不影响结局。
        write_assignment_record(
            artifact_dir, session_id=session_id,
            employee={"id": state.employee_id, "name": state.employee_name},
            task=task, work_mode=mode,
            outcome=outcome, score=final_score, iterations=state.iteration,
            tokens_spent=runner.spent, token_budget=budget, threshold=threshold,
            max_iterations=max_iter, turn_log=runner.turn_log,
            requirements=[r.__dict__ for r in runner.requirements],
            declared=runner.declared,
        )
        with _lock:
            _active.pop(session_id, None)
        try:
            unregister_interrupt(session_id, interrupt)
        except Exception:  # noqa: BLE001
            pass
        logger.info("[employee:%s] assignment %s ended: %s score=%s tokens=%s/%s",
                    state.employee_name, session_id, outcome, final_score, runner.spent, budget)


async def _loop_work_first(state, runner: _TurnRunner, first_message: str, budget: int,
                           max_iter: int, artifact_dir: Path) -> tuple[str, Optional[int]]:
    """先做后评：工作 → 评审 → 返工，直至结局。"""
    store, session_id, threshold = runner.store, runner.session_id, runner.threshold
    last_review: Optional[ReviewResult] = None
    outcome: str = OUTCOME_EXHAUSTED
    for i in range(1, max_iter + 1):
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        state.iteration = i
        # ---- 工作回合 ----
        if i == 1:
            message = first_message
            ensure = False
        else:
            assert last_review is not None
            message = build_rework_order(last_review, threshold, artifact_dir)
            if budget and runner.spent * 5 >= budget * 4:
                message = build_budget_warning(runner.spent, budget) + message
            ensure = True
        round_outcome, _emitter = await runner.work(message, ensure=ensure)
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        if round_outcome.error:
            last_review = ReviewResult(score=None, passed=False, kind="failed",
                                       error=f"工作回合失败：{round_outcome.error}")
            store.append_event(session_id, KIND_REVIEW, last_review.to_payload(i, threshold))
            outcome = OUTCOME_REVIEW_FAILED
            break
        if budget and runner.spent >= budget:
            outcome = OUTCOME_BUDGET
            break
        # ---- 评审回合 ----
        last_review = await runner.review(PHASE_REVIEW)
        state.last_review = last_review
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        store.append_event(session_id, KIND_REVIEW, last_review.to_payload(i, threshold))
        if last_review.kind == "failed":
            outcome = OUTCOME_REVIEW_FAILED
            break
        if last_review.unconditional:
            # 免检通过（ADR-0134）：评审正常提交即达标，不比阈值、不返工。
            return OUTCOME_PASSED, last_review.score
        if last_review.score is not None and last_review.score >= threshold:
            return OUTCOME_PASSED, last_review.score
        if budget and runner.spent >= budget:
            outcome = OUTCOME_BUDGET
            break
    return outcome, last_review.score if last_review is not None else None


async def _loop_review_first(state, runner: _TurnRunner, first_message: str,
                             pre_review_message: str, budget: int, max_iter: int,
                             artifact_dir: Path, review_scope: str) -> tuple[str, Optional[int]]:
    """先评后做（ADR-0071）：预检 → 修复 → 复审 → 返工…。

    预检指令在 dispatch 已落库（紧跟首条派活说明、中间不跑模型），故预检回合
    直接以 ``pre_review_message`` 为 message 跑，不重复 ensure。
    """
    store, session_id, threshold = runner.store, runner.session_id, runner.threshold
    last_review: Optional[ReviewResult] = None
    # ---- 预检（第 0 步，不计迭代；预检指令已由 dispatch 落库，不重复 ensure）----
    pre = await runner.review(PHASE_PRE_REVIEW, ensure=False)
    if runner.interrupt.is_set():
        return OUTCOME_STOPPED, None
    state.last_review = pre
    store.append_event(session_id, KIND_REVIEW, pre.to_payload(0, threshold))
    if pre.kind == "failed":
        return OUTCOME_REVIEW_FAILED, None
    # 无问题即达标：零 issues 且分数 ≥ 阈值 → 直接结束，不修复不复审
    if not pre.issues and pre.score is not None and pre.score >= threshold:
        return OUTCOME_PASSED, pre.score
    if budget and runner.spent >= budget:
        return OUTCOME_BUDGET, None
    last_review = pre
    outcome: str = OUTCOME_EXHAUSTED
    for i in range(1, max_iter + 1):
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        state.iteration = i
        # ---- 修复回合（首轮 = fix-order，后续 = rework-order）----
        if i == 1:
            message = build_fix_order(pre, artifact_dir)
        else:
            assert last_review is not None
            message = build_rework_order(last_review, threshold, artifact_dir)
            if budget and runner.spent * 5 >= budget * 4:
                message = build_budget_warning(runner.spent, budget) + message
        round_outcome, _emitter = await runner.work(message, ensure=True)
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        if round_outcome.error:
            last_review = ReviewResult(score=None, passed=False, kind="failed",
                                       error=f"修复回合失败：{round_outcome.error}")
            store.append_event(session_id, KIND_REVIEW, last_review.to_payload(i, threshold))
            outcome = OUTCOME_REVIEW_FAILED
            break
        if budget and runner.spent >= budget:
            outcome = OUTCOME_BUDGET
            break
        # ---- 复审 ----
        last_review = await runner.review(PHASE_REVIEW)
        state.last_review = last_review
        if runner.interrupt.is_set():
            outcome = OUTCOME_STOPPED
            break
        store.append_event(session_id, KIND_REVIEW, last_review.to_payload(i, threshold))
        if last_review.kind == "failed":
            outcome = OUTCOME_REVIEW_FAILED
            break
        if last_review.score is not None and last_review.score >= threshold:
            return OUTCOME_PASSED, last_review.score
        if budget and runner.spent >= budget:
            outcome = OUTCOME_BUDGET
            break
    return outcome, last_review.score if last_review is not None else None


def _internal_load_skill_handler(loader, runtime):
    """内部技能的 load_skill 底层 handler（与框架的公开 load_skill 同契约：
    返回 XML 包装的技能正文；成功时按会话标记已加载）。"""
    from planify.skills.access_state import get_current_session_id, mark_loaded_if_known

    state = getattr(runtime, "skill_access_state", None)

    def _handle(name: str) -> str:
        body = loader.load(name)
        mark_loaded_if_known(state, get_current_session_id(), name, body)
        return body

    return _handle


def _new_session(employee: dict, task: str) -> str:
    """建派活会话（type=chat，mode=employee，标题 = 员工名 · 任务前 20 字）。"""
    from doclens.web_v2.deps import get_sessions_store
    from doclens.web_v2.sessions_store import SessionSummary, SessionType

    store = get_sessions_store()
    now = datetime.now(timezone.utc)
    more = "…" if len(task) > 20 else ""
    session_id = store.new_session_id()
    store.create(SessionSummary(
        id=session_id, type=SessionType.CHAT,
        title=f"{employee['name']} · {task[:20]}{more}", preview=task[:120], mode=SESSION_MODE,
        created_at=now, updated_at=now,
    ))
    return session_id


def prepare_dispatch(employee: dict, task: str, origin_scope: str, request_id: str,
                     requirements: Any = None, acceptance_criteria: str = "") -> dict:
    """worker 线程预处理：校验要求、预留员工、建目录与会话，不创建 asyncio task。

    ``requirements``（ADR-0133）：编排者提取并经用户确认的可数要求，**必填**——
    空数组表示「用户确认无可数要求」，``None`` / 缺失与结构不合法一律
    ``REQUIREMENTS_INVALID``（400），不建目录、不建会话。宿主不解析 task 文本。

    ``acceptance_criteria``（ADR-0134）：编排者提、经用户确认的本次验收标准，可选；
    原样带进评审指令，与员工固有的评审标准并列。宿主不解析、不校验内容。
    """
    from doclens.web_v2.chat_interrupt import register_interrupt_hook
    from doclens.web_v2.deps import get_agent, get_sessions_store

    task = (task or "").strip()
    acceptance_criteria = (acceptance_criteria or "").strip()
    if not task:
        raise DispatchError("任务不能为空", "EMPTY_TASK", 400)
    mode = employee.get("work_mode") or MODE_WORK_FIRST
    validated: list[reqs.Requirement] = []
    if mode == MODE_WORK_FIRST:
        try:
            validated = reqs.validate_requirements(requirements)
        except reqs.RequirementValueError as e:
            raise DispatchError(f"可数要求不合法：{e}", "REQUIREMENTS_INVALID", 400) from None
    with _lock:
        busy = next((st for st in _active.values() if st.employee_id == employee["id"]), None)
        if busy is not None:
            raise DispatchError(f"员工「{employee['name']}」有进行中的派活", "EMPLOYEE_BUSY", 409)
        reserved = AssignmentState(
            session_id=f"reserved-{employee['id']}", employee_id=employee["id"],
            employee_name=employee["name"], artifact_dir=Path(), started_at="",
            origin_scope=origin_scope, request_id=request_id,
        )
        _active[reserved.session_id] = reserved
    session_id = ""
    try:
        if _work_preset_for(employee)[0] is None:
            raise DispatchError(
                "工作模型预设不存在，请先在员工设置里改配（留空 = 跟随主会话模型）",
                "MODEL_MISSING", 400,
            )
        if not employee.get("review_skill"):
            raise DispatchError("未配置评审技能", "SKILL_MISSING", 400)
        loader = internal_skill_loader()
        if loader is None:
            raise DispatchError("内部技能库不存在", "SKILL_MISSING", 400)

        agent = get_agent()
        workdir = Path(agent.workdir)
        # 传 runtime：校验技能点名的工具是否真在运行时注册（避免员工误判不可用）
        _check_internal_skills(employee, loader, runtime=agent.runtime)
        mode = employee.get("work_mode") or MODE_WORK_FIRST
        review_scope = workdir.as_posix()
        artifact_dir = assignment_dir(workdir, employee["artifact_root"], task,
                                      employee_name=str(employee.get("name") or ""),
                                      request_id=request_id, origin_scope=origin_scope)
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / SCRATCH_SUBDIR).mkdir(exist_ok=True)
        # 目录名是任务哈希：任务原文落 _task.md，人打开目录能看到这次要做什么
        write_task_note(artifact_dir, task=task, employee=employee,
                        request_id=request_id, origin_scope=origin_scope)
        has_template = False
        if mode != MODE_REVIEW_FIRST:
            try:
                has_template, _ = _copy_template(employee.get("template_path"), artifact_dir, workdir)
            except DispatchError:
                shutil.rmtree(artifact_dir, ignore_errors=True)
                raise

        session_id = _new_session(employee, task)
        workdir_write = bool(employee.get("workdir_write"))
        system_extra = build_system_extra(
            employee.get("prompt") or "", workdir, artifact_dir, employee.get("skills_allow") or [],
            mode=mode, review_scope=review_scope, requirements=validated,
            skill_tools_available=employee.get("_skill_tools_available"),
            workdir_write=workdir_write,
        )
        brief = build_brief(
            task, artifact_dir, has_template, int(employee.get("score_threshold") or 90),
            employee.get("review_criteria") or "", int(employee.get("max_iterations") or 5),
            mode=mode, review_scope=review_scope, is_git_repo=(workdir / ".git").exists(),
            workdir_write=workdir_write,
            unconditional_pass=bool(employee.get("unconditional_pass")),
            acceptance_criteria=acceptance_criteria,
        )
        store = get_sessions_store()
        store.ensure_message_user(session_id, brief)
        store.append_event(session_id, KIND_START, {
            "employee_id": employee["id"], "employee_name": employee["name"],
            "artifact_dir": artifact_dir.as_posix(), "task": task,
            "work_mode": mode, "review_scope": review_scope,
            "origin_scope": origin_scope, "request_id": request_id,
            "requirements": [r.__dict__ for r in validated],
            "acceptance_criteria": acceptance_criteria,
            "unconditional_pass": bool(employee.get("unconditional_pass")),
            "workdir_write": workdir_write,
        })
        pre_review_message = ""
        if mode == MODE_REVIEW_FIRST:
            pre_review_message = build_review_order(
                employee.get("review_skill") or "", artifact_dir, task,
                employee.get("review_criteria") or "", int(employee.get("score_threshold") or 90),
                int(employee.get("review_tool_rounds") or 0),
                phase=PHASE_PRE_REVIEW, review_scope=review_scope,
            )
            store.ensure_message_user(session_id, pre_review_message)

        state = AssignmentState(
            session_id=session_id, employee_id=employee["id"], employee_name=employee["name"],
            artifact_dir=artifact_dir, started_at=datetime.now(timezone.utc).isoformat(),
            interrupt=register_interrupt(session_id), origin_scope=origin_scope, request_id=request_id,
        )
        register_interrupt_hook(session_id, _kill_shells_hook(session_id))
        with _lock:
            _active.pop(reserved.session_id, None)
            _active[session_id] = state
        cfg = {k: (list(v) if isinstance(v, list) else v) for k, v in employee.items()}
        return {"state": state, "cfg": cfg, "task": task, "brief": brief,
                "system_extra": system_extra, "pre_review_message": pre_review_message,
                "requirements": validated, "acceptance_criteria": acceptance_criteria}
    except Exception:
        with _lock:
            _active.pop(reserved.session_id, None)
            if session_id:
                _active.pop(session_id, None)
        raise


def start_prepared_dispatch(prepared: dict) -> dict:
    """在调用方事件循环创建并登记后台 task，立即返回受理结果。"""
    state: AssignmentState = prepared["state"]
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError as e:
        with _lock:
            _active.pop(state.session_id, None)
        raise DispatchError("派活需要在事件循环上启动", "NO_LOOP", 500) from e
    task_obj = loop.create_task(_loop(
        state, prepared["cfg"], prepared["task"], prepared["brief"],
        prepared["system_extra"], prepared["pre_review_message"],
        requirements=prepared.get("requirements"),
        acceptance_criteria=prepared.get("acceptance_criteria") or "",
    ))
    if not try_register(state.session_id, task_obj):
        task_obj.cancel()
        with _lock:
            _active.pop(state.session_id, None)
        raise DispatchError("会话登记失败，请重试", "REGISTER_FAILED", 409)
    return {"session_id": state.session_id, "artifact_dir": state.artifact_dir.as_posix()}


def dispatch(employee: dict, task: str, *, origin_scope: str = "", request_id: str = "",
             requirements: Any = None, acceptance_criteria: str = "") -> dict:
    """兼容入口：同步预处理 + 当前事件循环启动。``requirements`` 必填（ADR-0133）；
    ``acceptance_criteria`` 可选（ADR-0134，编排者提、用户确认的本次验收标准）。"""
    return start_prepared_dispatch(
        prepare_dispatch(employee, task, origin_scope, request_id, requirements=requirements,
                         acceptance_criteria=acceptance_criteria),
    )


def mark_interrupted_on_startup() -> int:
    """启动时补记：库里有 start 无 end 的派活 → 追加 interrupted 结局。返回补记条数。"""
    from doclens.web_v2.deps import get_sessions_store

    store = get_sessions_store()
    n = 0
    try:
        for sid in store.sessions_with_open_event(KIND_START, KIND_END):
            start = store.get_events(sid, KIND_START)
            emp_id = None
            if start:
                try:
                    emp_id = json.loads(start[0].payload).get("employee_id")
                except (json.JSONDecodeError, TypeError):
                    pass
            store.append_event(sid, KIND_END, {"outcome": OUTCOME_INTERRUPTED, "score": None,
                                               "iterations": 0, "employee_id": emp_id})
            n += 1
    except Exception as e:  # noqa: BLE001
        logger.warning("mark interrupted assignments failed: %s", e)
    return n
