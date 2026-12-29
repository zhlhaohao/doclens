"""数字员工回合执行器：封装工作/评审回合的公共参数、度量封顶、预算与留档累计。

（自 employee_runner 拆分）
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Optional

from doclens.web_v2 import employee_requirements as reqs
from doclens.web_v2.employee_common import (
    DELIVERY_TOOL_SCHEMA,
    KIND_DELIVERY,
    MODE_WORK_FIRST,
    PHASE_PRE_REVIEW,
    PHASE_REVIEW,
    ReviewResult,
)
from doclens.web_v2.employee_llm import employee_fallback, run_turn
from doclens.web_v2.employee_prompts import (
    REVIEW_TOOL_SCHEMA,
    build_review_order,
    sum_usage,
    turn_record,
    validate_delivery_declaration,
)

logger = logging.getLogger(__name__)


class SubmitDeliveryCatcher:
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


class SubmitReviewCatcher:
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

class TurnRunner:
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
        resolver, base_label = employee_fallback(self.work_preset, self.thinking_depth)
        outcome, emitter = await run_turn(
            self.store, self.session_id, message, runtime=self.runtime, workdir=self.workdir,
            provider=self.provider, model=self.model,
            tools=self.tools + [DELIVERY_TOOL_SCHEMA],
            handlers={**self.handlers, "submit_deliverables": SubmitDeliveryCatcher(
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
        self.turn_log.append(turn_record(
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
        catcher = SubmitReviewCatcher()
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
        resolver, base_label = employee_fallback(self.review_preset, self.thinking_depth)
        outcome, emitter = await run_turn(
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
            submit_outcome, submit_emitter = await run_turn(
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
            r = review_result_from_input(catcher.result, self.threshold)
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
        self.turn_log.append(turn_record(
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


def review_result_from_input(inp: dict, threshold: int) -> ReviewResult:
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
