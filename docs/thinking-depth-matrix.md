# 思考深度档位 × 预置模型实测矩阵

> 实测日期：2026-12-15 ～ 2026-12-16 · 对应代码：`planify/core/llm/types.py`（`THINKING_DEPTHS` / `THINKING_BUDGET_TOKENS`）、`planify/core/llm/anthropic_provider.py::_request_kwargs`、`doclens/agent_integration.py::_stage_env`、`doclens/web_v2/employee_runner.py::_make_provider`。
>
> 结论随模型版本和服务端策略漂移——**这是快照不是契约**。端点升级后请按文末「复现方法」重测。

## 1. 问题

设置页「思考深度」档位（`PLANIFY_THINKING_DEPTH`：auto / off / low / medium / high）对当前 `~/.doclens/model_presets.json` 里的 9 个 LLM 预设（去重后 6 个端点）是否真的生效？不传参（auto）时各模型实际落在哪一档？

## 2. 代码链路（离线验证，全部通过）

| 环节 | 位置 | 行为 |
|---|---|---|
| 参数构造 | `anthropic_provider.py:136-152` | `high` → `thinking={enabled, budget 16384}` + `output_config={effort: high}`，`max_tokens` 叠加 budget；`off` → `thinking={disabled}`；`auto` → 不发任何参数 |
| OpenAI 端 | `openai_compat_provider.py:372-378` | `off` → `reasoning_effort="none"`；low/medium/high 直传；auto 不发 |
| 热更新 | `planify/core/runtime.py:212-223` | `update_llm_config` 先落 config 再重建 Provider |
| 员工级覆盖 | `employee_runner.py:1194-1203` | 员工 `thinking_depth` 直传 `create_provider`，覆盖全局 |
| SDK 实际 body | 离线 mock `Messages.create` | 收到 `output_config={'effort': 'high'}` + `thinking={'type': 'enabled', 'budget_tokens': 16384}` |

链路本身正确。问题在端点侧。

## 3. 结果

### 3.1 思考字符数（标准推理题，min–max，流式 `thinking_delta` 累计）

| 模型 | off | low | medium | high | auto（不传参） |
|---|---:|---:|---:|---:|---:|
| GLM-5.4 | 0 | 0–55 | 3.4k–4.1k | 6.4k–6.6k | 6.5k–12.7k |
| GLM-5.3-Flash | 0 | 0.8k–1.7k | 1.5k–3.9k | 10.5k–20.0k | 3.4k–12.9k |
| Kimi-k3.1-pro | 400 | 1.1k–1.8k | 3.7k–4.3k | 3.2k–3.5k | 6.6k–9.5k |
| MiniMax-M4 | 400 | — | — | 3.2k | 1.5k–6.1k |
| MiniMax-M3.1-Flash | 400 | — | — | 4.7k | 4.2k–5.7k |
| DeepSeek-Flash | ≈0 | — | — | 0.5k | 0.5k–2.0k |

### 3.2 总输出 tokens（含思考 + 可见正文，每档 2 次平均）

| 模型 | off | low | medium | high | auto |
|---|---:|---:|---:|---:|---:|
| GLM-5.4 | 670 | 753 | 1458 | 5710 | 5704 |
| GLM-5.3-Flash | 874 | 918 | 1500 | 6026 | 6128 |
| Kimi-k3.1-pro | 400 | 665 | 1570 | 2083 | 6096 |
| MiniMax-M4 | 400 | 1377 | 1080 | 1558 | 1598 |
| MiniMax-M3.1-Flash | 400 | 1481 | 1258 | 1186 | 2388 |
| DeepSeek-Flash | 1832 | 1416 | 1030 | 950 | 1188 |

### 3.3 耗时（秒，每档 2 次平均）

| 模型 | off | low | medium | high | auto |
|---|---:|---:|---:|---:|---:|
| GLM-5.4 | 10.8 | 17.9 | 24.6 | 69.2 | 83.2 |
| GLM-5.3-Flash | 12.4 | 14.1 | 19.4 | 52.2 | 54.8 |
| Kimi-k3.1-pro | — | 13.4 | 29.4 | 38.7 | 104.2 |
| DeepSeek-Flash | 7.3 | 5.5 | 4.2 | 3.8 | 4.9 |

### 3.4 档位是否生效

| 模型 | off | low | medium | high | auto 落点 |
|---|---|---|---|---|---|
| GLM-5.4 | ✅ | ✅ | ✅ | ✅ | ≈ high |
| GLM-5.3-Flash | ✅ | ✅ | ✅ | ✅ | medium ~ high |
| Kimi-k3.1-pro | ❌ | ✅ | ✅ | ⚠️ 不比 medium 深 | **高于 high** |
| MiniMax-M4 | ❌ | ⚠️ | ⚠️ | ⚠️ | 与显式档无差别 |
| MiniMax-M3.1-Flash | ❌ | ⚠️ | ⚠️ | ⚠️ | 与显式档无差别 |
| DeepSeek-Flash | ⚠️ | ⚠️ | ⚠️ | ⚠️ | 思考量极低，档位无意义 |

图例：✅ 思考量随档位变化 · ⚠️ 接受参数但思考量无变化 · ❌ HTTP 400 拒绝 · `400` = 请求被拒 · `—` = 未测。

### 3.5 400 原文

| 端点 | 档位 | 错误信息 |
|---|---|---|
| Kimi `k3.1-pro` | off | `K3.1 Pro does not support disabled thinking mode. Please enable thinking and try again, or choose another model` |
| MiniMax `MiniMax-M4` / `MiniMax-M3.1-Flash` | off | `invalid params, model "<id>" requires adaptive thinking; thinking.type="disabled" ...` |

### 3.6 Kimi budget 梯子（定位 auto）

| thinking.budget_tokens | 思考字符数 |
|---|---:|
| 2048（low） | 1.1k–1.8k |
| 8192（medium） | 3.7k–4.3k |
| 16384（high） | 3.2k–3.5k |
| 32768 | 3.6k–5.3k |
| 65536 | 4.0k |
| 不传参 | **6.6k–9.5k** |

显式 budget 给到 64k 仍不及不传参。难题对照（`n² + 19n + 91` 完全平方数）方向一致：不传参 6.5k–8.6k vs high 4.0k–5.1k。

## 4. 结论

1. **GLM-5.4 / GLM-5.3-Flash：完全生效。** 思考量随 off < low < medium < high 单调递增，`off` 省 85–88% token。GLM-5.4 的 auto = high（默认即最深）；GLM-5.3-Flash 的 auto 在 medium~high 之间波动，要深思考应显式选 `high`。
2. **Kimi-k3.1-pro：low/medium/high 生效但曲线异常。** high 不比 medium 深，budget 加到 64k 也压不过 auto——auto 是独立的最深档。要最省选 low，要最深选 auto。
3. **MiniMax-M4 / M3.1-Flash：不生效。** 接受 `thinking` + `output_config` 但思考量与档位无关（1.5k–6k 随机）。`docs/doclens-config-parameters.md` 原注释「DeepSeek/MiniMax 忽略 budget 只认 effort」与实测不符——两家对 effort 也不响应。
4. **DeepSeek-Flash：不生效且思考量极低。** 所有档位 0.5k–2.0k；`off` 的 `thinking={disabled}` 被当未知字段丢弃。
5. **`off` 档在 Kimi / MiniMax 三个端点是硬错误**，与 `types.py:9-11` 预见一致。这些预设下选 `off` 会整轮对话 500。
6. **auto ≠ 按题自适应。** 至少 GLM / Kimi 不传参就是固定最深档，简单题（17×23）与推理题的思考量比例一致，不会因简单题少想。

## 5. 选型建议

| 目标 | GLM-5.4 | GLM-5.3-Flash | Kimi-k3.1-pro | MiniMax / DeepSeek |
|---|---|---|---|---|
| 省 token | `low` 或 `off` | `low` 或 `off` | `low` | 档位无影响，换模型 |
| 最深思考 | `high` 或 `auto` | `high` | `auto` | 档位无影响，换模型 |
| 禁止 | — | — | `off`（400） | `off`（MiniMax 400） |

## 6. 附带发现：非流式调用的超时盲区

第二轮首次跑时 GLM-5.4 `auto` 非流式 `messages.create` **挂起 20+ 分钟**。`planify/core/llm/timeouts.py` 的 `read=300s` 是**字节间隔**超时，服务端长时间思考期间 SDK keepalive 持续有字节，永不触发。主对话走 `stream()`，有 delta 到达即重置，影响小；`compact` 等非流式路径理论上会踩到。复现：`provider.chat()` + 难题 + `thinking_depth=high`。

## 7. 复现方法

脚本与原始数据在 `.doclens/tmp/01M9X1C5XBK44NBX52PMEVJ8D1/`（临时目录，可能被清理）：

- `probe_depth.py` — 第一轮：简单题 × 5 档，测端点是否接受参数
- `probe_depth2.py` — 第二轮：推理题 × 5 档 × 2 次，测 output_tokens（非流式，有超时盲区）
- `probe_m4.py` — MiniMax-M4 补测（流式 + 线程硬超时）
- `probe_noparam.py` — 第三轮：流式统计 thinking_chars，auto 定位 + Kimi budget 梯子，结果落 `results3.jsonl`
- `plot.py` / `plot_noparam.py` — 两张图

重测要点：用 `anthropic` SDK 直连（`from anthropic import _base_client; httpx = _base_client.httpx2`，Timeout 必须与 SDK 同源）；**用流式**并在线程外层加硬超时；每档至少 2 次，取 min–max 而非单值。
