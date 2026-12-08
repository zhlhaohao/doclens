# ADR-0074: planify 全 async 化——StreamingAgent 直跑 ASGI 主 loop（消除双 loop 桥接）

- 状态：已接受
- 日期：2026-12-08（**补记**——决策于 2026-08-31 设计、2026-09 落地，本篇事后记录）
- 关联决议：ADR-0028（断开续跑）、ADR-0035（主动停止）、ADR-0048（插话）、ADR-0061（回合内兜底切换）
- 方案稿：`planify/docs/DESIGN-async-refactor.md`（2026-08-31，本 ADR 是其落地结果的正典记录）

> **为什么补记**：这是 planify 迄今最大的架构变更（把 Web 对话链路从「生成线程私有 loop + 桥接」改为「单 loop 直跑」），
> 但只有一份方案稿（`DESIGN-async-refactor.md`）而无 ADR。方案稿的「现状关键事实」表描述的是改造**前**的状态，
> 读者极易误读为现状；`planify/docs/ARCHITECTURE.md`（2026-08-31，同日生成）整段描述的同步流式模型亦已全部失效。
> 本篇把已定局的决策与取舍固化为 ADR。

## 背景

改造前 Web SSE 链路的根因是 **`LLMProvider.stream()` 是同步迭代器**，会阻塞事件循环。于是被迫：

1. agent 跑在**生成线程的私有 event loop** 上，事件经 `call_soon_threadsafe` 搬运到 ASGI 主 loop；
2. 消费端用 `_feed` 50ms 轮询 diff 运输事件；
3. 事件发射用 `asyncio.create_task` fire-and-forget（任务引用未持有，有 GC 隐患）+ 循环后 `await asyncio.sleep(0.1)` 排空队列修时序。

这套桥接有两个已确认缺口：

- **中断缺口**：`interrupt_event` 检查点只在 LLM 流循环内，ask 挂起期间点「停止」无效，生成线程干等 300s；
- **waiter 理论竞态**：`submit_response` 跨线程 `event.set()` 靠 GIL 兜底（代码注释自述），无正确性保证。

SDK 侧条件已具备：anthropic 0.112.0（`AsyncAnthropic` / `AsyncMessageStream`）、openai 2.44.0（`AsyncOpenAI`）。

## 决策

### 1. Provider 协议只增不改：新增 `achat` / `astream`

`planify/core/llm/provider.py` 的 `LLMProvider` 协议从 3 方法扩为 5 方法：

| 方法 | 行号 | 服务对象 |
|---|---|---|
| `chat()` 同步非流式 | `provider.py:32-43` | 旧 REPL、teammate、subagent |
| `stream()` 同步迭代器 | `provider.py:45-56` | 同上 |
| `achat()` 异步非流式 | `provider.py:58-69` | StreamingAgent（ASGI 主 loop） |
| `astream()` async generator | `provider.py:71-82` | 同上 |
| `count_tokens()` | `provider.py:84-86` | 全体 |

五个方法共用同一组参数（`messages, system, tools, max_tokens=8000, tracer, server_tools, thinking_depth`），
**协议 docstring 明确写死分工**（`provider.py:17-19`）：同步方法服务旧 REPL / teammate / subagent，`a*` 服务 StreamingAgent。
同步路径**不删**——旧 REPL、teammate、subagent、planify 独立 CLI 全部继续用 `chat()`。

两个 Provider 的 async 客户端**惰性初始化**（`anthropic_provider.py:84,94-106`；`openai_compat_provider.py:318,328-340`）：
首次调用 `a*` 方法时才创建，连接池与同步版独立，同步-only 场景零开销。
两家都把请求参数收敛到单一 `_request_kwargs`（`anthropic_provider.py:108`），
OpenAI 侧的翻译状态机 `StreamTranslator` 一份实现两处壳（`openai_compat_provider.py:112-207`）。

### 2. 事件发射改为直接 `await`，删除 fire-and-forget 与时序 hack

`_astream_once`（`streaming/runner.py:1487-1638`）消费方式：

```python
async with aclosing(self.provider.astream(...)) as stream:
    async for event in stream:
        if self._interrupt_event.is_set():   # 每事件前查中断
            break
```

发射一律直接 `await`（`emit_tool_call` :1563 / `emit_text` :1580 / `emit_thinking` :1588），
注释写明理由：「发射工具调用开始事件（直接 await：emit 是轻操作且天然保序）」（:1562）。
`planify/streaming/` 下 `asyncio.create_task` **零命中**——fire-and-forget 与 `sleep(0.1)` 排空 hack 全部删除。

`emitter.py` 侧 `SSEEmitter` 亦无 `create_task` / `call_soon_threadsafe`，心跳走 `_queue.put_nowait(None)`（`emitter.py:79`）。

### 3. 压缩在事件循环上必须走异步

`aauto_compact` 接入（导入 `runner.py:439`、调用 :1324），注释点明：
「事件循环上直跑必须用异步压缩（同步 chat 会阻塞整个 loop 数秒~数十秒）」（:449）。
`context/compact.py` 因此成对提供 `auto_compact`（`provider.chat()`，:892-901）与 `aauto_compact`（`await provider.achat()`，:927），
共用 `_prepare_compaction`（:888）。

### 4. waiter Future 化 + 按会话中断

`streaming/waiter.py` 从「`asyncio.Event` + 靠 GIL」改为 **Deferred 模式**：

- `PendingRequest` 持 `asyncio.Future`（:38）+ `loop` + `consumed` 一次性标记 + `session_id`（:32-35）；
- `create_request` 在 running loop 上 `loop.create_future()`（:88-94），`threading.Lock` 保护（:63）；
- 等待侧 `await asyncio.wait_for(pending.future, timeout)`（:129）；
- 提交侧 `submit_response` **保持同步签名**（CLI 输入线程/宿主 HTTP 线程可直接调），经 `loop.call_soon_threadsafe(self._resolve, ...)` 唤醒（:166）；
- 新增 `interrupt_session(session_id)`（:192-223）——按会话枚举 pending 并逐个 resolve 成 `{"interrupted": True}`，
  补上「ask 挂起期间点停止无效」的缺口；宿主 hook 在 `doclens/web_v2/api/chat.py:244-251`。

**实现上的一处刻意偏离**：`submit_response` 不在提交时摘除条目——等待方可能尚未开始 wait，摘除会让等待方 KeyError
（`waiter.py:40-42`），条目由等待方醒来后收尾（:138-140）。

### 5. 宿主删桥接，agent 直跑 ASGI 主 loop

`doclens/web_v2/api/chat.py` 模块 docstring 写明新形态（:5-7）：
「StreamingAgent 直接跑在本 ASGI 事件循环上（provider.astream 不阻塞 loop，无需生成线程/双 loop 桥接）」。

- `queue: asyncio.Queue`（:164）+ `ChatEventEmitter(queue, ...)`（:176-181）；
- `agent_task = asyncio.create_task(_run_and_finalize())`（:487），内部 `await sa.run_stream(...)`（:389-391）；
- 消费循环 `chunk = await queue.get()`，`None` 为哨兵（:506-511）；
- 取消语义：断开或停止时 `request_stop` + `agent_task.cancel()` + `await agent_task`（:542-548）。

`chat.py` 中 `_run_in_thread` / `new_event_loop` / `call_soon_threadsafe` / `_feed` / `delivered_` **全部零命中**。
`_chat_emitter.py` 同步废除 pending_asks 影子表（:17-18），运输退化为 `queue.put_nowait`（:166-169）。

### 6. 确定性关闭 SDK 流迭代器（后续补强，2026-11-06）

只 close Response 时，SDK 内部 `_iterator` async generator 留给 GC 终结，会抛 unraisable
`ValueError: async generator already executing`；2026-11-06 日志审计该噪音约 40 次/天（`stream_close.py:4-16`）。
新增 `close_sdk_stream_iterator(stream)`（:31-51）：先 `await iterator.aclose()` 再交给 SDK 上下文管理器关 Response，
私有属性用 `getattr` 防御、幂等、取消态转 `ensure_future` 后台补关。
调用点只有两处：`anthropic_provider.py:305`（finally，注释「必须在 async with 关闭 Response 之前关迭代器」）与
`openai_compat_provider.py:500`。

配套：`astream` 消费 break 后确定性关生成器链（2026-10-28）、主代理瞬时 429/5xx 退避重试并拆出 `_astream_once`（2026-11-01）。

## 后果

- **正确性**：中断在 ask 挂起期间生效；waiter 不再依赖 GIL；事件发射天然保序（无 create_task 乱序与 GC 隐患）。
- **宿主复杂度大降**：`chat.py` 桥接层整段删除。方案稿预估「约 130 行 → 60 行」，实际 `chat.py` 现为 686 行——
  但增量来自 ADR-0028 断开续跑、0048 插话、0061 兜底切换等后续需求，不是桥接残留。
- **双 runner 仍在**：旧 `agent/runner.py`（REPL）、`subagent/runner.py`、`managers/teammate_manager.py` 保持同步 `chat()`，
  压缩管道与工具执行仍需双写（见 ADR-0082）。
- **残留陈旧引用**：`doclens/web_v2/watch_broker.py:13` 注释仍写「参考 api/chat.py 的 call_soon_threadsafe 手法」——该手法已不存在。
- **planify 独立 CLI 已是 async**：`planify/cli.py:406-442` 用 StreamingAgent + 持久 loop；宿主 TUI/CLI 走
  `agent_integration.py:620-632` 的 `_run_blocking`（主线程新建 loop，非双 loop 桥接）。
- **验证**：`tests/test_anthropic_stream_close.py`（迭代器关闭 / 幂等 / 不重入 `_iterator`）、
  `tests/test_llm_retry.py`、`tests/test_llm_timeouts.py`、`tests/test_llm_trace.py`、
  `tests/test_chat_disconnect.py`、`tests/test_interjection.py`。
