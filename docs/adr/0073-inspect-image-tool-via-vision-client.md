# ADR-0073: 宿主工具 `inspect_image`——把图片交给视觉模型换文字评价（而非改 planify 核心循环）
- 状态：已接受（2026-12-21 二次修订：全局注册，普通对话与数字员工均可用）
- 日期：2026-12-07


数字员工与普通对话都需要「看」磁盘上的图片（员工：自己产出的方法示意图、图表；普通对话：建官网要参考的截图、产物图）。新增宿主工具 `inspect_image(path, question)`：在宿主侧把图片交给已配置的视觉模型，把**文字评价**返回给调用者。**不改** planify 的 `tool_result` 通道。

## 背景：为什么员工看不见图

`planify/streaming/runner.py` 的工具结果只走字符串通道：

```python
results.append({
    "type": "tool_result",
    "tool_use_id": tool_use_id,
    "content": output_str,          # ← 永远 str
    "is_error": is_error,
})
```

其上方注释明确这是**有意约束**：`is_error` 与 web 端 DB 回放块同形同序，跨轮请求逐字节一致，**prompt 前缀缓存不被回放差异打断**。

宿主的视觉能力存在于别处：`doclens/vision_client.py`（OpenAI-compat / Anthropic 双协议统一入口，供 `vision_worker` 文档转写与 `diary_worker` 照片描述使用）+ `config.py` 的 `vision_protocol` / `vision_api_key` / `vision_model` / `vision_base_url`。**这些通道不经过对话运行时**。

结果：图片能落盘成产物（PNG 是既有能力，结局卡已渲染缩略图墙），但员工与评审员都**读不到图里的内容**——`read_file` 读 PNG 只吐二进制垃圾。论文一（PaperBanana）的 Critic 闭环、四维评测全部建立在「看图」上，此路不通则方法示意图的员工形态不成立。

## 决策

新增 `doclens/vision_tools.py`，与 `kb_tools.py` / `grep_tools.py` 同构（`build_vision_tools` 返回 `(tools, handlers)`，`agent_integration.py` 注册）。工具内部：读文件 → `vision_client.encode_image` → `vision_client.call_vision` → 返回文字评价。

不变量：

- **只读**：不写任何文件，不进 `is_writing_tool` 的写入语义（员工写入边界不因此扩大）。
- **路径边界**：相对路径先按 workdir、再按 artifact_dir 解析（与 `validate_delivery_declaration` 同口径），解析后必须在 workdir 之内，越界一律拒绝；扩展名白名单（`.png/.jpg/.jpeg/.webp/.gif/.bmp`）。
- **失败不静默**：视觉端点失败返回可读文本并明示「不要据此判断图片质量」；`vision_api_key` 未配置返回配置指引——**绝不把「调用失败」伪装成「图没问题」**。
- **返回带出处与免责**：标注评价来自视觉模型转述，不是员工自己看到的画面。
- **rubric 不焊进工具**：工具只做「图 → 文字」，评什么由调用者的 `question` 决定；四维标准写在员工 `review_criteria` 与评审技能里（配置级可改，不动代码）。

## Considered Options（被否方案）

- **改 planify 让 `tool_result` 支持图像块**：真正的视觉闭环，但动的是核心循环。代价：① 需给工具加「返回图像」的能力标识并限定生效范围；② content 从 `str` 变为 `str | list[dict]`，要重新审视「跨轮请求逐字节一致」的 prefix cache 约束；③ 风险外溢到**所有会话**（不只是数字员工）。收益集中在一个新员工，不划算。
- **员工用 bash 直接调视觉 API**：员工自管 key / base64 / 错误重试，是给自驱循环增加失败面；且绕开宿主已封装好的双协议分流。
- **不给员工看图能力，退到 generate-and-select**：论文作者的实际用法（「we generated multiple candidates and manually selected the best one」），可作兜底，但员工价值降为「出候选 + 人工挑」，且评审无法对图像质量把关。
- **把 rubric 固化进工具（专用评审工具）**：本轮实测已证明评价重点会变（即梦文字渲染短板导致「变量必须花体斜体」这条标准要删），工具越薄改动越省。
- **塞进 `kb_tools.py`**：`inspect_image` 不查索引、不属知识库职责，混进去污染模块边界。

## Consequences

- 新增 `doclens/vision_tools.py`（`INSPECT_IMAGE_TOOL` schema + `build_vision_tools` + `handle_inspect_image`）；`agent_integration.py` 在 grep 工具注册后追加注册。
- 员工配置 `tools_allow` 加 `inspect_image`；评审技能用它看图，工作技能用它自筛候选。
- **修订（2026-12-15）**：`inspect_image` 已不全局注册，改为员工派活时注入（`employee_runner.build_vision_injection`）。注入的放行规则由 `resolve_tools` 统一管：白名单显式列出、**或白名单为空（= 全部授权，经 `INJECTED_TOOLS` 常量放行）**时注入，黑名单 / `FORBIDDEN_TOOLS` 仍可禁。起因：ADR-0134 的通用型员工 `tools_allow: []` 走「全部**已注册**工具」分支，注入型工具没注册就不在「全部」里——工蜂与评审拿不到看图通道，评审只能凭 prompt 元数据与像素统计间接判画面内容，编排者转而用 `read_file` 读 PNG 撑爆上下文（7861 定时任务 GLM 400 [1261]）。「能给的都给」必须覆盖注入型工具。
- **二次修订（2026-12-21）：改回全局注册**，撤销上条「不全局注册」的决定。原决策的前提「普通对话的模型本来就能直接看图」只对**用户上传的图片**成立（走 image block 进上下文）；模型主动读**磁盘上的图片文件**（建官网要参考截图、核对产物图）没有通道——`read_file` 拒绝二进制并指路 `inspect_image`，而工具表里没有它，模型只能派 `task` 子代理看图，子代理 LLM 一旦配额用尽（2026-12-21 真机：GLM 429 code 1310 周配额耗尽，两次均 round=1 失败）就彻底盲建。注册点：`agent_integration._stage_knowledge_base` 末尾，与 KB / grep 工具同走 `register_external_tools`，handler 以 workdir 为唯一根。**员工侧保留 `build_vision_injection`**但只覆盖 handler（按 `artifact_dir` 二级回退解析相对路径），schema 走 `runtime.tools` 常规白名单路径；`INJECTED_TOOLS` 清空为 `frozenset()`，`resolve_tools` 的注入放行分支保留给将来「只给员工、不给普通对话」的工具。工具描述明确「这是视觉模型的转述，不是你自己看到的画面」，与 `read_file` 二进制拒绝提示的指路一致。**同日补丁**：handler 现读 `CortexAgent._vision_config` 而非闭包捕获装配期 `kb_config` 快照，`apply_config` 先于 runtime 判空替换它——否则设置页切视觉预设后 `inspect_image` 仍打启动时的端点（真机：激活 MiniMax 后请求仍发往 GLM 并 429）。
- **视觉模型成为数字员工的依赖**：`vision_*` 未配置时工具返回配置指引，员工与评审须如实报告「未经视觉核验」（写进技能铁律），不得凭「调用成功」交付。
- 员工拿到的是**二手描述**，判断精度取决于视觉模型——链路形态与论文的 Critic（看图后输出文字批评）一致，但精度上限受限于视觉模型。
- 实测（2026-12-07，GLM-5.4-Pro 视觉预设）：结构化示意图 6 项全准；第二轮能读出花体变量、$\oplus$/$\otimes$、逐条箭头起止方向、图标题画进图里、框内词数（11 词判定准确），并**主动指出未被询问的设计缺陷**（红色箭头配色不一致、运算符悬空无含义、黄框孤立无连线）。
