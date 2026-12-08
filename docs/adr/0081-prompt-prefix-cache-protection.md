# ADR-0081: prompt 前缀缓存保护——清理推迟、注入只放稳定部分、三断点

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地于 2026-09~11，本篇事后记录）
- 关联决议：ADR-0026（压缩即事实）、ADR-0040（逐字骨架）、ADR-0056（回合末自动压缩）、ADR-0078（技能清单只放 description）

> **为什么补记**：「历史中段任何单点突变会使突变点之后的全部前缀缓存失效并按全价重算——双倍代价」
> 这条核心取舍散落在 `compact.py` 与 `runner.py` 的注释里，是 planify 压缩/注入设计的隐含前提。
> ADR-0026 讲落库、0040 讲骨架、0056 讲时机，都没讲「为什么要忍着不清理」。

## 背景

国产兼容端点（GLM / MiniMax 等）采用**整体前缀匹配**的 prompt 缓存：命中要求前缀逐字节相同。
这与 Anthropic 的显式 `cache_control` 断点机制不同——后者可以精确定位缓存边界。

后果是：历史中段任何单点突变（哪怕只是把一个旧 tool_result 换成 `"[cleared]"`），
都会使**突变点之后的全部内容**缓存失效并按全价重算——**双倍代价**。
而保留旧 tool_result 的成本只是缓存命中价。

于是「及时清理上下文」与「保护前缀缓存」直接冲突。

## 决策

### 1. microcompact 推迟到逼近 auto_compact 阈值（0.8 门控）

`MICROCOMPACT_GATE_RATIO = 0.8`（`compact.py:747`），注释（:741-746）：

> 整体前缀匹配的提供商（GLM / MiniMax 等国产兼容端点）上，历史中段任何单点突变都会使突变点之后的全部内容
> 缓存失效并按全价重算——双倍代价；而保留旧 tool_result 的成本只是缓存命中价。
> 因此清理推迟到逼近 auto_compact（0.8）时才发生，**小/中上下文保持前缀绝对稳定**。

门控实现：`if effective < min_estimated_tokens: return []`（:782-789）。
runner 调用点注释：「缓存友好：清理推迟到逼近 compact 阈值（默认 80%）才触发，
避免历史中段单点突变打废整体前缀缓存（国产端点双倍代价）」（`runner.py:921-929`），
传 `min_estimated_tokens=int(compact_threshold * gate_ratio)`。

### 2. keep 从 3 提到 10

`MICROCOMPACT_KEEP_DEFAULT = 10`（:739），注释：「原 3 个。保留越多，前缀变动越少，
对大模型 prompt 前缀缓存越友好；体积控制主要靠 auto_compact 兜底」（:737-738）。

（**残留瑕疵**：:804 注释仍写「不参与"最近 3 个"计数」，与 keep=10 不一致。）

### 3. 豁免 `{"task"}`：子代理摘要是主代理的汇总原料

`MICROCOMPACT_EXEMPT_TOOLS = frozenset({"task"})`（:735），注释（:731-734）：
task（子代理）结果是主代理汇总用的最终摘要，并发派出 N 个后下一轮会把排在前面的清成 `"[cleared]"`，
主代理丢失大部分子代理产出（summarize-files 并发模式实测踩中）。

豁免项不参与计数（`cleanable = [p ... not in MICROCOMPACT_EXEMPT_TOOLS]`，:805-808）；
只清 `len(content) > 100` 的 str 结果（:814）——短内容不值得为它破坏前缀。

**返回值 = 实际被清理的 tool_use_id 列表**（`-> List[str]`，:750-756、:812-817），
docstring：「调用方可持久化以在回放侧重放同一清理」（:778-780）——这是 ADR-0026「压缩即事实」的框架侧契约。

### 4. 头部注入只放稳定部分

`_inject_head_context`（`runner.py:495-565`）三部分，docstring 明确「**已加载 skill body 不放这里**」（:496-503）：

| 部分 | 稳定性 | 位置 |
|---|---|---|
| ① skills descriptions 清单 | 「稳定：仅安装/卸载技能时变化；恒非空」（:511-512） | :513-521 |
| ② 全局 AGENTS.md | 稳定（minimal 变体跳过 :528-529） | :527-547 |
| ③ 临时文件指引 + `DIAGRAM_GUIDANCE` | 稳定（仅 default 变体注入 :552-557） | :552-557 |

`DIAGRAM_GUIDANCE` 常量（:84-99，注释 :78-83）：mermaid 三图型白名单 / matplotlib 出 PNG；
注入条件 `if session_id and not minimal`（:554-555，「交互式对话默认变体才注；minimal 有自己的出图规则，不叠加」）。

**marker 缺失必须补 `(no skills)`**（:559-565）——注释：「保证 marker 存在：否则
`_refresh_or_insert_context` 找不到旧消息，会每轮重复 insert 导致**历史无限增长**」（:562-563）。
`_refresh_or_insert_context`（:210-228）只在前 6 条找 marker（:218），找到则原位替换（:225），
否则 `insert(0)` + 补 "Noted."（:227-228）；`CONTEXT_MARKER` 定义在 :61。

### 5. 已加载 skill body 走尾部、按 marker 去重、每轮重注

`_inject_loaded_skill_bodies`（:588-619），docstring（:592-594）：
「按 `<loaded-skill name="...">` marker 去重：web 层每轮从 DB 重建历史（不含注入消息），故每轮重注；
若调用方复用返回的历史，marker 已在则跳过」。

- 按 `sorted(loaded_names)` 遍历（:599）——**确定序**，保证前缀稳定；
- `already` 判定（:601-608）——已注入则跳过；
- 尾部 append user + "Noted."（:611-619）。

### 6. 技能清单只放 description，body 延迟到 load_skill

`SkillLoader.descriptions()`（`skill_loader.py:300-340`）每条只输出
`- {name}: {desc} → 调用 load_skill("{n}") 获取详细指引`（:315-319）。
取舍点写在 runner 侧：「内容三部分（均稳定部分）……已加载 skill body 不放这里」（:500-502）。
技能正文可能上千 tokens（ADR-0041 的书籍技能可达 600–1500），全量进清单会让 system prompt 线性膨胀
且每轮变动——延迟到 `load_skill` 后尾部注入既省 token 又护前缀。

### 7. Anthropic 侧显式三断点

`_request_kwargs` docstring「含 prompt caching 断点」（`anthropic_provider.py:117`），三处装配（:123-128）：

| 断点 | 实现 | 语义 |
|---|---|---|
| system | `_system_blocks`（:339-344），`_EPHEMERAL = {"type": "ephemeral"}`（:337） | 系统提示整体稳定 |
| tools 表尾 | `_tools_with_cache_breakpoint`（:346-357） | 注释：「工具表整体稳定，在最后一个工具上打断点以缓存整个 tools 前缀」（:350）；server_tools 拼接后在 `payload[-1]` 打点（:352-356） |
| 末条 user 尾 | `_mark_cache_tail`（:359-390） | 注释：「返回拷贝，不修改传入的历史（cache_control 不随历史回传，每轮重打）。该断点把断点之前的全部前缀（历史 + 工具结果）写入/复用缓存」（:361-365）；倒序找第一条 user（:368）、str 与 list 两路（:373-388） |

命中率可观测：`runner.py:1851-1866` 日志「前缀命中率 N%」= cache_read / 总输入。

### 8. 压缩落盘目录由宿主注入（避免触发 FileWatcher 回路）

`RuntimeConfig.compact_transcript_dir: Optional[Path] = None`（`core/runtime.py:49-52`），注释（:50-51）：
「宿主（doclens）注入 `<workdir>/.cortex/transcripts`——`.cortex` 被索引器与 FileWatcher 排除，
避免压缩落盘触发 watch 回路、transcript 混入检索结果」。

runner 消费（:1315-1323）：注入优先，否则 `<workdir>/.transcripts`；
注释明示 `runtime.config.transcript_dir` 是文件路径「语义不符，勿用」（:1318-1319）。

## 后果

- **代价被推迟而非消除**：0.8 门控意味着 80% 之前上下文只增不减——体积控制靠 auto_compact 兜底（ADR-0056）。
- **注入位置稳定是硬约束**：头部三部分必须稳定、skill body 必须尾部且确定序、
  marker 必须恒存在——任一处松动都会每轮打废前缀或让历史无限增长。
- **回放侧要重放同一清理**：microcompact 返回 id 列表供宿主持久化，
  否则回放前缀与真实请求不一致（ADR-0026 的「微压缩跨轮分叉」痛点）。
- **验证**：
  - `tests/test_skill_body_cache_drift.py`（模块 docstring：「P0-1 web 路径 skill body 注入位置稳定」）：
    web 路径无孤儿 tool_result、注入后的 `round_start_index`、skill body 位置稳定、
    tool_result 回放逐字节一致、CLI 路径位置稳定、多工具轮前缀稳定、
    截断悬挂 tool_use、跳过注入与 user 消息、压缩回放第二轮前缀一致、带 skill body 的压缩回放;
  - `tests/test_compact.py`：`TestMicrocompact`（保留最近 N、task 豁免、短内容不清、默认 keep=10、
    `min_estimated_tokens` 门控、返回清理 id、无可清理返回空）;
  - `tests/test_compact_transcript_dir.py`（docstring 讲 FileWatcher 回路）：注入目录优先、
    回退 workdir、压缩标记重注入与 round_start、清理 id 跨循环累积、回合末压缩在 done 之前;
  - `tests/test_planify_injection.py`（10 例）：目录名注入/回退/覆盖、loader 幂等/异常 fail-open/未注册不加载、
    宿主注册内容与命名空间映射、宿主 loader 读两份 .env;
  - `tests/test_injection_ack.py`：通知默认无回执 / 开启有回执 / 收件箱同开关。
