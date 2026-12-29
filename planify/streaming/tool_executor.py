"""工具执行与外部访问门禁 Mixin（自 StreamingAgent 拆分）。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..skills.access_state import get_current_session_id
from ..tools.guard import (
    ACTION_CONFIRM,
    GUARD_TIMEOUT_SECONDS,
    classify_tool_call,
    denied_message,
    make_guard_question,
    parse_grant_response,
    record_grant,
)
from .runner_helpers import _PARALLEL_SAFE_TOOLS


class ToolExecutionMixin:
    """执行 assistant 消息中的 tool_use 调用（并发 task/只读、门禁确认、结果回填）。"""

    async def _execute_tools(
        self, messages: List[Dict]
    ) -> Optional[List[Tuple[str, dict, str]]]:
        """
        执行待处理的工具调用。

        Args:
            messages: 消息历史

        Returns:
            本轮调用明细 [(工具名, input, 输出文本), ...]——供主循环做
            轮次预算判定（纯轮询识别 / 同参签名）；无工具调用时 None。
        """
        # 获取最后一条助手消息中的工具调用
        if not messages or messages[-1].get("role") != "assistant":
            return None

        assistant_content = messages[-1].get("content", [])
        results = []
        round_calls: List[Tuple[str, dict, str]] = []
        used_todo = False

        # 先解析本轮全部工具调用（保持块顺序）
        pending: List[tuple] = []  # (tool_use_id, name, input_data)
        for block in assistant_content:
            if not isinstance(block, dict):
                # 可能是 Pydantic 模型或其他类型
                if hasattr(block, "type") and block.type == "tool_use":
                    pending.append((
                        block.id, block.name,
                        block.input if hasattr(block, "input") else {},
                    ))
                continue
            elif block.get("type") != "tool_use":
                continue
            else:
                pending.append((
                    block.get("id", ""),
                    block.get("name", ""),
                    block.get("input", {}),
                ))

        async def _run_handler(name: str, input_data: dict):
            handler = self.tool_handlers.get(name)
            if not handler:
                return f"Unknown tool: {name}"
            try:
                # 检查是否是异步处理器
                if asyncio.iscoroutinefunction(handler):
                    return await handler(**input_data)
                # 同步处理器在线程池中执行
                # 使用 asyncio.to_thread 以传播 contextvars.ContextVar
                # （门禁依赖 get_current_session_id()，默认 ThreadPoolExecutor
                # 不会跨线程复制上下文，会导致门禁静默失效）
                return await asyncio.to_thread(handler, **input_data)
            except KeyError as e:
                # 参数缺失（模型少参/参数名漂移，2026-11-01 P2）：
                # KeyError 的 str() 只有裸键名（"Error: 'path'"），模型无从
                # 自愈。转成可行动提示（哪个参数、现有键清单）。
                missing = e.args[0] if e.args else "?"
                self.logger.warning(
                    "[StreamingAgent] 工具 %s 缺参数 %s（实得键: %s）",
                    name, missing, sorted(input_data.keys()),
                )
                return (
                    f"Error: 参数缺失——工具 {name} 需要参数 "
                    f"{missing!r}（本次调用只提供了 {sorted(input_data.keys())}）。"
                    "请按工具 schema 补全参数后重试。"
                )
            except Exception as e:
                self.logger.exception(f"[StreamingAgent] 工具执行异常: {name}")
                return f"Error: {e}"

        # ---- 外部访问门禁（ADR-0021）：confirm 判定走交互确认 ----
        # deny/allow/未授权-无渠道等场景由各 handler 内的判定兜底（注册层
        # 包装），此处只负责「有渠道时把 confirm 变成用户决策」。

        def _guard_workdir() -> Path:
            if self.runtime:
                return Path(self.runtime.config.workdir)
            if self.config:
                return Path(getattr(self.config, "workdir", "."))
            return Path(".")

        async def _guard_confirm(verdict) -> bool:
            """经 emitter/waiter 弹门禁确认；通过则记账。

            无 emit_ask_questions 渠道、超时、中断、未选允许——一律
            False（fail-closed，与子代理无渠道行为对齐）。
            """
            emit_questions = getattr(self.emitter, "emit_ask_questions", None)
            if emit_questions is None or self.waiter is None:
                self.logger.warning(
                    "[StreamingAgent] 门禁确认无交互渠道（emitter 未实现 "
                    "emit_ask_questions），fail-closed 拒绝: %s", verdict.tool
                )
                return False
            request_id = f"guard_{uuid.uuid4().hex[:8]}"
            sid = get_current_session_id()
            await self.waiter.create_request(request_id, session_id=sid)
            await emit_questions(
                request_id=request_id, questions=[make_guard_question(verdict)]
            )
            self.logger.info(
                "[StreamingAgent] 门禁确认等待用户响应: %s (%s, %s)",
                request_id, verdict.tool, verdict.mode,
            )
            try:
                response = await self.waiter.wait_for_response(
                    request_id, timeout=GUARD_TIMEOUT_SECONDS
                )
            except TimeoutError:
                self.logger.warning("[StreamingAgent] 门禁确认超时: %s", request_id)
                return False
            except Exception as e:  # noqa: BLE001
                self.logger.exception("[StreamingAgent] 门禁确认异常: %s", e)
                return False
            if response.get("interrupted"):
                self.logger.info("[StreamingAgent] 门禁确认被中断: %s", request_id)
                return False
            if parse_grant_response(response):
                record_grant(sid, list(verdict.targets), verdict.mode)
                self.logger.info(
                    "[StreamingAgent] 门禁确认通过: %s -> %s",
                    request_id, [str(t) for t in verdict.targets],
                )
                return True
            self.logger.info("[StreamingAgent] 门禁确认被拒绝: %s", request_id)
            return False

        async def _run_guarded(name: str, input_data: dict):
            workdir = _guard_workdir()
            verdict = classify_tool_call(name, input_data, workdir)
            if verdict.action == ACTION_CONFIRM:
                if not await _guard_confirm(verdict):
                    return denied_message(verdict)
            return await _run_handler(name, input_data)

        # task（子代理）并发：一轮消息中 ≥2 个 task 调用时 gather 并发执行
        # （summarize-files 等技能按文件并发派子代理）；其余工具保持顺序执行
        # （TodoWrite / ask_user_question 等依赖顺序与阻塞语义）。
        precomputed: Dict[str, Any] = {}
        task_calls = [p for p in pending if p[1] == "task"]
        if len(task_calls) >= 2:
            self.logger.info(f"[StreamingAgent] 并发执行 {len(task_calls)} 个 task 子代理")
            outputs = await asyncio.gather(
                *[_run_handler(name, inp) for _tid, name, inp in task_calls]
            )
            for (tid, _name, _inp), out in zip(task_calls, outputs):
                precomputed[tid] = out

        # 只读检索工具并发（2026-10-27）：一轮 ≥2 个只读检索调用时 gather。
        # 安全性：全部无副作用（KB 读 / 文件读 / glob），无顺序依赖；KB 侧
        # SQLite 读-读在 RLock 粗锁下天然串行化（AP-3），并发不会产生交错
        # 事务；纯 CPU 段（scoring）在 to_thread 线程池重叠执行，GIL 间隙
        # + I/O 等待重叠即收益来源。写工具 / 交互工具 / bash 一律不进此集。
        parallel_safe_tools = _PARALLEL_SAFE_TOOLS | (self.config.parallel_safe_tools or frozenset())
        read_only_calls = [
            p for p in pending
            if p[1] in parallel_safe_tools and p[0] not in precomputed
        ]
        if len(read_only_calls) >= 2:
            self.logger.info(
                f"[StreamingAgent] 并发执行 {len(read_only_calls)} 个只读检索调用"
            )
            outputs = await asyncio.gather(
                *[_run_handler(name, inp) for _tid, name, inp in read_only_calls]
            )
            for (tid, _name, _inp), out in zip(read_only_calls, outputs):
                precomputed[tid] = out

        for tool_use_id, name, input_data in pending:
            # task 已在上方 gather 并发完成（precomputed）——此处只补发结果
            # 事件，不再打「执行工具」日志（否则并发完成后又逐条串行打日志，
            # 误导排查：2026-10-03 实测 21 个 task 并发收齐后连打 21 行）。
            if tool_use_id not in precomputed:
                self.logger.info(f"[StreamingAgent] 执行工具: {name}")

            if tool_use_id in precomputed:
                output = precomputed[tool_use_id]
            else:
                output = await _run_guarded(name, input_data)

            # 不截断：LLM 上下文与前端 SSE 都需要工具的完整输出
            output_str = str(output)

            round_calls.append((name, input_data, output_str))

            # 发射工具结果事件
            is_error = output_str.startswith("Error:")
            await self.emitter.emit_tool_result(
                tool_use_id=tool_use_id,
                name=name,
                output=output_str,
                is_error=is_error,
            )

            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": output_str,
                    # is_error 与 web 端 DB 回放块（sessions_store.get_chat_history）
                    # 同形同序：跨轮请求逐字节一致，prompt 前缀缓存不被回放差异打断
                    "is_error": is_error,
                }
            )

            if name == "TodoWrite":
                used_todo = True

        # === Todo 提醒 ===
        if self.todo_mgr:
            # 这里简化处理，不追踪 rounds_without_todo
            pass

        # 添加工具结果到消息历史
        if results:
            messages.append({"role": "user", "content": results})
        return round_calls or None
