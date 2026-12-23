"""Anthropic 原生 Provider。

包装 anthropic SDK，事件/响应直通归一化。
同步 chat/stream 与异步 achat/astream 共享全部转换逻辑；async 客户端
惰性初始化（同步-only 调用方零开销）。
"""
from __future__ import annotations

import json
import sys
import uuid
from typing import TYPE_CHECKING, Any, AsyncIterator, Iterator, Optional

from anthropic import Anthropic, AsyncAnthropic

from .stream_close import close_sdk_stream_iterator
from .timeouts import build_httpx_timeout
from .provider_context import mark_provider_error
from .upstream_errors import detect_provider
from .zcode_identity import (
    is_glm_family,
    is_zcode_endpoint,
    resolve_zcode_app_version,
    resolve_zcode_source_title,
    zcode_request_headers,
    zcode_sdk_header_omissions,
)
from .types import (
    LLMResponse,
    StreamEvent,
    TextBlock,
    Tool,
    ToolResultBlock,
    ToolUseBlock,
    MAX_OUTPUT_TOKENS_CEILING,
    THINKING_BUDGET_TOKENS,
    normalize_thinking_depth,
)

if TYPE_CHECKING:
    from .trace import LLMTracer


def _final_snapshot(stream: Any) -> Any:
    """取 SDK 已累积的最终消息快照（不推进迭代器）。"""
    try:
        return stream.current_message_snapshot
    except Exception:  # noqa: BLE001 —— 快照未就绪（无 message_start）
        return None


def _sdk_httpx() -> Any:
    """SDK 内部使用的 httpx 模块。

    anthropic SDK ≥1.4 已迁移到 httpx2（传入旧 httpx.Client 会被拒绝），
    旧版仍用 httpx——探测 SDK 自身 import 的模块，两代 SDK 兼容。
    """
    sdk = sys.modules.get("anthropic._base_client")
    if sdk is not None and getattr(sdk, "httpx", None) is not None:
        return sdk.httpx  # 旧 SDK：`import httpx` 留在模块属性上
    try:
        import httpx2

        return httpx2
    except ImportError:
        import httpx

        return httpx


class AnthropicProvider:
    """LLMProvider 的 Anthropic 实现。"""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str | None,
        model: str,
        thinking_depth: str = "auto",
    ) -> None:
        # 禁用 SSL 验证以适配自签名证书环境（与旧 init_anthropic_client 一致）
        # 显式超时：SDK 默认 read=600s 且为「字节间隔」，端点静默挂起时整轮
        # 对话会被单个 LLM 调用钉死（见 timeouts.py 模块注释）
        httpx = _sdk_httpx()
        http_client = httpx.Client(
            verify=False, timeout=build_httpx_timeout(httpx) or httpx.USE_CLIENT_DEFAULT
        )
        kwargs: dict[str, Any] = {"api_key": api_key, "http_client": http_client}
        if base_url:
            kwargs["base_url"] = base_url
        # ZCode 身份：GLM 家族 + 智谱端点时伪装成官方客户端（见 zcode_identity）。
        # 静态头进 default_headers（SDK 每请求自动带），每请求变的
        # X-Query-Id / X-Request-Id / X-ZCode-Trace-Id 在 _request_kwargs 里补。
        self._zcode_headers: dict[str, Any] = {}
        if is_zcode_endpoint(base_url) and is_glm_family(model):
            self._zcode_headers = {
                **zcode_request_headers(
                    resolve_zcode_app_version(), resolve_zcode_source_title(),
                    session_id=str(uuid.uuid4()),
                ),
                **zcode_sdk_header_omissions(),
            }
            kwargs["default_headers"] = dict(self._zcode_headers)
        self._client = Anthropic(**kwargs)
        self._aclient: AsyncAnthropic | None = None
        self.model = model
        self.base_url = base_url
        self.api_key = api_key
        self.thinking_depth = normalize_thinking_depth(thinking_depth)

    def _provider(self) -> str:
        """当前端点对应的 provider（供错误分类分表，见 upstream_errors）。"""
        return detect_provider(self.base_url, self.model)

    def _ensure_async_client(self) -> AsyncAnthropic:
        """惰性创建 async 客户端（参数与同步版一致，连接池独立）。"""
        if self._aclient is None:
            httpx = _sdk_httpx()
            http_client = httpx.AsyncClient(
                verify=False,
                timeout=build_httpx_timeout(httpx) or httpx.USE_CLIENT_DEFAULT,
            )
            kwargs: dict[str, Any] = {"api_key": self.api_key, "http_client": http_client}
            if self.base_url:
                kwargs["base_url"] = self.base_url
            if getattr(self, "_zcode_headers", None):
                kwargs["default_headers"] = dict(self._zcode_headers)
            self._aclient = AsyncAnthropic(**kwargs)
        return self._aclient

    def _request_kwargs(
        self,
        messages: list[dict],
        system: str,
        tools: list[Tool],
        max_tokens: int,
        server_tools: Optional[list] = None,
        thinking_depth: Optional[str] = None,
    ) -> dict[str, Any]:
        """chat/stream/achat/astream 共用的请求参数（含 prompt caching 断点）。

        server_tools：Anthropic 服务端工具（如 web_search_20250305）原始 dict
        列表，原样附在客户端工具之后——不做 Tool dataclass 转换（那会剥掉
        type/max_uses 等服务端专属字段）。
        """
        kwargs: dict[str, Any] = {
            "model": self.model,
            "system": self._system_blocks(system),
            "messages": self._mark_cache_tail(messages),
            "tools": self._tools_with_cache_breakpoint(tools, server_tools),
        }
        # 思考深度（auto = 不发参）。off → disabled；低/中/高双发
        # thinking{enabled, budget} + output_config{effort}——真 Anthropic 吃
        # budget（精确），DeepSeek/MiniMax 忽略 budget 只认 effort（双发各方
        # 各取所需）。思考 token 计在 max_tokens 内：budget 叠加其上，
        # 可见输出不缩水。output_config 为 anthropic SDK ≥1.15 的较新参数，
        # 用 plain dict 传入（SDK TypedDict 接受 dict）。
        # thinking_depth 参数 = 每调用级覆盖（None = 用构造档位）
        depth = normalize_thinking_depth(
            self.thinking_depth if thinking_depth is None else thinking_depth
        )
        if depth == "off":
            kwargs["thinking"] = {"type": "disabled"}
            kwargs["max_tokens"] = max_tokens
        elif depth in THINKING_BUDGET_TOKENS:
            budget = THINKING_BUDGET_TOKENS[depth]
            kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget}
            kwargs["output_config"] = {"effort": depth}
            # budget 叠加进 max_tokens（可见输出不缩水），但钳到公共上限：
            # GLM /anthropic 等端点硬限 max_tokens ≤ 131072，叠加后超限直接
            # 400 code 1210（max_tokens参数非法：限制数值范围[1,131072]）——
            # 钳制后预算挤占可见输出，请求不再被拒。
            kwargs["max_tokens"] = min(max_tokens + budget, MAX_OUTPUT_TOKENS_CEILING)
        else:
            kwargs["max_tokens"] = max_tokens
        # ZCode 身份：每请求刷新 X-Query-Id / X-Request-Id / X-ZCode-Trace-Id
        # （覆盖 default_headers 里的同名旧值；X-Session-Id 保持会话级持久）。
        # getattr：测试里 object.__new__ 跳过 __init__ 构造的实例无此属性。
        if getattr(self, "_zcode_headers", None):
            kwargs["extra_headers"] = {
                "X-Query-Id": str(uuid.uuid4()),
                "X-Request-Id": str(uuid.uuid4()),
                "X-ZCode-Trace-Id": str(uuid.uuid4()),
            }
        return kwargs

    def chat(
        self,
        messages: list[dict],
        system: str,
        tools: list[Tool],
        max_tokens: int = 8000,
        tracer: Optional["LLMTracer"] = None,
        server_tools: Optional[list] = None,
        thinking_depth: Optional[str] = None,
    ) -> LLMResponse:
        """单次非流式调用。

        大 max_tokens 兜底：anthropic SDK 对预估耗时 >10 分钟的非流式请求
        在客户端直接抛 ValueError("Streaming is required ...")，请求根本
        没发出去。此时降级为流式聚合，对外仍表现为一次性返回。
        """
        kwargs = self._request_kwargs(messages, system, tools, max_tokens, server_tools, thinking_depth=thinking_depth)
        turn = tracer.trace_request(kwargs) if tracer else None
        try:
            try:
                response = self._client.messages.create(**kwargs)
            except ValueError as e:
                if "Streaming is required" not in str(e):
                    raise
                with self._client.messages.stream(**kwargs) as stream:
                    response = stream.get_final_message()
        except Exception as e:
            mark_provider_error(e, self._provider())
            if tracer:
                tracer.trace_error(turn, e)
            raise
        if tracer:
            tracer.trace_response(turn, response)
        return self._response_to_llm(response)

    def stream(
        self,
        messages: list[dict],
        system: str,
        tools: list[Tool],
        max_tokens: int = 8000,
        tracer: Optional["LLMTracer"] = None,
        server_tools: Optional[list] = None,
        thinking_depth: Optional[str] = None,
    ) -> Iterator[StreamEvent]:
        """流式调用。Anthropic 事件格式与归一化事件语义接近，直接转换。

        外层 ``try`` 与 :meth:`astream` 同理：给 ``__enter__`` 阶段的 429
        贴 provider 标记（额度耗尽识别依赖它）。
        """
        kwargs = self._request_kwargs(messages, system, tools, max_tokens, server_tools, thinking_depth=thinking_depth)
        turn = tracer.trace_request(kwargs) if tracer else None
        try:
            with self._client.messages.stream(**kwargs) as stream:
                done = False
                try:
                    for event in stream:
                        normalized = self._event_from_anthropic(event)
                        if normalized is None:
                            continue
                        if tracer and normalized.type == "message_stop":
                            # 调用方（runner）在 message_stop 即中断消费，循环后
                            # 代码不会执行——答节必须在 yield 它之前落盘
                            done = True
                            try:
                                tracer.trace_response(turn, stream.get_final_message())
                            except Exception as e:  # noqa: BLE001
                                tracer.trace_error(turn, f"get_final_message 失败: {e}")
                        yield normalized
                except BaseException as e:  # 含 GeneratorExit（调用方中断生成器）
                    if tracer and not done:
                        tracer.trace_error(turn, e)
                    raise
        except BaseException as e:
            mark_provider_error(e, self._provider())
            raise

    async def achat(
        self,
        messages: list[dict],
        system: str,
        tools: list[Tool],
        max_tokens: int = 8000,
        tracer: Optional["LLMTracer"] = None,
        server_tools: Optional[list] = None,
        thinking_depth: Optional[str] = None,
    ) -> LLMResponse:
        """单次非流式调用（async 客户端，不阻塞事件循环）。

        与 chat() 同一套兜底：非流式预估超时被 SDK 拒发时降级流式聚合。
        """
        client = self._ensure_async_client()
        kwargs = self._request_kwargs(messages, system, tools, max_tokens, server_tools, thinking_depth=thinking_depth)
        turn = tracer.trace_request(kwargs) if tracer else None
        try:
            try:
                response = await client.messages.create(**kwargs)
            except ValueError as e:
                if "Streaming is required" not in str(e):
                    raise
                async with client.messages.stream(**kwargs) as stream:
                    response = await stream.get_final_message()
        except Exception as e:
            mark_provider_error(e, self._provider())
            if tracer:
                tracer.trace_error(turn, e)
            raise
        if tracer:
            tracer.trace_response(turn, response)
        return self._response_to_llm(response)

    async def astream(
        self,
        messages: list[dict],
        system: str,
        tools: list[Tool],
        max_tokens: int = 8000,
        tracer: Optional["LLMTracer"] = None,
        server_tools: Optional[list] = None,
        thinking_depth: Optional[str] = None,
    ) -> AsyncIterator[StreamEvent]:
        """流式调用（async 客户端），事件转换与同步版共用。

        外层 ``try`` 只负责给异常贴 provider 标记：``__aenter__`` 阶段的 429
        （额度上限 / 限流）在进入 ``with`` 之前抛出，内层 ``try`` 覆盖不到，
        异常上就没有 ``_planify_provider``——分类器认不出是哪家的业务码，
        额度耗尽会被误判成可重试的通用 429（2026-12-11 真机：GLM 1308 退了
        4 次空转，用户看到「模型服务暂时不可用」而实际是套餐额度用完）。
        """
        client = self._ensure_async_client()
        kwargs = self._request_kwargs(messages, system, tools, max_tokens, server_tools, thinking_depth=thinking_depth)
        turn = tracer.trace_request(kwargs) if tracer else None
        try:
            async with client.messages.stream(**kwargs) as stream:
                done = False
                try:
                    async for event in stream:
                        normalized = self._event_from_anthropic(event)
                        if normalized is None:
                            continue
                        if tracer and normalized.type == "message_stop":
                            # 调用方（runner）在 message_stop 即中断消费，循环后
                            # 代码不会执行——答节必须在 yield 它之前落盘。
                            # 优先读快照而非 get_final_message()：后者会
                            # `until_done()` 重入同一个 _iterator 再驱动一遍，
                            # 与「响应体尚未读尽」叠加时抬高
                            # "async generator already executing" 的概率。
                            done = True
                            snapshot = _final_snapshot(stream)
                            if snapshot is not None:
                                tracer.trace_response(turn, snapshot)
                            else:
                                try:
                                    tracer.trace_response(turn, await stream.get_final_message())
                                except Exception as e:  # noqa: BLE001
                                    tracer.trace_error(turn, f"get_final_message 失败: {e}")
                        yield normalized
                except BaseException as e:  # 含 GeneratorExit（aclose 中断生成器）
                    if tracer and not done:
                        tracer.trace_error(turn, e)
                    raise
                finally:
                    # 必须在 `async with` 关闭 Response 之前关迭代器：
                    # 顺序反了就是「响应已关、生成器链仍挂起」，只能等 GC 收尾。
                    await close_sdk_stream_iterator(stream)
        except BaseException as e:
            # 含 __aenter__ 的 429/连接错误与上面内层已处理的异常（幂等标记）。
            mark_provider_error(e, self._provider())
            raise

    @staticmethod
    def _response_to_llm(response: Any) -> LLMResponse:
        """SDK 响应 → 归一化 LLMResponse（chat/achat 共用）。"""
        content = [
            b
            # 兜底 content=None：部分 Anthropic 兼容端点（如 MiniMax /anthropic）
            # 在 max_tokens 全部耗在 thinking、零内容块时返回 "content": null
            #（官方返回 []），SDK 原样解析为 None——迭代即 TypeError。
            for b in (
                AnthropicProvider._block_from_anthropic(x)
                for x in (response.content or [])
            )
            if b is not None
        ]
        return LLMResponse(
            content=content,
            stop_reason=response.stop_reason or "end_turn",
            model=response.model,
            # 复用 _usage_from：其对 None 字段有 `or 0` 兜底（部分 Anthropic
            # 兼容端点如 MiniMax /anthropic 会把 cache_creation_input_tokens
            # 回成 null，直取会把 None 灌进 usage 的 int 字段）。
            usage=AnthropicProvider._usage_from(response.usage),
        )

    def count_tokens(self, text: str) -> int:
        """粗估 token 数（每 4 字符 1 token）。"""
        return len(text) // 4

    # ---------- prompt caching ----------

    _EPHEMERAL = {"type": "ephemeral"}

    @classmethod
    def _system_blocks(cls, system: str) -> list[dict]:
        """system 转 block 形式并打 ephemeral 断点（显式启用 prompt caching）。"""
        if not system:
            return []
        return [{"type": "text", "text": system, "cache_control": dict(cls._EPHEMERAL)}]

    @classmethod
    def _tools_with_cache_breakpoint(
        cls, tools: list[Tool], server_tools: Optional[list] = None
    ) -> list[dict]:
        """工具表整体稳定，在最后一个工具上打断点以缓存整个 tools 前缀。"""
        payload = [cls._tool_to_anthropic(t) for t in tools]
        if server_tools:
            # 服务端工具 dict 原样附加（浅拷贝防污染调用方对象）
            payload.extend(dict(t) for t in server_tools)
        if payload:
            payload[-1]["cache_control"] = dict(cls._EPHEMERAL)
        return payload

    @classmethod
    def _mark_cache_tail(cls, messages: list[dict]) -> list[dict]:
        """在最后一条 user 消息的最后一个 content block 上打 ephemeral 断点。

        返回拷贝，不修改传入的历史（cache_control 不随历史回传，每轮重打）。
        该断点把断点之前的全部前缀（历史 + 工具结果）写入/复用缓存，
        下一轮请求的前缀与之相同即可整段命中。
        """
        out = list(messages)
        for i in range(len(out) - 1, -1, -1):
            msg = out[i]
            if msg.get("role") != "user":
                continue
            content = msg.get("content")
            if isinstance(content, str):
                if not content:
                    break
                out[i] = {
                    **msg,
                    "content": [
                        {"type": "text", "text": content, "cache_control": dict(cls._EPHEMERAL)}
                    ],
                }
            elif isinstance(content, list) and content:
                blocks = [dict(b) if isinstance(b, dict) else b for b in content]
                last = blocks[-1]
                if isinstance(last, dict):
                    last = {**last, "cache_control": dict(cls._EPHEMERAL)}
                    blocks[-1] = last
                    out[i] = {**msg, "content": blocks}
            break
        return out

    # ---------- 转换工具 ----------

    @staticmethod
    def _tool_to_anthropic(tool: Tool) -> dict:
        return {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_schema,
        }

    @staticmethod
    def _block_from_anthropic(block: Any) -> TextBlock | ToolUseBlock | ToolResultBlock | None:
        btype = getattr(block, "type", None)
        if btype == "text":
            return TextBlock(text=getattr(block, "text", ""))
        if btype == "tool_use":
            return ToolUseBlock(
                id=getattr(block, "id", ""),
                name=getattr(block, "name", ""),
                input=dict(getattr(block, "input", {}) or {}),
            )
        if btype == "tool_result":
            return ToolResultBlock(
                tool_use_id=getattr(block, "tool_use_id", ""),
                content=str(getattr(block, "content", "")),
                is_error=bool(getattr(block, "is_error", False)),
            )
        if btype in ("thinking", "redacted_thinking"):
            # 思考块不是对外文本：丢弃。否则 str(block) 的 repr
            # （ThinkingBlock(signature=..., thinking='...')）会泄漏进正文
            return None
        # 未知类型降级为文本
        return TextBlock(text=str(block))

    @staticmethod
    def _usage_from(usage_obj: Any) -> dict[str, int]:
        """SDK usage 对象 → 归一化四字段（缺失字段补 0）。"""
        return {
            "input_tokens": getattr(usage_obj, "input_tokens", 0) or 0,
            "output_tokens": getattr(usage_obj, "output_tokens", 0) or 0,
            "cache_creation_input_tokens": getattr(
                usage_obj, "cache_creation_input_tokens", 0
            ) or 0,
            "cache_read_input_tokens": getattr(
                usage_obj, "cache_read_input_tokens", 0
            ) or 0,
        }

    @staticmethod
    def _event_from_anthropic(event: Any) -> StreamEvent | None:
        etype = getattr(event, "type", None)
        if etype == "message_start":
            # usage（含 cache_read/cache_creation）挂在 message 上：
            # 透传给 runner 做缓存命中率观测（此前整个丢弃）
            message = getattr(event, "message", None)
            usage = AnthropicProvider._usage_from(getattr(message, "usage", None))
            return StreamEvent(type="message_start", usage=usage)
        if etype == "content_block_start":
            block = getattr(event, "content_block", None)
            block_type = getattr(block, "type", None) if block else None
            tool_use_id = (
                getattr(block, "id", None)
                if block and block_type == "tool_use"
                else None
            )
            tool_name = (
                getattr(block, "name", None)
                if block and block_type == "tool_use"
                else None
            )
            return StreamEvent(
                type="content_block_start",
                block_index=getattr(event, "index", None),
                block_type=block_type,
                tool_use_id=tool_use_id,
                tool_name=tool_name,
            )
        if etype == "content_block_delta":
            delta = getattr(event, "delta", None)
            dtype = getattr(delta, "type", None) if delta else None
            if dtype == "text_delta":
                return StreamEvent(
                    type="content_block_delta",
                    text_delta=getattr(delta, "text", ""),
                    block_index=getattr(event, "index", None),
                )
            if dtype == "thinking_delta":
                # 思考流被动透传（2026-10-05）：仅在响应偶带 thinking 块时
                # 出现（本 provider 不主动开启 extended thinking）
                return StreamEvent(
                    type="content_block_delta",
                    thinking_delta=getattr(delta, "thinking", ""),
                    block_index=getattr(event, "index", None),
                )
            if dtype == "input_json_delta":
                return StreamEvent(
                    type="content_block_delta",
                    input_json_delta=getattr(delta, "partial_json", ""),
                    block_index=getattr(event, "index", None),
                )
            return None
        if etype == "content_block_stop":
            return StreamEvent(
                type="content_block_stop",
                block_index=getattr(event, "index", None),
            )
        if etype == "message_delta":
            delta = getattr(event, "delta", None)
            stop_reason = getattr(delta, "stop_reason", None) if delta else None
            # message_delta 的 usage 主要带 output_tokens（缓存字段为 0/缺失）
            usage = AnthropicProvider._usage_from(getattr(event, "usage", None))
            return StreamEvent(
                type="message_delta", stop_reason=stop_reason, usage=usage
            )
        if etype == "message_stop":
            return StreamEvent(type="message_stop")
        return None
