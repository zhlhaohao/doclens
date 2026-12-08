# ADR-0122: API 客户端两套错误约定与 401 钩子盲区

- 状态：已接受（**401 盲区已知未修**）
- 日期：2026-12-08（**补记**——本篇记录现状与缺口）
- 关联决议：ADR-0113（chat SSE 契约——401 钩子与 SSE 超时）、ADR-0108（认证后端）、ADR-0014（MCP client）

> **为什么补记**：前端有**两套并存**的错误处理约定，且 5 个设置域客户端绕过统一 `request()`——
> **它们的 401 不触发跳登录**，登录态过期时用户会卡在设置页。这是真实的可用性缺口，零记录。

## 决策

### 1. 统一 `request()` 封装（主路径）

`src/api/client.ts:10-48`：

- `json` 选项自动序列化请求体；
- 非 2xx 抛 `ApiError(status, code, detail)`；
- **401 触发可注入钩子**——注释（:11-12）：
  「401 统一处理钩子：由 app.ts 注入（跳登录页）。**可注入以避免 client→app 循环依赖**」；
- **错误体非 JSON 时退化**（:41-44）：代理/网关返回 HTML 页时用 `statusText`、`code=unknown`——
  注释：「静默的是解析，不是错误本身」。

### 2. 五域客户端绕过 `request()`（缺口根源）

| 客户端 | 位置 | 自定义错误类 |
|---|---|---|
| `config.ts` | :23-56（另有 :34,46,64,87,95,105 多处直接 fetch） | `ConfigApiError(status, body)` |
| `mcp.ts` | :37-48,52,73 | `McpApiError` |
| `presets.ts` | :44-62 | `PresetsApiError` |
| `translate.ts` | :35-49（多一层 `error.code` / `detail.code` 映射） | `TranslateApiError` |
| `status.ts` | :12-27 | **抛裸 `Error`** |

**后果**：这些路径的 401 **不经过统一钩子**——不会跳登录页。
登录态过期时，用户在设置页操作会持续拿到 401（或被各客户端转成自己的错误类），界面无跳转也无统一提示。

### 3. 两套错误约定并存

| 约定 | 代表 | 形态 |
|---|---|---|
| **抛异常** | `request()` → `ApiError` | 通用路径 |
| **返回判别联合** | `fetchPreview`（`preview.ts:196-233`） | 「**不会抛异常**」，用 `notIndexed` / `outsideWorkdir` 标志 |

预览的判别联合是**有意的**：预览的「未索引」与「越权」是正常业务态，不是错误——
抛异常会让调用方用 try/catch 处理常规分支。

### 4. presets 的「200 + HTML 也当错误」

`presets.ts:56-60`：

> SPA fallback 会把未知 API 路径回 200+HTML——按错误处理，**防静默吞错**。

即：后端路由不存在时前端 SPA fallback 会返回 `index.html`（200），
若不校验 `Content-Type` 会把 HTML 当 JSON 解析或静默成功。

### 5. 解包无统一约定

- **api 层解包**：`mcp.ts:50-55`（取 `data.servers`）、`employees.ts:95-103`（取 `r.tools`）；
- **原样返回**：部分客户端把 `{ok}` 整个返回给调用方。

### 6. `request()` 无超时——由调用方自加

| 调用方 | 超时 |
|---|---|
| `ask.ts:10-28`（ask/respond） | 10s |
| `chat.ts:237-258`（stop / interject） | 5s |
| SSE 读静默超时（`client.ts:20-25`） | 45s（= 3 心跳周期，ADR-0113 §8） |

### 7. 挑战-响应登录的前端侧

`src/api/auth.ts:1-4` + `src/api/auth-crypto.ts:1-11`：

- 明文 PIN **不进请求体**（走后端 ADR-0108 的 `proof = HMAC(nonce, PBKDF2(PIN))`）；
- **Web Crypto 在局域网 http 下不可用**（`crypto.subtle` 要求 secure context），
  故内置**纯 JS PBKDF2 回退**——100k 迭代约 1-2s，注释：「登录低频，可接受」。

## 已知缺口

**401 钩子盲区**：5 个设置域客户端的 401 不触发跳登录。
**改法方向**（未实施）：让这 5 个客户端改用 `request()`，或在各自错误类构造时调用统一钩子。

## 后果

- **统一路径可靠**：`ApiError` + 401 钩子覆盖 chat / search / preview / files 等主链路。
- **设置页是盲区**：配置、MCP、预设、翻译、状态五个域的 401 不跳登录——
  登录态过期时用户会困惑（界面无跳转）。
- **`status.ts` 抛裸 `Error`**：丢失 status/code，调用方无法按状态码分支。
- **两套约定需要调用方自觉**：判别联合（预览）与抛异常（其余）并存，
  新增客户端需明确选哪套。
- **验证**：`tests/api.spec.ts`、`tests/api-auth.spec.ts`、`tests/api-client-sse-signal.spec.ts`、
  `tests/client-401.spec.ts`、`tests/api-preview.spec.ts`、`tests/api-files.spec.ts`、
  `tests/api-status.spec.ts`、`tests/config-api.spec.ts`、`tests/api-diary.spec.ts`、
  `tests/api-documents.spec.ts`。
  **5 个绕过 `request()` 的客户端的 401 行为无测试**（缺口无防护）。
