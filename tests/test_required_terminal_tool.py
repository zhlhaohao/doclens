"""结构化终值工具的强制交卷契约（数字员工 submit_review 使用）。"""
import asyncio
import copy
import json
from types import SimpleNamespace

from planify.core.llm.types import StreamEvent
from planify.streaming.runner import StreamingAgent
from planify.streaming.types import StreamingConfig


class Provider:
    def __init__(self, steps):
        self.steps = list(steps)
        self.calls = []
        self.tool_counts = []

    async def astream(self, *, messages, system, tools, max_tokens, tracer=None):
        self.calls.append(copy.deepcopy(messages))
        self.tool_counts.append([t.name for t in tools])
        step = self.steps.pop(0) if self.steps else {"text": ""}
        if "text" in step:
            if step["text"]:
                yield StreamEvent(type="content_block_start", block_index=0, block_type="text")
                yield StreamEvent(type="content_block_delta", block_index=0, text_delta=step["text"])
                yield StreamEvent(type="content_block_stop", block_index=0)
            yield StreamEvent(type="message_delta", stop_reason="end_turn")
            yield StreamEvent(type="message_stop")
            return
        for i, (name, inp) in enumerate(step.get("tools", [])):
            yield StreamEvent(type="content_block_start", block_index=i, block_type="tool_use",
                              tool_use_id=f"call-{len(self.calls)}-{i}", tool_name=name)
            yield StreamEvent(type="content_block_delta", block_index=i,
                              input_json_delta=json.dumps(inp))
            yield StreamEvent(type="content_block_stop", block_index=i)
        yield StreamEvent(type="message_delta", stop_reason="tool_use")
        yield StreamEvent(type="message_stop")


class Emitter:
    def __init__(self):
        self.done = []
        self.text = []

    async def emit_text(self, content, is_end=False):
        self.text.append(content)

    async def emit_tool_call(self, **kw):
        pass

    async def emit_tool_result(self, **kw):
        pass

    async def emit_notice(self, *a, **kw):
        pass

    async def emit_done(self, session_id, summary=None, reason=None):
        self.done.append(reason)

    async def emit_error(self, error, code=None):
        raise AssertionError(error)

    def get_full_text(self):
        return "".join(self.text)


def run(provider, tmp_path, *, force_rounds=None):
    submitted = []
    emitter = Emitter()
    tools = [
        {"name": "read_file", "description": "read", "input_schema": {"type": "object", "properties": {}}},
        {"name": "submit_review", "description": "submit", "input_schema": {
            "type": "object", "properties": {"score": {"type": "integer"}, "issues": {"type": "array"}},
            "required": ["score", "issues"],
        }},
    ]
    agent = StreamingAgent(
        client=provider, model="m", tools=tools,
        tool_handlers={"read_file": lambda **kw: "evidence", "submit_review": lambda **kw: submitted.append(kw) or "ok"},
        emitter=emitter,
        runtime=SimpleNamespace(config=SimpleNamespace(workdir=tmp_path, compact_transcript_dir=None,
                                                        assets_dir=tmp_path / "assets"),
                                replace_messages_in_place=lambda msgs: None),
        config=StreamingConfig(compact_threshold=10**9, poll_backoff_initial_s=0,
                               force_answer_rounds=force_rounds,
                               force_answer_keep_tools=("submit_review",),
                               required_terminal_tool="submit_review"),
    )
    history = []
    asyncio.run(agent.run_stream(history, "review", "s1"))
    return submitted, emitter, history


def test_plain_text_enters_submit_only_phase_and_finishes(tmp_path):
    p = Provider([{"text": "大概90分"}, {"tools": [("submit_review", {"score": 90, "issues": []})]}])
    submitted, emitter, history = run(p, tmp_path)
    assert submitted == [{"score": 90, "issues": []}]
    assert p.tool_counts == [["read_file", "submit_review"], ["submit_review"]]
    assert emitter.done == ["submitted"]
    assert any("required-submission" in str(m.get("content")) for m in history)


def test_empty_response_gets_one_correction_then_submits(tmp_path):
    p = Provider([{"text": ""}, {"text": ""}, {"tools": [("submit_review", {"score": 80, "issues": ["补证"]})]}])
    submitted, emitter, _ = run(p, tmp_path)
    assert submitted[0]["score"] == 80 and emitter.done == ["submitted"]
    assert p.tool_counts[-2:] == [["submit_review"], ["submit_review"]]


def test_investigation_limit_preserves_only_submission_tool(tmp_path):
    p = Provider([
        {"tools": [("read_file", {})]},
        {"tools": [("submit_review", {"score": 95, "issues": []})]},
    ])
    submitted, emitter, _ = run(p, tmp_path, force_rounds=1)
    assert submitted[0]["score"] == 95 and emitter.done == ["submitted"]
    assert p.tool_counts[-1] == ["submit_review"]


def test_submit_phase_text_correction_is_not_cut_off_by_force_limit(tmp_path):
    p = Provider([
        {"tools": [("read_file", {})]},
        {"text": "交卷阶段仍写文字"},
        {"tools": [("submit_review", {"score": 92, "issues": []})]},
    ])
    submitted, emitter, _ = run(p, tmp_path, force_rounds=1)
    assert submitted == [{"score": 92, "issues": []}] and emitter.done == ["submitted"]
    assert p.tool_counts == [["read_file", "submit_review"], ["submit_review"], ["submit_review"]]


def test_repeated_refusal_ends_as_protocol_failure_without_fabricating_score(tmp_path):
    p = Provider([{"text": "不提交"}, {"text": "仍不提交"}, {"text": ""}])
    submitted, emitter, _ = run(p, tmp_path)
    assert submitted == [] and emitter.done == ["submission_failed"]
    assert len(p.calls) == 3
