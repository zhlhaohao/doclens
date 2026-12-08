# ADR-0124: 登录态与路由守卫——探测失败 fail-open、纯 JS PBKDF2 回退

- 状态：已接受（**fail-open 是有意的安全取舍**）
- 日期：2026-12-08（**补记**——本篇记录前端侧）
- 关联决议：ADR-0108（认证后端——挑战-响应/限速/存储分离）、ADR-0001（密码登录）、ADR-0004（按来源 IP 闸门）、ADR-0122（401 钩子盲区）、ADR-0123（路由骨架）

> **为什么补记**：ADR-0001/0004/0108 覆盖的是**后端**认证，前端侧零记录。
> 其中「**探测失败按免登录处理**」是一个未被记录的安全取舍（fail-open），
> 「纯 JS PBKDF2 回退」有明确 why（Web Crypto 在局域网 http 不可用）。

## 决策

### 1. 启动探测：需要登录且未认证 → 跳 login 且不启动主界面

`src/app.ts:148-152,183-212`：

```ts
if (s.required && !s.authenticated) {
  router.navigate("login");
  return;              // 不启动主界面
}
```

- 登录前**不启动**主界面的轮询与状态（`_mainStarted` 标志，:107）；
- auth `false → true` 后 `_startMain()` **幂等启动**（watch SSE + status）。

### 2. 探测失败按免登录处理（fail-open，有意）

`app.ts:195-198`：

```ts
} catch {
  // 探测失败按免登录处理（后端异常时不把用户锁在门外）
  actions.setAuthState({ required: false, authenticated: true });
}
this._startMain();
```

**取舍**：后端 `/api/status` 异常时**不把用户锁在门外**——前端照常启动主界面。

**安全边界（必须与 ADR-0108 合读）**：这只是**前端展示层**的 fail-open——
真正的闸门在后端 auth 中间件（ADR-0102 要求它最外层）。
前端放行不会让未授权请求通过；后端仍会 401，此时靠 401 钩子跳登录（ADR-0122 §1）。

**风险**：若后端 auth 中间件本身异常（而非 status 端点异常），前端会进入主界面但所有 API 都 401——
用户看到空界面而非登录页。属可接受（比锁死好），但需知道这条路径存在。

### 3. 401 钩子：可注入，避免循环依赖

`src/api/client.ts:11-14`（ADR-0122 §1）：`setUnauthorizedHandler(fn)` 由 `app.ts` 注入（跳登录）。
**可注入的设计理由**：避免 `client → app` 的循环依赖。

**盲区**：5 个设置域客户端绕过 `request()`，它们的 401 不触发此钩子（ADR-0122 §2）。

### 4. 纯 JS PBKDF2 回退（Web Crypto 不可用）

`src/api/auth.ts:1-4` + `src/api/auth-crypto.ts:1-11`：

- 明文 PIN **不进请求体**——走后端 ADR-0108 的 `proof = HMAC(nonce, PBKDF2(PIN, salt, iterations))`；
- **`crypto.subtle` 要求 secure context**，局域网 http（`http://192.168.x.x:7861`）下**不可用**；
- 故内置**纯 JS PBKDF2 回退**——100k 迭代约 **1–2s**，注释：「登录低频，可接受」。

### 5. diary 路由守卫：status 未返回时放行，事后补偿

`src/router/router.ts:34-45` + `app.ts:225-229`：

- `diary_enabled === false` → 重定向到 `files`（ADR-0030）；
- **`status` 未返回（`undefined`）时放行**，由 `_loadStatus` 事后补偿——
  注释理由：避免「status 迟到误弹走」。

### 6. 登录页全屏独占

`app.ts:285-305`（ADR-0123 §4）：不渲染 app-bar / activity-bar / tab-bar / reindex-dialog，
`login` 也不进 keep-alive 挂载集合。

## 被否决的方案

- **探测失败跳登录页**（fail-closed）——否决：后端异常时用户被锁在门外，无法自救。
- **等待 Web Crypto 可用**——否决：局域网 http 是主要部署形态（ADR-0001 的 LAN 场景）。
- **把 PIN 明文发后端**——否决：ADR-0108 的挑战-响应正是为避免明文传输。
- **diary 守卫在 status 未返回时拦截**——否决：status 迟到会把用户从 diary 误弹到 files。

## 后果

- **fail-open 只影响展示层**：后端闸门仍在（ADR-0102 auth 最外层），前端放行不等于授权通过。
- **PBKDF2 纯 JS 回退有性能代价**：100k 迭代 1-2s，但只在登录时发生。
- **401 钩子盲区**（ADR-0122）与本 ADR 的 fail-open 叠加：
  登录态过期 + 落在设置页 = 无跳转无提示。**这是两个已知缺口的交叉点**。
- **验证**：`tests/api-auth.spec.ts`、`tests/client-401.spec.ts`、`tests/router.spec.ts`。
  **`app.ts:195-198` 的 fail-open 路径与纯 JS PBKDF2 回退无专门测试**。
