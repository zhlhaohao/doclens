// Cortex Service Worker
// 策略：
//   - /assets/*（带 hash）：cache-first，永久缓存
//   - HTML：network-first，失败回退缓存
//   - /api/*：不拦截（永远走网络）
//   - manifest / sw 自身：network-first
//
// 升级链路（2026-12-27，ADR-0126 §8）：
//   旧版 install 预缓存 "/"——后端短暂不可达时 addAll 整体 reject，install 失败，
//   新 SW 永远装不上，旧 SW 继续拦截 → 手机长时间卡旧 bundle。
//   现在 install 只做 skipWaiting（零网络请求，不会失败）；activate 清旧缓存并
//   刷新受控页面，让新 HTML → 新 hash bundle 的链路在下一次导航立即走通。
const CACHE_VERSION = "doclens-c29e3afb-my3szyfs";
const CACHE_NAME = `doclens-static-${CACHE_VERSION}`;

self.addEventListener("install", (event) => {
  // 不预缓存任何资源：预缓存 "/" 会在后端不可达时让 install 失败（见文件头）。
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      // 清所有非当前版本缓存（含历史 SW 遗留）
      const keys = await caches.keys();
      await Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)));
      await self.clients.claim();
      // 刷新受控页面：新 SW 接管后旧页面仍在跑旧 bundle，强制重载一次拿到新 HTML。
      // navigate 可能抛（客户端已关闭 / 浏览器不支持），单点失败不影响其他 client。
      const clients = await self.clients.matchAll({ type: "window" });
      await Promise.all(clients.map((c) => Promise.resolve(c.navigate?.(c.url)).catch(() => {})));
    })(),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  // 只处理 http(s) 同源请求：浏览器插件/用户脚本注入的 chrome-extension://
  // 请求也会冒泡到本 SW。Cache API 不支持该 scheme（put 抛
  // "Request scheme 'chrome-extension' is unsupported"）。
  if (url.protocol !== "http:" && url.protocol !== "https:") return;
  if (url.origin !== self.location.origin) return;
  // 不拦截 API
  if (url.pathname.startsWith("/api/")) return;

  // /assets/* cache-first
  if (url.pathname.startsWith("/assets/")) {
    event.respondWith(
      caches.match(req).then((cached) => cached || fetch(req).then((res) => {
        const copy = res.clone();
        caches.open(CACHE_NAME).then((c) => c.put(req, copy));
        return res;
      })),
    );
    return;
  }

  // 其他（HTML）：network-first
  event.respondWith(
    fetch(req)
      .then((res) => {
        const copy = res.clone();
        caches.open(CACHE_NAME).then((c) => c.put(req, copy));
        return res;
      })
      .catch(() => caches.match(req).then((c) => c || caches.match("/"))),
  );
});
