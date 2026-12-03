# 历史会话搜索：范围按「对话正文 / 全部」二分，全部 = 正文 + 过程产物，不判边界

状态：accepted（2026-12-02）

## 背景

历史会话列表（`GET /api/sessions?type=chat`）此前无任何查询能力，只能按标题肉眼翻。
`session_items` 的消息正文藏在 JSON 文本 `payload` 里，没有 role 列、没有全文索引；
工具往返以多种形态重复落库（`message_ai.tool_calls` 展示副本、`tool_trace` 拆对、
`raw_messages` 回放原始序列），与「用户说过的话 / AI 说的话」混在同一张表。

## 决定

**范围二分，以「对话正文」为默认。**

- **对话正文 (Conversation Text)** = `message_user.content` + `message_ai.content`。
  `message_ai.content` 是整轮的策展文本，工具往返都在 `tool_calls` 数组里——所以
  「AI 最终的回答」无需另作界定，与时间线展示一致。范围 1 **不搜** `tool_calls`。
- **全部** = 对话正文 + 过程产物（`message_ai.tool_calls`、`raw_messages`、`tool_trace`）。
  **明确排除** `compacted`（被摘要取代的旧对话）、`skill_context`（注入的技能全文，
  谁都没说过）、`usage`/`rewound`/`microcompact`（元数据）。
- **匹配**：整串子串包含，不切词、不 AND/OR；不区分大小写；Python 侧字面子串
  （不走 SQL LIKE），``%`` ``_`` 天然不是通配符。
- **只匹配字符串叶子值，不匹配 JSON 键名**：直接对 payload 做 `LIKE` 会让「role」
  「content」「name」这类键名命中全部会话，搜索形同虚设。范围 1 走 SQLite
  `json_extract(payload,'$.content')`；范围 2 Python 解析，递归收集字符串叶子并
  **跳过 `images`（base64 对话图片）**。
- **不判 rewind / compact 边界**：死段与被压缩前的旧条目照常命中。与「会话导出
  全保真」同一哲学——边界是回放投影的事，不是物理删除；搜索是找回用途，宁宽勿漏。

## 否决的选项

- **多词 AND**：用户要的是字面找，子串包含更可预期；中文无空格本就退化为整串。
- **消息级结果 + 定位跳转**：会话通常几十到几百轮，进了会话 Ctrl+F 够用；
  「跳转锚定到消息」是独立新能力，留待后续。
- **排除死段**：用户可能正是在找被回退掉的版本；为每个会话算投影的复杂度不值。
- **独立 `/api/sessions/search` 端点**：分页/排序/返回结构全要复制，且 `type`
  省略时的合并行为会两端不一致。现有端点加 `q`+`scope` 向后兼容。

## 后果

- 范围 2 全库 Python 解析：几千到几万行 `session_items`，预估 0.1–1 秒，可接受
  （用户点击触发的低频操作）。实测超 2 秒再考虑 FTS5，**不在本决议范围**。
- `scope` 缺省 = `text`，`q` 缺省 = 现有行为；搜索时响应附 `matched`（命中总数）
  供搜索态标题显示。
- 搜索态下「清空」删除的是**命中的**非星标会话（确认文案明示 N），而非全部非星标。
