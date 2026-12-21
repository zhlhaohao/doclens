# -*- coding: utf-8 -*-
"""GUI 工具表显式降级（2026-11-17 决策 B）回归。

团队协作/协议工具在回合制宿主无生态位（详见 agent_integration.GUI_FILTERED_TOOLS
注释）；本测试锁定两层不变量：
1. 过滤清单本身完整（legacy ask + 团队 5 + 协议 3）；
2. _stage_tools 的过滤逻辑确实按清单执行——用最小桩装配验证工具表/处理器
   双侧同步剔除，防「只滤 tools 不滤 handlers」的半过滤回归。
"""
import pytest

from doclens import agent_integration as ai


class TestGuiFilteredTools:
    def test_filter_set_is_complete(self):
        """清单锁定：新增/删除工具名必须显式改这里（有意决策，非意外漂移）。"""
        assert ai.GUI_FILTERED_TOOLS == frozenset({
            "ask_user", "user_confirm",
            "spawn_teammate", "list_teammates", "send_message",
            "read_inbox", "broadcast",
            "shutdown_request", "plan_approval", "idle",
        })

    def test_stage_tools_filters_definitions_and_handlers(self, monkeypatch, tmp_path):
        """_stage_tools 产出的 tools/handlers 双侧均不含过滤清单成员。"""
        from planify.tools.team_tools import get_team_tools_definitions

        fake_defs = (
            get_team_tools_definitions(["message"])
            + [{"name": n, "input_schema": {}} for n in ("ask_user", "bash", "read_file")]
        )
        fake_handlers = {t["name"]: lambda **kw: "ok" for t in fake_defs}

        captured = {}

        def fake_build_tool_registry(**kwargs):
            captured.update(kwargs)
            return fake_defs, fake_handlers

        monkeypatch.setattr(ai, "build_tool_registry", fake_build_tool_registry)

        agent = ai.CortexAgent.__new__(ai.CortexAgent)
        agent.workdir = tmp_path

        class _Asm:
            todo_mgr = None
            task_mgr = None
            bg_mgr = None
            bus = None
            team = None
            skills = None
            skill_state = None
            run_subagent = None
            config = {}
            client = None
            dirs = {"transcripts": tmp_path}
            max_tokens = 8000
            tools = None
            tool_handlers = None

        asm = _Asm()
        agent._stage_tools(asm)

        names = {t["name"] for t in asm.tools}
        assert names & ai.GUI_FILTERED_TOOLS == set(), "过滤清单成员泄漏进 GUI 工具表"
        assert set(asm.tool_handlers) & ai.GUI_FILTERED_TOOLS == set(), \
            "处理器侧未同步过滤（半过滤 = 工具不可见但调用面残留）"
        # 未被过滤的工具原样保留
        assert {"bash", "read_file"} <= names


class TestInspectImageVisionConfigHotReload:
    """inspect_image 全局注册（2026-12-21，ADR-0073 二次修订）+ 视觉预设热切换。

    回归起因：handler 闭包捕获装配期的 ``asm.kb_config`` 快照，设置页激活新视觉
    预设后 ``apply_config`` 只更新对话 provider，inspect_image 仍打启动时的视觉
    端点（真机：激活 MiniMax 后请求仍发往 GLM 并 429）。
    """

    def _minimal_agent(self, tmp_path):
        agent = ai.CortexAgent.__new__(ai.CortexAgent)
        agent.workdir = tmp_path
        agent.runtime = None
        agent._vision_config = None
        return agent

    @staticmethod
    def _cfg(model):
        from types import SimpleNamespace
        return SimpleNamespace(
            vision_api_key="k", vision_base_url="u", vision_model=model,
            vision_protocol="anthropic",
            planify_protocol="", planify_api_key="k", planify_model_id=model,
            planify_base_url="u", planify_context_window=None,
            planify_max_tokens=None, planify_max_tool_rounds=None,
            planify_thinking_depth=None,
        )

    def test_apply_config_without_runtime_still_swaps_vision_config(self, tmp_path):
        """runtime 未装配（早退路径）也要替换——vision 通道不依赖 runtime。"""
        agent = self._minimal_agent(tmp_path)
        new = self._cfg("m-new")
        agent.apply_config(new)
        assert agent._vision_config is new

    def test_apply_config_with_runtime_swaps_vision_config(self, tmp_path):
        agent = self._minimal_agent(tmp_path)
        old, new = self._cfg("m-old"), self._cfg("m-new")
        agent._vision_config = old

        class _RT:
            def update_llm_config(self, **kw):
                self.kw = kw

        agent.runtime = _RT()
        agent.apply_config(new)
        assert agent._vision_config is new
        assert agent.runtime.kw["model_id"] == "m-new", "对话 provider 热更新形态不变"

    def test_inspect_image_handler_reads_live_vision_config(self, tmp_path, monkeypatch):
        """阶段 5 注册的 handler 必须现读 _vision_config，不是装配期快照。"""
        from doclens import vision_client as vc
        from doclens import vision_tools as vt

        agent = self._minimal_agent(tmp_path)
        agent._vision_config = self._cfg("m-old")
        seen = {}

        def fake_call_vision(b64, media, prompt, config, *, max_tokens=None):
            seen["model"] = config.vision_model
            return "ok"

        monkeypatch.setattr(vc, "call_vision", fake_call_vision)
        monkeypatch.setattr(vc, "encode_image", lambda p: ("b64", "image/png"))
        (tmp_path / "a.png").write_bytes(bytes([0x89]) + b"PNG" + bytes([13, 10, 26, 10]))

        def _inspect_image(**kw):
            return vt.handle_inspect_image(agent.workdir, agent._vision_config, **kw)

        assert "【视觉模型" in _inspect_image(path="a.png", question="q")
        assert seen["model"] == "m-old"
        agent.apply_config(self._cfg("m-new"))
        assert "【视觉模型" in _inspect_image(path="a.png", question="q")
        assert seen["model"] == "m-new", "热切换后 handler 仍用旧视觉模型"
