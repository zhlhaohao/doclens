# ADR-0077: LLM 可靠性层——重试判定唯一真相源、上游错误分表、显式超时与确定性关流

- 状态：已接受
- 日期：2026-12-08（**补记**——各模块分批落地于 2026-10~12，本篇事后记录）
- 关联决议：ADR-0061（回合内兜底模型切换——消费本层的「额度耗尽」与「瞬时」分类）、ADR-0074（async 化与 stream_close）

> **为什么补记**：`core/llm/` 下有六个模块（`retry_policy` / `upstream_errors` / `timeouts` / `stream_close` /
> `trace` / `provider_context`），每个都对应一次真实事故与明确取舍，但 ADR-0061 只覆盖「兜底切换」这一支。
> 「重试判定此前散落两处且都漏」这类教训只存在于模块 docstring。

## 背景（四次事故形态）

1. **判定散落且都漏**（`retry_policy.py:4-14`）：主代理不认 SSE error 事件；子代理只看 `retryable` 属性——
   bigmodel 429 被判不可重试，「4 次子代理派发全部瞬间失败」。
2. **HTTP 200 里藏错误**（`upstream_errors.py:4-14`）：MiniMax 在 **SSE 流中**下发 error 事件，HTTP 状态 200。
3. **同业务码不同语义**（`upstream_errors.py:24-26`）：GLM `1000` = 鉴权失败，MiniMax `1000` = 未知错误。
4. **read 超时永不触发**（`timeouts.py:4-7`）：SDK 默认 `read=600s` 且 read 是「两次收到字节之间的最大间隔」，
   端点发 keepalive 则读超时永不触发——2026-10-23 实测静默 11.6 分钟。
5. **未识别错误一次不重试即报废**（`retry_policy.py:73-86`）：GLM `/anthropic` 循环 #4 首次调用未出 token 回
   HTTP 400 `api_error` code 400，四类判据全漏 → 整轮报废。
6. **关流噪音**（`stream_close.py:4-16`）：只 close Response 时 SDK 内部 `_iterator` 留给 GC，
   抛 unraisable `async generator already executing`；2026-11-06 日志审计约 40 次/天。

## 决策

### 1. `retry_policy.py` 是重试判定的**唯一真相源**

「本模块是唯一判定点」（:16）。`is_retryable_llm_error(e)` 判定顺序固定（:32-62）：

1. planify 归一异常 `retryable=True`（:41）；
2. SDK 类名白名单 `RETRYABLE_EXCEPTION_NAMES = {RateLimitError, APIConnectionError, APITimeoutError}`（:27-29、:44）；
3. 5xx：`isinstance(status, int) and 500 <= status < 600`（:47-49）；
4. 上游业务码：`is_retryable_upstream_error(e, provider=provider_of(e))`（:54-59）。

分类器自身抛异常 → **判不可重试**（:60-61）。主代理只留薄封装并注明「唯一真相源在 retry_policy」（`runner.py:153-160`）。

### 2. 「未识别错误」给一次最后机会，但边界严格

`is_unclassified_llm_error(e)`（:70-117）口径：是上游 HTTP 错误 ∧ 不属瞬时 ∧ 未显式命中已知不可重试。
`UNCLASSIFIED_ERROR_MAX_ATTEMPTS = 2`（含首次，:67）。

三条安全边界（缺一不可）：

- 必须用 `is_known_non_retryable_error` **显式判**，不能读布尔返回值（:91-93）；
- 只认整数 `status_code`，**本地异常一律不算**（:95-97）；
- 裸 HTTP 400 有意留作未识别——`upstream_errors.py:466-468` 注明「裸 400 正是 2026-12-07 事故形态，有意留作未识别」。

### 3. 上游错误按 provider 分表

`_PROVIDER_TABLES` 五表结构 `{retryable, quota_exhausted, non_retryable}`（`upstream_errors.py:154-180`）：
`_MINIMAX_*`（:59-94）、`_GLM_*`（:99-149，注释：1308 等已移出重试表归额度耗尽 :106-108）、
DeepSeek / Kimi 无独立码（空表，:151-152）。provider 常量 `PROVIDER_MINIMAX/GLM/DEEPSEEK/KIMI/GENERIC`（:47-51），
由 `detect_provider(base_url, model)` 识别（:258-280）。

判据优先级（`is_retryable_upstream_error`，:371-441）：error.type → 业务码 → HTTP 状态
（429 True；401/402/403/404/409/413/422 False；5xx True；2xx + api_error True）。
**额度耗尽 type/业务码先于 RETRYABLE type**（:406-418）。

三张 type 表：

- `RETRYABLE_ERROR_TYPES`（11 个，:204-219）：overloaded_error、timeout_error、server_error、internal_server_error、
  service_unavailable、rate_limit_error、rate_limit、rate_limit_exceeded、engine_overloaded_error、
  rate_limit_reached_error、server_unavailable；
- `NON_RETRYABLE_ERROR_TYPES`（9 个，:230-242）；
- `QUOTA_EXHAUSTED_ERROR_TYPES`（6 个，:183-192）。

### 4. `api_error` 仅 HTTP 200 算瞬时

`STREAM_MIDWAY_ERROR_TYPES = frozenset({"api_error"})`（:227），实现 `200 <= status < 300 and etype in ...`（:438-440）。
理由：放进瞬时表会把 402 欠费 / 401 误判为可重试；HTTP 200 意味着请求已被接受、错误发生在流中途（:221-226）。

### 5. 额度耗尽独立分类（供 ADR-0061 兜底切换接手）

`is_quota_exhausted_error`（:483-518）：type（:504）/ 业务码（:508-512）/ HTTP 402（:516）三路。
定位：「不可重试、也不是配置错误——由兜底切换接手」（:490-491）。
用户可见文案独立：`FRIENDLY_UPSTREAM_ERROR`（:248）与 `FRIENDLY_QUOTA_EXHAUSTED_ERROR`（:250）——
后者不是「稍后重试」能解决的，必须换模型。

### 6. 显式 HTTP 超时：read 是空闲上限而非总时长

`timeouts.py` 四段默认（:27-30）：connect 10 / **read 300** / write 60 / pool 10。
read 的语义被明确：「read 是空闲上限，不是总时长；值过小会误杀服务端缓冲后一次性吐的网关，故默认 300s」（:10-12）。
env 覆盖 `PLANIFY_LLM_TIMEOUT_{CONNECT,READ,WRITE,POOL}`（:32-37），非法/非正回落默认并告警（:40-52）。
`build_httpx_timeout(httpx_module)`（:60-74）：Anthropic SDK ≥1.4 用 httpx2、旧版用 httpx，
模块无 `Timeout` 属性时返回 None（不强塞）。

### 7. 确定性关闭 SDK 流迭代器

`close_sdk_stream_iterator(stream)`（`stream_close.py:31-51`）：先 `await iterator.aclose()`，
再交给 SDK 上下文管理器关 Response；私有属性 `getattr` 防御、幂等；RuntimeError/ValueError 降 debug；
取消态转 `ensure_future` 后台补关。
调用点两处：`anthropic_provider.py:305`（finally，注释「必须在 async with 关闭 Response 之前关迭代器」:303-304）、
`openai_compat_provider.py:500`。

#### 7.1 补记（2026-12-22）：只关一层不够，须逐层下探

**事实**：§7 的修法只关了 SDK 暴露的**第一层**（anthropic 的
`AsyncMessageStream._iterator`）。但它内层 `async for sse_event in
self._raw_stream` 用的 `AsyncStream.__aiter__` **生成器**同样**不会被
`async for` 自动关闭**（Python 语义：`async for` 退出时不关被迭代的生成器），
而**只有更内层的 finally 才会执行 `await response.aclose()`**。

**后果**：只关第一层时，链路实况是

    L2 AsyncMessageStream._iterator   已关 ✓
    L0 AsyncStream._iterator          未关 ✗ ← 其 finally 永不执行
      └ httpx2 的 aiter_bytes / aiter_raw / BoundAsyncStream.__aiter__
        / AsyncResponseStream.__aiter__ 四个生成器全部悬空

悬空的生成器只能等 **GC 终结器**收尾；终结器若恰在另一协程仍驱动该链时动手，
就抛 `ValueError: async generator already executing`。该 unraisable 被
`planify/core/logging_capture.py` 兜底进日志文件（2026-12-22 实测 10 次/天，
签名与上述 httpx2 生成器一一对应；近两周峰值 2026-12-16 达 96 次/天）。

**修法**：`close_sdk_stream_iterator` 改为**逐层下探**——先关 `stream._iterator`，
再关 `stream._raw_stream._iterator`（anthropic 的 `AsyncStream._iterator`，
`cached_property`）。L0 一关，其 finally 里的 `await response.aclose()` 在
事件循环内跑完，内层 httpx2 链随之解冻并逐层正常退出，全链归零。
openai SDK 的 `AsyncStream` 无下一层（其 `_iterator` 的 finally 已含
`response.aclose()`），本层即已到位。

**验证口径**（`tests/test_anthropic_stream_close.py`）：判据不是「mock 的 aclose
被调了几次」，而是**真 httpx2 生成器链在回合结束时是否还有存活**——
用弱引用采样（强引用会阻止 GC 终结，反而测不出问题），且**必须在事件循环内
测量**（循环关闭会终结生成器，之后再数就看不出差异）。
实测：修复前 6/6 存活（悬挂给 GC），修复后 0 存活（回合内确定性关闭）。


### 8. trace 跟随会话而非 provider，落盘在 yield 之前

- 生命周期：`LLMTracer.create(label, session_key)`——「provider 是进程级单例，tracer 由调用方按需创建，
  经 provider 方法可选参数传入」（`trace.py:110-113`）。配置 `PLANIFY_LLM_TRACE`（保留天数，0/空关）+
  `PLANIFY_LLM_TRACE_DIR`（:5-8）。
- **落盘时机在 yield 之前**：`anthropic_provider.py:280-290`「调用方在 message_stop 即中断消费……
  答节必须在 yield 它之前落盘」；优先用 `current_message_snapshot` 而非 `get_final_message()`
  （避免重入 `_iterator`，:281-295）。OpenAI 侧 `trace_response` 在 `yield translator.finish()` 之前（:506-511）。
- 「任何落盘失败只 warning，绝不影响主调用链」（:17）；per-path 锁（:89-101）；图像 base64 占位（:318-352）；
  文件尾 64KB 扫描续接轮次号（:86-87、:236-246）。
- **副作用治理**：`doclens/file_watcher.py:40-43,61` 记录 2026-10-27 事故——llm_trace 写入触发 watcher 空跑 reindex，
  检索 3s → 15s+（故 trace 目录须被索引器与 FileWatcher 排除）。

### 9. `provider_context.py`：异常上贴 provider 标记

`mark_provider_error(exc, provider)`（:16-34）：在抛出点写 `_planify_provider`（下划线避免与 SDK 字段冲突），
**只写一次**（setdefault 语义，外层不覆盖内层）；`provider == GENERIC` 不写（:28）。
`provider_of(exc)`（:37-39）供 `retry_policy` 取分表。调用点：两个 Provider 的各 4 处异常出口。

### 10. 重试外循环：仅在未发射任何字节时重试

主代理（`streaming/runner.py:1698-1793`）：

- 模型级外循环 `while True`（ADR-0061 兜底切换，:1698-1700）；动机是 2026-11-01 P2——
  `debug_20261027.log` 循环 #66 撞 overloaded，68 轮成果全丢（:1701-1705）；
- `max_attempts = 4`、`base_delay = 3.0`（:1710-1711），退避封顶 `min(base*2**(attempt-1), 30.0)`（:1759）；
- **重试条件含 `not emitted`**：`emitted = bool(current_text or assistant_content)`（:1732），
  条件 `retryable and attempt < max_attempts and not emitted and not interrupt`（:1753-1758）——
  已吐给用户的字节不能重放，重试前清空块级收集器（:1765-1770）；
- 未识别错误最后机会：`unclassified_attempted` 单次标志（:1718），sleep `base_delay`（:1750）；
- 放弃后判兜底切换（quota / transient / None，:1774-1782）。

子代理（`subagent/runner.py:36-38,73-151`）：`_RETRY_MAX_ATTEMPTS=4`、`_RETRY_BASE_DELAY_S=3.0`、
**`_RETRY_MAX_DELAY_S=60.0`（与主代理 30s 不同）**；动机注释含 2026-10-03 21 并发被限流、
2026-11-18 12:39 bigmodel 429 判为不可重试（:86-98）；耗尽返回 None（:135-142）。

### 11. Anthropic provider `verify=False`（现状记录）

`anthropic_provider.py:73-79` 同步与 :94-101 异步客户端均 `httpx.Client/AsyncClient(verify=False)`，
唯一注释是「禁用 SSL 验证以适配自签名证书环境（与旧 init_anthropic_client 一致）」。
`_sdk_httpx()` 探测 `anthropic._base_client.httpx` → `httpx2` → `httpx`（:43-59，
注释「anthropic SDK ≥1.4 已迁移到 httpx2（传入旧 httpx.Client 会被拒绝）」）。

**不对称事实**：OpenAI 兼容 provider **不传** http_client、不设 verify，仅传 timeout
（`openai_compat_provider.py:307-317,328-340`）。`verify=False` 无开关、无 env、无安全告警。
遗留同款：`core/client.py:33`、`tools/baidu_weather.py:218`。

## 后果

- **判定口径收敛**：一处判定、两处薄封装；新增 provider 只需加一张码表。
- **fail-safe 方向**：分类器异常 → 不重试；未识别错误 → 只给一次机会且边界严格（整数 status、显式非重试判据）。
- **两家 Provider 不对称未收敛**：`verify=False` 只在 Anthropic 侧，无开关——自签名证书兼容是历史包袱，
  值得后续评估（默认应为 True + 可配）。
- **主/子代理退避封顶不同**（30s vs 60s）：子代理常被并发派发、限流概率更高，封顶放宽是刻意但未文档化。
- **验证**：
  - `tests/test_llm_retry.py`（SDK 类名 / 5xx / auth / 4xx / planify flag；429 重试成功、不可重试立即抛、耗尽失败）；
  - `tests/test_upstream_error_retry.py`（提取、分类、GLM/DeepSeek 兼容含 `test_glm_1000_is_auth_not_minimax_unknown`、
    额度耗尽、用户文案、子代理重试策略、provider 检测与标记、主代理重试上游错误、
    `TestUnclassifiedErrorClassification` 8 例含 `test_incident_glm_400_api_error_is_unclassified`、最后机会重试）;
  - `tests/test_llm_timeouts.py`（默认值 / env 覆盖 / 非法回落 / 构造 / 两 Provider async 客户端已挂超时）;
  - `tests/test_llm_trace.py`（21 例：开关、目录、保留期、请求/响应/异常节、跨 tracer 轮次续接、图像脱敏、
    围栏转义、并发追加、OpenAI/Anthropic 流式、端到端）;
  - `tests/test_anthropic_stream_close.py`（break 时关闭 / 无 tracer / 全量消费不重复关 / snapshot 不重入 / 回退）;
  - `tests/test_fallback_resolver.py` + `tests/test_fallback_switch.py`（ADR-0061 侧）。
