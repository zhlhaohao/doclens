// Cortex Service Worker
// 策略：
//   - /assets/*（带 hash）：cache-first，永久缓存
//   - 固定名称的公共资源（app_icon.svg）与 HTML：network-first，失败回退缓存
//   - /api/*：不拦截（永远走网络）
//   - manifest / sw 自身：network-first
//
// 升级链路（2026-12-26，ADR-0126 §8）：
//   install 零预缓存，activate 清本应用旧缓存并接管，但不强制刷新受控页面。
//   发起升级的页面由 update-overlay 清缓存后自行 reload；其他标签页下次导航更新，
//   避免 SW 激活打断其他页面的输入和请求。
const CACHE_VERSION = "doclens-d8a727cb-my3vfzkf";
const CACHE_PREFIX = "doclens-static-";
const CACHE_NAME = `${CACHE_PREFIX}${CACHE_VERSION}`;

self.addEventListener("install", (_event) => {
  // 零网络请求：安装不依赖后端可用性；成功加载的运行时缓存仍可离线回退。
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      // 只清本应用旧缓存：同 origin 可能还有其他应用的 CacheStorage。
      const keys = await caches.keys();
      await Promise.all(keys.filter((k) => k.startsWith(CACHE_PREFIX) && k !== CACHE_NAME).map((k) => caches.delete(k)));
      // 接管即可，不能 navigate 所有 client：会打断其他标签页的草稿和进行中请求。
      await self.clients.claim();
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

  // 固定名称的 app_icon.svg 不能进 cache-first：换标但 URL 不变会永久命中旧图。
  if (url.pathname.startsWith("/assets/") && url.pathname !== "/assets/app_icon.svg") {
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
