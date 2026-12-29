"""数字员工公共常量、结果/状态数据模型与进行中派活注册表（自 employee_runner 拆分）。"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from doclens.web_v2.chat_interrupt import request_stop
from doclens.web_v2.chat_runner import get_task

logger = logging.getLogger(__name__)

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

SHELL_TOOLS: frozenset[str] = frozenset({"bash", "powershell"})

INJECTED_TOOLS: frozenset[str] = frozenset()

KB_TOOL_NAMES: frozenset[str] = frozenset({"search_kb", "read_document", "file_info", "kb_grep"})

#: 宿主内置工具名（技能正文引用校验用）：只收这些名字，避免把技能里的
#: 普通英文单词（search / read / write）误判为工具引用。
KNOWN_BUILTIN_TOOLS: frozenset[str] = frozenset({
    "read_file", "write_file", "edit_file", "grep", "glob",
    "bash", "powershell", "load_skill", "inspect_image",
    *KB_TOOL_NAMES,
})

SCRATCH_SUBDIR = "tmp"

#: 流水线形态的产物根（相对知识库工作目录）：``员工产物/<会话id前6位>/<员工名>/<request_id>/``。
#: 与各员工 ``artifact_root``（``员工产物/<员工>/``）同在 ``员工产物/`` 下；单次派活形态不受影响。
PIPELINE_ARTIFACT_ROOT = "员工产物"

PIPELINE_SESSION_DIR_LEN = 6

#: 产物目录内的任务原文文件名（目录名是哈希，语义在这份文件里）
TASK_NOTE = "_task.md"

HASH_LEN = 6

ARXIV_DOWNLOAD_TOOLS: frozenset[str] = frozenset({
    "mcp__arxiv__download", "mcp__arxiv__download_pdf", "mcp__arxiv__download_many",
})
#: 产物目录下放下载论文的子目录名
ARXIV_PAPERS_SUBDIR = "论文"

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


def kill_shells_hook(session_id: str):
    def _hook():
        try:
            from planify.tools.basic import kill_session_shell_procs

            kill_session_shell_procs(session_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("kill session shell procs failed for %s: %s", session_id, e)
    return _hook
