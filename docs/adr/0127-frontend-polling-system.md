# ADR-0127: 前端轮询体系——统一 5s、metaOnly 轻量端点、退避上限 30s

- 状态：已接受
- 日期：2026-12-08（**补记**——本篇汇总）
- 关联决议：ADR-0028（断开续跑）、ADR-0067/0068（派活归属）、ADR-0037（运行情况面板）、ADR-0113（chat SSE）、ADR-0122（API 客户端）

> **为什么补记**：前端有 **8 处轮询**，间隔与终止条件各不相同但有共性（统一 5s、
> 不可见跳过、SSE 为主轮询兜底）。ADR-0028/0037/0067 各覆盖后端语义，
> **前端轮询体系本身无记录**——新增轮询时无据可依。

## 决策：轮询清单

| 位置 | 间隔 | 终止条件 | 特殊处理 |
|---|---|---|---|
| `views/chat-view.ts:924-1017` generating 轮询 | **5s** | `generating=false`、切会话或离开 focus | 每 **2 周期（10s）** 拉完整 detail；items 数增长才刷新时间线 |
| 同上 `:952-956` trace 快照 | 每周期 | — | 有新步骤或思考变化才写 store（**diff 才写**） |
| 同上 `:897-921` 恢复重试 | **5s 起、倍增、上限 30s** | 恢复成功即停 | **不重复 POST /chat** |
| 同上 `:1035-1075` 派活卡 | 5s | 无进行中派活 | **签名比对**避免每 token 启停 |
| `components/mcp-servers-section.ts:323-378` | 5s | — | **视图不可见时跳过请求** |
| `components/about-dialog.ts:119-181` | 5s | 弹窗关闭即清 | ADR-0037 |
| `components/translate-dialog.ts:260-271` | 事件后兜底 | — | **SSE 为主，轮询失败忽略** |
| `watch-stream.ts`（原 5s 轮询） | — | — | **已改 SSE**（见 §3） |

### 1. `metaOnly` 轻量端点

`src/api/sessions.ts:79-86`：只取 `generating` 标志，**不搬全量条目**——
5s 轮询用轻量端点判断「还在跑吗」，需要详情时才拉完整 detail。

### 2. 派活查询 404 直接抛出

`src/api/employees.ts:198-200`：404 由调用方停止轮询（派活已不存在）。

### 3. watch 已从 5s 轮询改为 SSE

`src/watch-stream.ts:1-13,48-70`：

- **3s 定长重连**（非退避）；
- 以**连接起点时间戳**过滤「新变化」，防首推快照重复触发刷新。

**与 chat SSE 的容错策略不同**：chat 用 45s 读静默超时 + `reader.cancel`（ADR-0113 §8），
watch 用 3s 重连循环——两条 SSE 通道的策略差异是刻意的（watch 是长驻状态流，chat 是回合制）。

### 4. 回前台/联网即触发重连机会

`chat-view.ts:579-581,872`：监听 `visibilitychange` / `pageshow` / `online`——
移动端切后台会挂起连接，回前台时给一次立即重试机会（ADR-0028 管后端续跑）。

### 5. 文件名搜索服务端化（性能决策）

`src/api/documents.ts:1-7,33-34`：旧方案进 files 页拉全量（**285k 库 79MB / 16s+**），
现 SQL LIKE 下推只回 top N（还顺带动态 import client）。

## 后果

- **5s 是事实标准**：新增轮询应沿用，除非有明确理由（退避类用 5s 起倍增上限 30s）。
- **不可见跳过是优化惯例**：视图不可见时跳过请求（mcp-servers-section 是范例）。
- **SSE 优先、轮询兜底**：有 SSE 的通道（chat / watch / translate）轮询只作兜底，失败可忽略。
- **diff 才写 store**：trace 快照、派活卡签名都是「比对后无变化不写」——避免无谓重渲染。
- **验证**：`tests/chat-view-session.spec.ts`、`tests/chat-flow.spec.ts`、
  `tests/employee-timeline.spec.ts`、`tests/watch-*.spec.ts`。
  **轮询的终止条件与不可见跳过无专门测试**。
