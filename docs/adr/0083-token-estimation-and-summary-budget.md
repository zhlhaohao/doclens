# ADR-0083: token 估算口径——密度公式、usage 基线增量、摘要输入预算推导

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地于 2026-09~11，本篇事后记录）
- 关联决议：ADR-0026（压缩即事实）、ADR-0034（对话图片——图片按像素估）、ADR-0040（逐字骨架）、ADR-0056（回合末压缩）、ADR-0081（0.8 门控）

> **为什么补记**：token 估算是压缩阈值的**单一真相源**——估错方向直接决定「提前压缩（安全）」还是
> 「撞上下文硬上限（丢轮次）」。ADR-0034 只提图片；密度公式、usage 基线、摘要预算推导都无记录。

## 决策

### 1. 密度公式：ASCII ÷4、非 ASCII ≈1 token/字符

`_estimate_text_tokens(s)`（`context/compact.py:37-44`）：

- ASCII 走 `len(s) // 4` 快路径；
- 含非 ASCII 时：`(ascii 数)//4 + non_ascii`（用 `encode("ascii", errors="ignore")` 一步差值，
  比逐段 `finditer` 求和快数倍——长 dump 是常态）。

注释写明取值方向（:32-34）：「非 ASCII 字符（CJK / 全角 / emoji 等）：真实 tokenizer 约 1 token/字符
（中文实测 0.6~1.1），**取 1 略偏高估——高估只是提前触发压缩（安全方向），低估会撞上下文硬上限**」。
docstring 标为「密度公式单一真相源——`estimate_tokens` 与摘要输入预算计量共用」（:38-39）。

### 2. 图片按像素面积估，不数 base64

`_estimate_image_tokens(block)`（:47-53）：`(1600*1200)//750 + 200` ≈ 2780 tokens/张。
理由（:48-52）：「按像素面积（与 Anthropic 真实计费同公式量级，宽×高/750 + 固定开销），
**不数 base64 字符**——base64 进文本估算会把单张图误估成数十万 tokens，击穿 auto-compact 阈值判断（ADR-0034）。
块内无尺寸信息（data URL 不携带宽高），按已压缩对话图片的典型上界估（1600px 最长边 ≈ 1600×1200 → ~2.6K tokens）」。

`estimate_tokens`（:70-119）遍历方式：
- 无图走 `json.dumps(ensure_ascii=False)` 整体 ÷4（:92-95）——`ensure_ascii=False` 防中文被转义成 `\uXXXX` 高估 50%（docstring :74-76）；
- 有图先 `_swap` 把 image 块换 `{"type":..,"source":"[img]"}`（:98-105），再 `+ n_images * 2780`（:116-119）。

### 3. usage 基线 + 增量估算（借鉴 Claude Code）

`estimate_tokens_with_usage(messages, usage_total_input, usage_messages_len)`（:122-155）：
`usage_total_input + estimate_tokens(messages[usage_messages_len:])`（:148-154）。
docstring 标注「借鉴 Claude Code `tokenCountWithEstimation` 为 canonical 口径」（:128-129）。

**基线失效条件**（:137-138、:148-153）：无基线，或 `len(messages) < usage_messages_len`（历史被压缩替换后变短）→ 全量兜底。

基线由 runner 提供与维护：

- 字段 `self._usage_baseline: Optional[Tuple[int,int]]`（`streaming/runner.py:454-463`），
  注释标明两个失效条件：auto_compact 替换历史、suppress_tools 终答不更新（:461-462）；
- 写入（:1867-1872）：`total_in = input + cache_read + cache_creation`（:1854-1858），
  `if not suppress_tools and total_in > 0` 才更新（:1869-1870）——
  **suppress_tools 调用带 `tools=[]`（:1681-1684）导致 total_in 偏小，故不更新基线**；
- 消费：microcompact 门控（:915-920）与回合末 compact 阈值（:1297-1302）；
- 压缩后置 `None`（:1340）。

（`self._round_chars_base` 属 `ProgressTicker` 进度估算（:264-301），与压缩估算无关。）

### 4. 摘要输入预算：随窗口动态推导

`summary_input_budget`（:195-215）：

```
output_reserve = summary_output_cap(summary_max_tokens) + _BUDGET_WRAPPER_RESERVE(2000)
if 窗口 None 或 ≤ reserve:  兜底 _SUMMARY_INPUT_TOKEN_BUDGET = 100_000
else:                      int((window − reserve) * _BUDGET_ESTIMATE_SAFETY)   # 0.85
```

- 常量：`_BUDGET_WRAPPER_RESERVE = 2000`（:185）、`_SUMMARY_INPUT_TOKEN_BUDGET = 100_000`（:181）、`_BUDGET_ESTIMATE_SAFETY = 0.85`（:186）；
- 注释：「×0.85 吸收 ÷4 启发式的估算误差」（:183-184）；
- docstring 举例（:201-206）：200K 窗口/默认输出 ≈ 160K；128K ≈ 99K；200K 窗口/131072 输出 ≈ 57K；
- 调用点：`runner.py:1327-1333`（传 `config.context_window, config.max_tokens`）。

### 5. 摘要输出下限 10000（thinking 型模型）

`_SUMMARY_MAX_TOKENS_FLOOR = 10_000`（:245）；`summary_output_cap = max(FLOOR, 配置值)`（:189-192）。
注释记着实测（:239-244）：「thinking 型模型（glm-5.3 等）的 thinking 块**共享输出预算**——
实测 4000 会被思考全文耗尽、正文 0 输出（stop_reason=max_tokens），10000 是实测安全下限」。

### 6. 摘要调用显式剥离思考深度

`auto_compact`（:892-901）与 `aauto_compact`（:927-935）都传 `thinking_depth="auto"`（:898-899、:934），
注释：「摘要显式剥离思考深度：机械转写不吃深度思考」。

### 7. 瘦身转录：剥注入对、截工具结果、头尾 1:3

- 设计注释 :158-167；常量 `_TOOL_RESULT_CHARS = 400`、`_TOOL_INPUT_CHARS = 200`（:169-170）；
- `_is_injected_pair`（:626-642）：识别 `<system-reminder>` user + 紧随 "Noted" assistant 对，跳过；
- `_render_message`（:645-682）：thinking 跳过（:663-664）、image → `[图片]`（:665-666）、
  tool_use 入参截 200（:671-673）、tool_result 截 400（:681）；
- `_render_for_summary`（:685-728）：`head_tokens = budget // 4`（:702，头尾 1:3），
  按平均密度映射字符位置（:719-723），中段省略标记（:726）。

### 8. 空摘要抛错拒绝落库

`_extract_summary`（:942-959）：正文为空时 `raise RuntimeError("压缩摘要为空…拒绝落库空摘要")`。
docstring（:945-948）：手动压缩转 502，自动压缩本轮不发生、下轮重试——
**宁可让本轮失败，也不把空摘要当事实落库**（ADR-0026 的「冻结为事实」前提是摘要有内容）。

### 9. transcript 写入

`transcript_dir.mkdir(exist_ok=True)`（:832，**非 `parents=True`、不递归**）；
文件名 `transcript_{int(time.time())}.jsonl`（:833）；`open(path, "w")` **无 encoding**（:834）。
（配合 ADR-0081 §8：目录由宿主注入 `compact_transcript_dir`，避免触发 FileWatcher 回路。）

### 10. `compact_threshold` 与 `context_window` 是独立字段

- `compact_threshold: int = 160000`（`types.py:439-440`），注释：「阈值由 caller 传入 = `model.context_window × 0.8`；
  此处为硬编码兜底」；
- `context_window: Optional[int] = None`（:444），注释（:441-443）：「摘要输入预算推导用……None 时用保守兜底（对齐 128K 端点）」；
- 两者**不联动**——threshold 不随 context_window 自动推导，由宿主 caller 负责传入。
- 旧路径 `RuntimeConfig.token_threshold = 100000` 硬编码（`runtime.py:36`、`config.py:223`）。

## 后果

- **误差方向固定为「偏高估」**：宁可提前压缩，不撞硬上限。这是所有阈值设计的前提。
- **估算与真实计费有量级差**：÷4 启发式对英文尚可，对中文偏保守；×0.85 与 usage 基线是两级补偿。
- **图片估算依赖前端压缩规格**：`(1600*1200)//750 + 200` 假设「最长边 1600px」——
  若前端压缩规格变更（ADR-0034），此常量须同步。
- **验证**：
  - `tests/test_compact.py`：`TestEstimateTokens`（ASCII 快路径与旧公式一致、**CJK 每字 1 token**、
    图片按像素非 base64、image 块渲染为占位）、`TestEstimateTokensWithUsage`（基线+增量 / 无增量 / 无基线 / 历史变短）、
    `TestMicrocompactEstimatedTokensParam`、`TestSummaryInputBudget`（None 兜底 / 声明窗口放大 / 大输出收缩 /
    非法窗口 / 预算随摘要窗口扩张）、`TestRenderForSummary`（跳过注入对、tool_use/result 渲染与截断、
    窗口兜底头尾、英文转录远大于旧字符窗口）、`TestAutoCompact`（接受 str transcript_dir、
    摘要请求用转录与结构化 prompt、摘要 max_tokens 跟随配置且有下限）。
    **未覆盖**：空摘要抛错、`thinking_depth="auto"`;
  - `tests/test_stream_usage.py`（docstring 定义归一化契约 `input + cache_read + cache_creation == 总输入`）：
    Anthropic message_start/delta 携带 usage、OpenAI 仅 usage chunk 转 message_delta、
    **MiniMax `cached_tokens_details` 归一化**、显式 Anthropic 风格缓存字段透传、无缓存端点报全量输入、
    finish chunk 合并 usage 与 stop_reason、OpenAI usage None 透传、runner 记录缓存命中率;
  - `tests/test_compact_transcript_dir.py`：注入目录优先 / 回退 / 压缩标记重注入与 round_start /
    清理 id 跨循环累积 / 回合末压缩在 done 之前。
