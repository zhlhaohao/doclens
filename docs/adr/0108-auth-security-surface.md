# ADR-0108: 认证安全面——挑战-响应、限速、密码与登录会话的存储分离

- 状态：已接受（**明文登录兜底路径保留，安全边界是软的**）
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0001（Web GUI 密码登录设计）、ADR-0004（登录闸门按来源 IP 判定）、ADR-0102（auth 中间件必须最外层）

> **为什么补记**：ADR-0001/0004 覆盖了「闸门何时生效」，但**挑战-响应机制、限速策略、
> 密码与登录会话的存储分离**零 ADR。`auth_challenge.py` 的 docstring 自称「安全边界（如实，ADR 记录）」
> ——但 docs/adr/ 里**没有对应篇**，这句话在 2026-12-08 之前是空指。

## 决策

### 1. 挑战-响应登录（`auth_challenge.py`）

流程（模块 docstring :1-13）：

1. 客户端请求挑战 → 服务端签发一次性 `nonce`（记录来源 IP + TTL）；
2. 客户端计算 `proof = HMAC-SHA256(nonce, PBKDF2(PIN, salt, iterations))`
   （salt / iterations 来自存储哈希，本就公开无害）；
3. `POST /api/auth/login { proof, nonce }`——服务端对存储哈希做**同型 HMAC** 比对。

参数：`NONCE_TTL_S = 120`（:23）、`_MAX_PENDING_PER_IP = 8`（:25，超量先淘汰最老的）。

**安全边界（如实，docstring :10-12）**：

> 抓包者拿到 `HMAC(nonce, x)`——nonce 一次性故不可重放；还原 PIN 需离线爆破 PBKDF2（10^6 × 100k 迭代）。
> 会话 Cookie ……

即：防**重放**，不防**离线爆破**（PIN 只有 6 位数字，10^6 空间）。

### 2. nonce 校验通过才删除（AP-25）

`auth_challenge.py:59-77`：

> 校验通过才删除（AP-25：原先先 pop 后验，**错 IP / 过期提交也会把 nonce 烧掉**）

现行：过期条目清掉防滞留（:72），但**错 IP 提交不删 nonce**（:76 的 pop 只在校验通过后）——
否则攻击者可以用错误 proof 反复烧掉合法用户的 nonce（DoS）。

nonce 表是**内存态**，重启即失效（所有在途挑战作废）。

### 3. 限速：内存态、按 IP、5 次失败锁 300s

`auth_rate_limit.py:11-13`：

- `MAX_FAILURES = 5`、`LOCK_SECONDS = 300`；
- `LOGIN_DELAY_S = 0.3`——登录接口**统一人为延时**（成功/失败一致），防时序侧信道；
- **不解析 `X-Forwarded-For`**（:4 注释：「LAN 直连场景，防伪造；反向代理后会连坐，属已知取舍」）——
  反向代理后所有请求同 IP，一次爆破会锁住所有人（已知取舍）。

限速状态是**内存态**——重启清零，多进程不共享。

### 4. 密码存储：全局 `.env`，每请求重新解析

- 密码哈希存**全局** `.env`（`web_password_hash`），PBKDF2-SHA256 100k 迭代 + 16 字节盐（`auth_password.py:12-15`）；
- **每个 API 请求都重新解析 .env**（`auth_middleware.py:54` → `auth_credentials.has_password`）——
  取舍：设/清密码**即时生效**，无需重启；代价是每请求一次文件 IO（可接受）。

### 5. 登录会话存 sessions.db —— **跟随 workdir**

登录会话存 `auth_sessions` 表（`sessions_store.py:290-295`），而 sessions.db 在**工作目录**下。

**后果：切换工作目录 = 全员登出**。这是「密码全局、会话按 workdir」的必然结果——
每个知识库有独立的登录态。这条从未成文，但它是实际行为。

### 6. 滑动续期节流：剩余 <23h 才写库

`sessions_store.py:298-299,444-449`：`_AUTH_TOUCH_REFRESH_THRESHOLD = 23h`——
每次请求都续期会写爆 sessions.db，故只在剩余不足 23h 时才写。

### 7. Cookie 属性：httponly + samesite=strict，**无 secure**

`auth_middleware.py:23-30`。

`secure` 缺失是**有意为之**（LAN 明文 HTTP 场景下设 `secure` 会让 Cookie 完全不生效），
但代码里**没有注释说明**，容易被当成疏漏修掉——本 ADR 补上这个说明。

### 8. 改密吊销全部会话，并为操作者重签

`api/auth.py::update_password`：改密成功后**吊销所有现有会话**（除操作者自己重签的那个）。

### 9. 闸门生效条件（ADR-0001/0004 已定，此处补充边界）

`auth_gate.py:23-41`：来源 IP 非环回 **且** 已设密码才启用；按 **peer IP** 判定（不按 Host）；
**无法解析的 IP 按非环回处理**（fail-closed，:23-33）。

## 已知缺口

### 明文登录路径仍保留（安全边界是软的）

`api/auth.py:112-122` 的 `_verify_login_credential` 有 `body.password` **明文兜底**：

```python
return auth_credentials.verify(body.password or "")
```

即挑战机制**不是强制的**——客户端仍可直接发 `{"password": "123456"}`。
挑战机制的价值在于「抓包不可重放」，但明文路径让这个价值可被绕过（攻击者只需用明文端点）。
**安全边界是软的**，这是当前的实际状态。

### `set_password_hashed` 接受客户端预哈希

`auth_credentials.py:66-77`：服务端接受客户端已哈希的值——
好处是明文 PIN 不经服务端；代价是**服务端无法校验 6 位格式**（客户端可以提交任意哈希）。

### 无 `secure` Cookie 属性

见 §7——LAN 明文 HTTP 下的有意取舍，但无注释保护。

## 后果

- **防重放但不防爆破**：6 位 PIN 的 10^6 空间 + PBKDF2 100k 迭代，离线爆破成本可接受。
- **限速是单进程内存态**：重启清零；多 worker 进程不共享限速状态（各算各的）。
- **反代后连坐**：不解析 X-Forwarded-For 的已知代价。
- **切换工作目录全员登出**：密码全局、会话按 workdir 的必然结果。
- **明文兜底让挑战机制可绕过**：这是最需要留意的一条——若要真正强制挑战，需移除明文路径
  （会破坏旧客户端，需评估）。
- **验证**：`tests/test_auth_challenge.py`。
  **`auth_rate_limit.py` / `auth_credentials.py` / `auth_middleware.py` 无对应测试**（覆盖缺口，CLAUDE.md:175 只列了 challenge）。
