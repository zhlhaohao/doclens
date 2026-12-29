"""数字员工纯函数层：产物目录/留档、系统与任务提示词、评审/返工指令、度量渲染。

全部为纯函数或失败不抛的留档写入，无模型调用（自 employee_runner 拆分）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from doclens.web_v2 import employee_requirements as reqs
from doclens.web_v2.employee_common import (
    FIX_TAG,
    HASH_LEN,
    MODE_REVIEW_FIRST,
    MODE_WORK_FIRST,
    PHASE_PRE_REVIEW,
    PHASE_REVIEW,
    PIPELINE_ARTIFACT_ROOT,
    PIPELINE_SESSION_DIR_LEN,
    PRE_REVIEW_TAG,
    REWORK_TAG,
    SCRATCH_SUBDIR,
    TASK_NOTE,
    ReviewResult,
)

logger = logging.getLogger(__name__)


_SLUG_MAX = 40

ASSIGNMENT_RECORD_FILENAME = "assignment_record.json"

def turn_record(kind: str, index: int, emitter, tokens: int, *,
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


def aggregate_turn_log(turn_log: list[dict]) -> dict:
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


def request_id_segment(request_id: str) -> Optional[str]:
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
        leaf = request_id_segment(request_id) or f"{now.strftime('%Y%m%d')}-{task_hash(task)}"
        base = workdir / PIPELINE_ARTIFACT_ROOT / sid[-PIPELINE_SESSION_DIR_LEN:] / name_seg / leaf
    else:
        root = Path(artifact_root)
        root = root if root.is_absolute() else workdir / root
        base = root / f"{now.strftime('%Y%m%d')}-{task_hash(task)}"
    candidate, n = base, 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{n}")
        n += 1
    return candidate


def task_hash(task: str) -> str:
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
