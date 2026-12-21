const CACHE_NAME = "ytdlp-lan-studio-v32";
const ASSETS = ["/", "/manifest.json", "/icon.svg",
  "/js/polling-guard.js",
  "/js/dom-list.js",
  "/js/task-lists.js",
  "/js/cloud-download/files-list.js",
  "/js/cloud-download/download-queue.js"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(ASSETS)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.pathname.startsWith("/api/")) return;
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});
