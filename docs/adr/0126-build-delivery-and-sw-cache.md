# ADR-0126: 构建即交付——SW 缓存策略、CACHE_VERSION 注入、`__BUILD_INFO__`

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0123（前端骨架）、ADR-0112（Shoelace 弃用）

> **为什么补记**：「构建是交付标准」写在 CLAUDE.md:144，但**Service Worker 缓存策略**与
> 「旧 SW 缓存永不清」这个高频事故的解法零 ADR——它只散落在 `bump-sw-version.mjs` 的注释里。

## 决策

### 1. Service Worker 四类策略

`public/sw.js:1-6`：

| 路径 | 策略 | 理由 |
|---|---|---|
| `/assets/*`（带 hash） | **cache-first，永久缓存** | 文件名带 hash，内容变了名字就变 |
| HTML | **network-first**，失败回退缓存 | 保证拿到最新入口 |
| `/api/*` | **不拦截**（永远走网络） | 数据不能缓存 |
| manifest / sw 自身 | network-first | SW 更新才能被感知 |

### 2. 构建后注入唯一 `CACHE_VERSION`（防旧 SW 永不清）

`scripts/bump-sw-version.mjs:1-7` 注释原文：

> 构建后置：给 `static/sw.js` 的 `CACHE_VERSION` 注入唯一版本（git hash + 时间戳）。
> `/assets/*` cache-first 依赖 `CACHE_VERSION` 变化清旧缓存；`public/sw.js` 是静态源文件，
> **Vite 原样拷贝不参与 hash——版本号停留手改值时旧 SW 永不清旧 bundle（移动端 PWA 高频踩坑）**。
> 每次构建注入唯一版本 → SW 字节变化 → 浏览器触发更新 → activate 清旧缓存。

**关键**：`public/sw.js` 不参与 Vite 的 hash 机制，所以**必须**在构建后改写产物 `static/sw.js`。

### 3. `npm run build` 是三步（不止 tsc + vite）

`package.json:8`：

```
tsc -p tsconfig.build.json --noEmit && vite build && node scripts/bump-sw-version.mjs
```

- `tsc` 用 **`tsconfig.build.json`（只查 src）**——「测试不该阻塞生产构建」；
- 第三步 `bump-sw-version.mjs` 是 SW 缓存正确性的前提，**不可省**。

### 4. `__BUILD_INFO__` 注入

`vite.config.ts:5-28`：注入 git short hash + 北京时间，供 about 弹窗核对新构建；
**vitest 用同一配置**，无需 stub（:31-33）。

### 5. 拆包全靠动态 import（无 manualChunks）

`vite.config.ts:47-58`：

- **无 `manualChunks`**、**无显式 `build.target`**；
- 产物输出到 `../static`，关 sourcemap，文件名带 hash；
- 懒加载 chunk：pdf.js、mermaid、CM6 核心（约 105KB gzip）及各语言包
  （`pdf-viewer.ts:12-34`、`mermaid-diagram.ts:7`、`cm-core.ts:1-9`、`cm-langs.ts:1-27`）；
- `cm-langs` **必须零静态依赖 CM6**：`StreamLanguage.define` 的转换下沉到懒加载的 `cm-core`，
  否则 2517 行的 language 包会进主 bundle。

### 6. e2e 排除出 vitest

`vite.config.ts:36-38`：`e2e/` 目录排除（Playwright 独立跑）。

### 7. 无 Web Worker / 无 requestIdleCallback

全仓 grep 零命中——唯一 Worker 是 pdf.js 自带的。

### 8. install 零预缓存 + activate 刷新受控页面（2026-12-27 补记）

**事故**（2026-12-26 真机）：手机 WebView 访问 `:17060` 长期卡旧 bundle。服务端链路
（nginx → 7060）拿到的是新 HTML + 新 `CACHE_VERSION`，问题 100% 在手机本地：旧 SW
install 时预缓存 `"/"`，后端短暂不可达 → `addAll` 整体 reject → 新 SW **永远装不上**，
旧 SW 继续拦截 `/` 与 `/assets/*`。Android WebView 没有清 SW 存储的公开 API
（crbug 1242167，2021 年至今未修），宿主 App 也救不了。

**决策**（`public/sw.js`）：

1. **install 不预缓存任何资源**，只做 `skipWaiting()`——零网络请求，install 不会失败。
   离线回退能力不丢：HTML 本来就是 network-first，首次成功加载会写入缓存。
2. **activate 清旧缓存 + `clients.claim()` + 刷新受控 window client**——新 SW 接管后
   旧页面仍在跑旧 bundle，不刷一次要等用户下次导航才生效。
3. 其余策略不变：`/assets/*` 仍 cache-first（hash 文件名，发版才变），HTML 仍
   network-first 失败回退。

**代价**：发版后首次打开多拉一次新 bundle（本来就无法避免）；日常打开零额外请求。

**边界**：`clients.matchAll` 的 `navigate()` 单点失败（client 已关闭）被吞，不影响其他
client；离线时刷新落回 HTML 回退缓存，行为同升级前。

## 后果

- **第三步是硬前提**：只跑 `tsc && vite build` 会让移动端 PWA 卡在旧 bundle
  （cache-first + 版本号不变 = 永不更新）。
- **无 `build.target` 但靠 pdf-compat 支持旧浏览器**（ADR-0125 §5）：
  两者是否一致需留意——Vite 默认 target 是现代浏览器，pdf-compat 手工补的是更旧的 API。
- **`__BUILD_INFO__` 是排障依据**：用户报「改了没生效」时，先看 about 弹窗的 hash 是否与预期一致。
- **验证**：`tests/test_web_static_cache.py` 守缓存头契约与 `CACHE_VERSION` 已 bump；
  `test_sw_upgrade_contract` 守 §8 的 install 零预缓存 + activate 刷新契约。SW 运行时
  行为属构建链，仍靠手工验证。
