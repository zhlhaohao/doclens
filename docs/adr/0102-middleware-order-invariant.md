# ADR-0102: 中间件顺序不变量——auth 最外层、GZip 最内层（AP-33）

- 状态：已接受
- 日期：2026-12-08（**补记**——决策于 2026-11，本篇事后记录）
- 关联决议：ADR-0043（工作目录热切换——swap 中间件的 503 语义）、ADR-0001/0004（登录闸门）

> **为什么补记**：这是全站最关键的一条**顺序不变量**——顺序错了会让未登录的 LAN 客户端在切换窗口内
> 拿到带目标路径的 503、401 永远不出现（信息泄露）。有两个守卫测试
> （`test_middleware_order.py` / `test_web_gzip.py`），但**决策本身零 ADR**，只在 CLAUDE.md:35 与代码注释。

## 背景

Starlette 的 `add_middleware` 是 `user_middleware.insert(0, ...)`——**后注册者在最外层、先执行**。
这个反直觉的语义让「注册顺序」与「执行顺序」相反，顺序错了不会报错、只会静默改变安全边界。

三个中间件各有诉求：

- **auth**：登录闸门，只拦 `/api/*`，豁免 `/api/health` 与 `/api/auth/*`；
- **swap**：工作目录热切换窗口内返回 503（ADR-0043），只拦 `/api/*`；
- **GZip**：压缩响应体。

## 决策

### 1. 执行顺序：auth（最外）→ swap → GZip（最内）

`doclens/web_v2/app.py:186-215` 的注册顺序是 **GZip → swap → auth**，
按「后注册者最外层」得执行顺序 **auth → swap → GZip**。

注释写明为什么 auth 必须最外（`app.py:208-210`）：

> `add_middleware` 是 `user_middleware.insert(0, ...)`，后注册者在最外层、先执行（AP-33）。
> **auth 必须在外层，否则切换窗口内未登录的 LAN 客户端会拿到带目标路径的 503，401 永远不出现。**

即：swap 的 503 响应体含目标工作目录路径——若 swap 在 auth 外层，未登录客户端会先撞 swap 拿到 503（泄露路径），
而 401 永远不会出现，登录闸门形同虚设。

### 2. GZip 注册在 swap/auth 之前 = 最内层

`app.py:186-190` 注释：

> **注册在 swap/auth 之前 = 最内层**……`/assets/*` 直通到路由层，仍经 gzip 压缩。

**为什么 GZip 必须在最内层**：auth/swap 只拦 `/api/*`，静态资源 `/assets/*` 不经过它们——
GZip 放最内层才能让静态资源也被压缩；若 GZip 在 auth 外层，被 auth 拦掉的 401 响应也会被压缩（无意义的开销），
且 401/503 的响应体本就该原样透传。

### 3. GZip 参数（实测依据）

`app.py:195-207`：

| 参数 | 值 | 理由 |
|---|---|---|
| `minimum_size` | 1024 | 小于 1 KB 不压（压缩头开销 > 收益） |
| `compresslevel` | 6 | **level 9 仅多省 0.5% 但慢 74%（实测 42ms vs 73ms）** |
| `exclude_content_types` | `text/event-stream` / `font/woff` / `font/woff2` / `application/octet-stream` | SSE 必须逐字透传；woff 已压缩，二次压收益为负；静态目录里 `.woff/.ttf` 落 octet-stream |

## 被否决的方案

- **按直觉「先注册先执行」排**——这是本 ADR 存在的原因：顺序反了不报错、只静默破坏安全边界。
- **GZip 放最外层**——会压缩 401/503 响应体，且静态资源虽仍能压但语义混乱。
- **swap 在 auth 外层**——未登录客户端拿 503 泄露目标路径，401 永不出现。

## 后果

- **顺序是安全属性，不是风格偏好**：任何新增中间件都必须先确定它在链条中的位置。
- **两套守卫测试**：`tests/test_middleware_order.py`（auth 最外）、`tests/test_web_gzip.py`（GZip 生效且 `/assets/*` 被压缩）。
- **新中间件的默认位置**：若它要拦 `/api/*` 并产生含敏感信息的响应，必须注册在 auth **之后**（即在 auth 内层）；
  若它只是改写响应体（压缩、加头），注册在 auth 之前（最内层）。
- **swap 的豁免清单**（`swap_middleware.py:14-20`：health / status / workdir / auth / watch）——
  watch SSE 若被拦会断流，前端遮罩永远等不到解锁；该清单本身无 ADR，见 ADR-0104。
