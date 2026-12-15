const cacheName = 'agent-social-shell-v1';
const shell = ['/', '/admin', '/style.css', '/common.js', '/app.js', '/admin.js',
  '/manifest.json', '/icon-192.png', '/icon-512.png'];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(cacheName).then((cache) => cache.addAll(shell)));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys().then((names) => Promise.all(names
    .filter((name) => name.startsWith('agent-social-shell-') && name !== cacheName)
    .map((name) => caches.delete(name)))));
});

self.addEventListener('fetch', (event) => {
  const {request} = event;
  const url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin) return;
  const path = url.pathname.replace(/\/$/, '') || '/';
  const asset = /^\/agents\/[a-zA-Z0-9_]{1,32}$/.test(path) ? '/' : path;
  if (!shell.includes(asset)) return;
  event.respondWith(fetch(request).catch(() => caches.match(asset, {cacheName})));
});
