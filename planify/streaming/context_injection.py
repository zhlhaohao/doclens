"""头部/尾部上下文与提示词注入 Mixin（自 StreamingAgent 拆分）。"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List

from ..core.logging_config import data_dirname
from .runner_helpers import CONTEXT_MARKER, DIAGRAM_GUIDANCE, find_named_file, _refresh_or_insert_context


class ContextInjectionMixin:
    """技能清单 / AGENTS.md / 临时文件 / 画图指引与已加载 skill body 注入。"""

    def get_system_prompt(self) -> str:
        """
        获取系统提示词。

        Returns:
            系统提示词字符串
        """
        workdir = "."
        if self.runtime:
            workdir = str(self.runtime.config.workdir)
        elif self.config:
            workdir = getattr(self.config, "workdir", ".")

        # logger.info("System prompt start generate:\n")

        prompt = self._prompt_builder.get(
            workdir,
            agent_type="streaming",
            extra_prompt=self._system_prompt_extra,
            variant=self.base_prompt,
        )
        # logger.info(f"System prompt:\n{prompt}")
        return prompt

    def _inject_head_context(self, messages: List[Dict], session_id: str) -> None:
        """重建/刷新头部 skill-context 消息对（可重入）。

        每轮 run_stream 开头调用；auto compact 把历史整体替换后也重新
        调用（压缩吃掉头部注入，本轮后续循环需要 KB 指导在场）。
        内容三部分（均稳定部分）：skills 描述清单 + 全局 AGENTS.md + 临时文件
        工作区指引——已加载 skill body 不放这里（见
        _inject_loaded_skill_bodies）。
        """
        context_parts: List[str] = []

        # 精简变体（无人值守工作代理）：不注 AGENTS.md（交互式对话助手的用户
        # 上下文）；技能清单仍注入——技能按需加载，清单是代理感知可用技能的
        # 唯一渠道（清单内容由宿主的 skills_loader 决定，宿主可按白名单过滤）。
        minimal = self.base_prompt == "minimal"

        # 1. skills descriptions（稳定：仅安装/卸载技能时变化；含技能根目录事实，
        #    恒非空——空清单也注入目录，防对话安装时装错地方）
        if self.skills:
            desc_text = self.skills.descriptions()
            if desc_text:
                context_parts.append(
                    "<system-reminder>\n"
                    "The following skills are available for use with the Skill tool:\n\n"
                    f"{desc_text}\n"
                    "</system-reminder>"
                )

        # 2. 全局 AGENTS.md 内容（精简变体跳过：无人值守代理不需要用户级对话上下文）
        # 只读家目录 ~/.{数据目录}/AGENTS.md（跨知识库通用的用户级指导）；
        # 不读 {workdir}/.{数据目录}/ 下的同名文件——知识库级指导走宿主注入的
        # CLAUDE.md/AGENTS.md（见 doclens.agent_prompt.kb_root_guidance）。
        agents_md_content = ""
        if minimal:
            pass
        elif self.runtime and self.runtime.config.assets_dir:
            # 框架 legacy REPL 装配（RuntimeManager）显式指定 assets 目录时，
            # 只读该目录下的 AGENTS.md（doclens 官方装配根不传 assets_dir，不走此支）
            agents_md_path = find_named_file(self.runtime.config.assets_dir, "AGENTS.md")
            if agents_md_path is not None:
                agents_md_content = agents_md_path.read_text(encoding="utf-8")
        else:
            global_agents_md = find_named_file(Path.home() / data_dirname(), "AGENTS.md")
            if global_agents_md is not None:
                agents_md_content = global_agents_md.read_text(encoding="utf-8")

        if agents_md_content:
            context_parts.append(
                "<system-reminder>\n"
                "As you answer the user's questions, you can use the following context:\n"
                f"{agents_md_content}\n"
                "</system-reminder>"
            )

        # 3. 临时文件工作区指引（仅 prompt 软引导，工具层不做硬重定向）：
        # 临时脚本写到 <数据目录>/tmp/<session_id>/（或宿主指定的 scratch_dir），
        # 该目录由宿主应用负责从索引/监控中排除并定期清理。
        if session_id:
            context_parts.append(self._scratch_files_guidance(session_id))
            # 画图指引（2026-12-07）：交互式对话默认变体才注；minimal（无人值守
            # 工作代理）有自己的出图规则，不叠加。
            if not minimal:
                context_parts.append(DIAGRAM_GUIDANCE)

        if context_parts:
            combined = "\n\n".join(context_parts)
            if CONTEXT_MARKER not in combined:
                # 保证 marker 存在：否则 _refresh_or_insert_context 找不到旧消息，
                # 会每轮重复 insert 导致历史无限增长
                combined = f"{CONTEXT_MARKER}:\n\n(no skills)\n\n" + combined
            _refresh_or_insert_context(messages, CONTEXT_MARKER, combined)

    def _scratch_files_guidance(self, session_id: str) -> str:
        """临时文件指引段（仅 prompt 软引导，工具层不做硬重定向）。

        宿主指定 ``scratch_dir`` 时指向该目录（供工作代理把临时文件约束在
        可写范围内）；否则用默认的 ``<数据目录>/tmp/<session_id>/``。
        """
        if self.scratch_dir:
            tmp_rel = f"{self.scratch_dir}/{session_id}"
        else:
            tmp_rel = f"{data_dirname()}/tmp/{session_id}"
        return (
            "<system-reminder>\n"
            "# Temporary Files\n\n"
            f"为完成任务而临时生成并运行的代码/脚本文件，必须写入 `{tmp_rel}/` 目录"
            "（相对工作目录，不存在时用 write_file 直接写入即可，父目录会自动创建），"
            "并在该目录内运行；禁止把临时脚本写到知识库根目录或其他文档目录；"
            "运行产生的中间输出（日志、临时数据等）也放在该目录。\n"
            "只有用户明确要求保存的成果文件（文档、报告等）才可写入知识库的正常位置。\n"
            "</system-reminder>"
        )

    def _inject_loaded_skill_bodies(self, messages: List[Dict], session_id: str) -> None:
        """已加载 skill body → 尾部消息对注入（可重入）。

        每轮 run_stream 开头调用；auto compact 替换历史后也重新调用
        （压缩吃掉已注入的 skill body）。按 <loaded-skill name="...">
        marker 去重：web 层每轮从 DB 重建历史（不含注入消息），故每轮
        重注；若调用方复用返回的历史（含注入消息），marker 已在则跳过。
        """
        if self.skills and session_id and self.runtime:
            skill_state = getattr(self.runtime, "skill_access_state", None)
            if skill_state is not None:
                for name in sorted(skill_state.loaded_names(session_id)):
                    skill_marker = f'<loaded-skill name="{name}">'
                    already = any(
                        m.get("role") == "user"
                        and isinstance(m.get("content"), str)
                        and skill_marker in m["content"]
                        for m in messages
                    )
                    if already:
                        continue
                    body = self.skills.load(name)
                    if body and not body.startswith("Error:"):
                        messages.append({
                            "role": "user",
                            "content": (
                                "<system-reminder>\n"
                                f"{skill_marker}\n{body}\n</loaded-skill>\n"
                                "</system-reminder>"
                            ),
                        })
                        messages.append({"role": "assistant", "content": "Noted."})

    def _append_injection_ack(self, messages: List[Dict], text: str) -> None:
        """注入 user 通知后补合成 assistant 回执（仅 config.injection_ack 开启）。

        默认关闭（见 StreamingConfig.injection_ack）：合成回执会让请求以
        assistant 结尾，thinking 模式端点（DeepSeek / GLM 等）按 prefill 处理
        并要求回传该轮 thinking 块，而本框架有意丢弃 thinking 块 → 400。
        关闭时历史中可能出现连续 user 消息，Messages API 合并同角色消息，
        语义等价。
        """
        if self.config.injection_ack:
            messages.append({"role": "assistant", "content": text})
