# ADR-0105: 会话回放规则细则——占位移除、工具配对清洗、轮内抑制

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0026（压缩即事实）、ADR-0027（回退即事实）、ADR-0052（删除对话对）、ADR-0103（sessions.db 核心语义）

> **为什么补记**：0026/0027 定义了压缩与回退的**边界语义**，但回放层的四条细则
> ——占位移除、工具配对清洗、轮内抑制条件、skill_context 回放形态——零 ADR。
> 其中占位移除来自一次真实事故（模型模仿占位）。

## 决策

### 1. 不再合成 `"(interrupted)"` 占位，存量精确匹配剔除

`doclens/web_v2/sessions_store.py:149-188`。

**历史背景**（注释 :176-180）：2026-09 为「Anthropic 要求角色严格交替」在回放时合成
`assistant: "(interrupted)"` 占位回复。**2026-11-25 事故**：长会话累计 15 条占位后，
模型对新的带图消息**只回了 `"(interrupted)"`**——模型学会了模仿占位。

**现行**：

- 回放**不再合成**占位；
- 存量污染的占位由 `_is_interrupted_placeholder`（:152-156）**整条剔除**——
  **仅精确形态**（role=assistant 且唯一 text 块且 text 恰为该字符串）；
  注释（:156）明确：「正文里提到 `interrupted` 的正常回答」不受影响。

### 2. `_sanitize_tool_pairing`：剥孤儿 tool_result，连续同角色不插填充

`sessions_store.py:96-142`。

回放前清洗历史：

- **剥孤儿 `tool_result`**：有 `tool_result` 但无对应 `tool_use` 的块直接删除
  （否则 Anthropic 协议 400）；
- **连续同角色不插填充**：宁可两条同角色消息相连（多数端点接受），也不合成占位——
  这正是 §1 事故的教训（合成内容会被模型模仿）。

### 3. 轮内抑制：含 `raw_messages` 或 `compacted` 的轮不出 tool_trace/raw 兜底

`sessions_store.py:2063-2069`。

一条轮次如果落了 `raw_messages`（真实请求消息序列）或 `compacted`（压缩后消息序列），
就**不再用** `tool_trace` 拆对或 `message_ai_raw` 兜底——因为前者才是真实发给模型的内容，
用兜底会让回放前缀与真实请求分叉（破坏 prompt 前缀缓存，ADR-0081）。

（ADR-0026 的「微压缩跨轮分叉」痛点即此。）

### 4. 压缩边界：多个 `compacted` 只有最后一个生效

`sessions_store.py:2083-2087`（ADR-0026 已定）：`compacted` 清空此前全部回放；
多次压缩时只有**最后一个**边界生效（回放从最后压缩点开始）。

### 5. 回退死段：全部 `rewound` 区间的**并集**，非最后一生效

`sessions_store.py:1599-1616`（ADR-0027 已定）：与压缩边界不同——
回退是「裁剪掉被回退的轮次」，多次回退的区间取**并集**（每段都曾被用户回退过）。

### 6. `skill_context` 回放为 user + `"Noted."` 对

`sessions_store.py:2094-2100`。

技能上下文在回放时还原为「user 消息 + assistant `"Noted."`」一对——
与运行时的注入形态一致（ADR-0078 §4 的 skill body 注入、ADR-0081 §5 的尾部注入）。

## 后果

- **占位是危险模式**：任何合成内容进入回放都可能被模型模仿——这条教训适用于未来所有回放合成。
- **清洗是破坏性的但必要**：孤儿 tool_result 不剥会导致 400；连续同角色不插填充是 §1 的直接结论。
- **轮内抑制保住前缀一致性**：`raw_messages` / `compacted` 优先于兜底，是 ADR-0081 前缀缓存保护在回放侧的落地。
- **两种边界的差异是刻意的**：压缩取最后一个（最新上下文），回退取并集（每段都被用户否定了）。
- **验证**：`tests/test_sessions_store_history.py`、`test_rewind.py`、`test_manual_compact_api.py`、
  `test_skill_body_cache_drift.py`（回放前缀一致性）、`test_session_detail_window.py`。
  **占位剔除的精确形态匹配无专门测试**（2026-11-25 事故的回归防护缺失）。
