const VERSION = 'ichat-agent-tools-selector-20261207';
const SHELL = [
  '/',
  '/chat',
  '/static/react/index.html',
  '/static/img/ichat-mark-v4-192.png?v=b3',
  '/static/img/ichat-mark-v4-192.png?v=b3',
  '/static/img/ichat-mark-v4-512.png?v=b3',
  '/static/img/ichat-mark-v4-apple.png?v=b3',
  '/site.webmanifest?v=ichat-install-v5',
  'https://icdn.ibhax.com/latest/ibhax-ds.css?v=19759a7182dc', 'https://icdn.ibhax.com/latest/ibhax-ds.js?v=19759a7182dc', 'https://icdn.ibhax.com/latest/ichat-theme.css?v=scrollbars-20261207',
];

self.addEventListener('install', e => {
  e.waitUntil(
    caches.open(VERSION)
      .then(c => c.addAll(SHELL))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(
        keys.filter(k => k !== VERSION).map(k => caches.delete(k))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  // Skip non-GET and API/auth requests
  if (e.request.method !== 'GET') return;
  if (url.pathname.startsWith('/api/') ||
      url.pathname.startsWith('/auth/') ||
      url.pathname.startsWith('/v1/')) return;
  if (url.origin === 'https://icdn.ibhax.com' && url.pathname.startsWith('/latest/fonts/')) {
    e.respondWith(caches.match(e.request).then(hit => hit || fetch(e.request).then(resp => {
      if (resp.ok) caches.open(VERSION).then(c => c.put(e.request, resp.clone()));
      return resp;
    })));
    return;
  }

  e.respondWith(
    fetch(e.request)
      .then(resp => {
        if (resp.ok && url.origin === location.origin) {
          const clone = resp.clone();
          caches.open(VERSION).then(c => c.put(e.request, clone));
        }
        return resp;
      })
      .catch(() => caches.match(e.request))
  );
});
