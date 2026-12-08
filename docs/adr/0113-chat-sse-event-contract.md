# ADR-0113: 对话 SSE 事件契约——token 缓冲到 done、两端 warn 不中断、cache_miss 判定

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0028（断开续跑）、ADR-0048（插话）、ADR-0061（兜底切换）、ADR-0074（async 化）、ADR-0081（前缀缓存保护）、ADR-0107（引用策展）

> **为什么补记**：SSE 事件契约横跨前后端，有三条反直觉决策——**token 不流式**、
> **未知事件两端都 warn 而非静默丢弃**、**cache_miss 不做「无缓存字段」推断**。
> 前两条与常见做法相反，第三条来自 2026-12-07 实测误判。

## 决策

### 1. token 不实时推——缓冲到 done 后整体推策展文本

`doclens/web_v2/api/_chat_emitter.py:10-12`：

> token 不实时推（缓冲到 done 后整体推策展文本）——与旧版一致的展示取舍：
> **正文要过参考资料策展重写，边流边推会造成内容跳变**。

**为什么**：正文在 done 时要经引用策展（ADR-0107）重写——`[N]` 标注要剥掉、编号要重排。
边流边推会让用户看到的内容在末尾突变。

**所谓「流式」实际只有**：`thinking`（实时）、`tool_call` / `tool_result`、`usage`、`progress`。
正文文本一次性到达。

### 2. 事件类型清单：前端 17 类，后端白名单

前端 `api/chat.ts:23-44` 的 `ChatStreamEvent` 联合类型 17 类：
`token` / `thinking` / `tool_call` / `tool_result` / `ask` / **`references`** / `toast` / `compact` /
`usage` / `interject_ack` / `interject_report` / `fallback` / `user_seq` / `cache_miss` / `progress` /
`done` / `error`。

后端 `_chat_events.py:173` 的 `KNOWN_EVENT_TYPES` 白名单——**字段名单一真相源**，
「推送的事件字典一律经 `_chat_events` 构造函数生成」（`_chat_emitter.py:14`）。

**`references` 是死分支**：前端 `chat.ts:106-108` 有处理，但后端 `_chat_events.py` **无构造函数**、
`KNOWN_EVENT_TYPES` 中无——策展结果直接改写正文 text，不再单独推事件。
（前端的处理代码保留着，属历史残留。）

### 3. 未知事件：两端都 warn，不中断流

- 前端 `chat.ts:226-227`：「解析失败不中断流，但至少留 warning——**契约错误不应双向隐形**」；
- 后端 `chat.py:577-579`：`if t not in KNOWN_EVENT_TYPES` → 记 warning 丢弃。

**明确反对「静默丢弃」**：注释写明契约错误必须双向可见。
（CLAUDE.md 与若干文档说「静默丢弃」是错的——代码里是 warn。）

### 4. 终端 `done` 由 chat.py 兜底去重

`api/chat.py` 保证前端只收一个 `done`——emitter 与 runner 可能各发一次。

### 5. `cache_miss` 判定：四条件全满足才推，且不做「无缓存字段」推断

`_chat_emitter.py:124-150`：

| # | 条件 | 理由 |
|---|---|---|
| 1 | 只判本轮**首次** LLM 调用 | 后续调用前缀已含本轮增量，miss 属正常 |
| 2 | 有基线（上一轮末尾总输入）且 ≥ `CACHE_BASELINE_MIN`（8 万 token） | 小上下文命中波动大，标记无意义 |
| 3 | 本轮未自己改过前缀（`prefix_changed`：压缩/回退/技能体注入） | 那类 miss 与厂家 TTL 无关，标记会误导成「缓存过期」 |
| 4 | 首次调用总输入 > 0 且命中率 ≤ `CACHE_HIT_RATIO_MAX`（15%） | 阈值来自 2026-12-07 四家真机探针 |

**明确否决「端点未上报缓存字段」推断**（:140-148 注释）：

> 曾按 `read==0 ∧ creation==0` 判为 `no_cache_field`，**2026-12-07 实测误判**——
> GLM `/anthropic` 端 `creation` 恒 0（无写缓存计数），首次调用零命中时两字段全 0
> 与「没字段」形态相同，而同轮第二次调用立刻命中 98%，证明端点完全支持缓存。
> 单次调用无法区分二者，**一律按 `expired` 标记**；`reason` 字段保留供前端文案分支。

`cache_miss` **仅当轮 SSE 标记（不落库）**——刷新/切会话后消失。

### 6. 思考流尾环 + trace 轮询恢复

`_chat_emitter.py:103-115`：思考流保留**尾环 4K 字符**，
恢复态靠 `GET /api/chat/trace` 轮询（数字员工 emitter `queue=None` 无 SSE 消费端，走这条路）。

### 7. progress 心跳 3s，token 为估算

`_chat_events.py` 的 `ProgressEvent`（7.7 万 token 思考事故后加的进度可见性）。
token 数是**估算值**，不是精确计数。

### 8. 401 与 SSE 读静默超时

- **401**：`client.ts:11-14` 可注入钩子（避免 client → app 循环依赖），`app.ts:139-144` 注入跳登录；
  SSE 流 401 同样触发（`client.ts:69`）；
- **读静默超时 45s**（= 3 个心跳周期，`chat.ts:4-5`、`client.ts:20-25`）——
  超时后 `reader.cancel()` 防残留流（`client.ts:83-88`）；
- SSE 分隔符兼容 `\r\n\r\n` / `\r\r` / `\n\n` 三种，忽略 `:` 注释行（sse_starlette ping），
  无字段块不产出（`client.ts:92-118`）。

## 后果

- **正文不流式是刻意的**：引用策展要求整段重写，流式会造成内容跳变。
  用户感知的「流式」来自 thinking 与工具调用，正文是整段到达。
- **新增事件类型必须三处同步**：`_chat_events.py` 构造函数 + `KNOWN_EVENT_TYPES` + 前端 `chat.ts` 的 switch——
  漏一处会被 warn 丢弃（好在有 warning，不是静默）。
- **`references` 死分支应清理**：前端处理代码保留但后端不推，属历史残留。
- **cache_miss 阈值会漂移**：15% / 8 万 token 基于 2026-12-07 四家端点实测；
  换端点或换上下文规模需重评估（当前是硬编码常量）。
- **验证**：`tests/test_chat_usage_event.py`、`tests/test_chat_disconnect.py`、
  `tests/test_fallback_switch.py`、`tests/test_interjection.py`、`tests/test_stream_usage.py`、
  `tests/client-401.spec.ts`、`tests/api-client-sse-signal.spec.ts`。
  **`cache_miss` 判定阈值与「不做 no_cache_field 推断」无专门测试**（2026-12-07 误判的回归防护缺失）。
