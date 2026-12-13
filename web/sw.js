/* Troubadour's service worker: a bad connection shows what you last saw
   instead of a blank page or an endless spinner.

   Two caches, one rule. Every GET for the app's own files (tb-static) and
   for its JSON API (tb-data) goes to the network first; what comes back is
   kept. When nothing has been kept yet the request waits for the network
   however long it takes. When a copy exists and the network has not
   answered within a few seconds (or failed), the copy is served, and an API
   copy says so with an X-TB-Offline header so the page can tell the user.
   The network answer still lands in the cache when it arrives.

   Never cached: writes (anything but GET), live and binary paths (sockets,
   the desktop relay, uploads, artifacts, the APK, notification polling,
   update progress polling) and ranged reads. tb-data holds one account's data: it is dropped on sign-out
   (the page posts 'tb-forget') and whenever the server answers 401.

   In the Android app the static files come from the APK itself (the shell
   answers them before the network does), so the same rules apply there. */
const STATIC = 'tb-static-v1';
const DATA = 'tb-data-v1';
const STATIC_WAIT_MS = 3000;
const DATA_WAIT_MS = 4000;
const PASS_THROUGH = ['/ws/', '/desktop', '/websockify', '/uploads',
  '/artifacts', '/android/', '/api/notifications', '/api/attachments/',
  '/api/extensions/', '/api/files/', '/api/system/updates'];

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('message', (e) => {
  if (e.data === 'tb-forget') e.waitUntil(caches.delete(DATA));
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET' || req.headers.has('range')) return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  const path = url.pathname;
  if (PASS_THROUGH.some((p) => path.startsWith(p)) || path.endsWith('/streaming')) return;
  if (path.startsWith('/api/')) {
    e.respondWith(fresh(req, DATA, DATA_WAIT_MS, true));
  } else {
    e.respondWith(fresh(req, STATIC, STATIC_WAIT_MS, false));
  }
});

async function fresh(req, name, waitMs, mark) {
  const cache = await caches.open(name);
  const net = fetch(req).then(async (res) => {
    if (res.ok && res.type === 'basic') await cache.put(req, res.clone());
    else if (res.status === 401) await caches.delete(DATA);
    return res;
  });
  const saved = await cache.match(req);
  if (!saved) return net;
  const late = new Promise((r) => setTimeout(() => r(null), waitMs));
  let res = null;
  try { res = await Promise.race([net, late]); } catch (err) { res = null; }
  if (res) return res;
  net.catch(() => {});           /* a late answer still refreshes the copy */
  return mark ? offlineCopy(saved) : saved;
}

function offlineCopy(res) {
  const headers = new Headers(res.headers);
  headers.set('X-TB-Offline', '1');
  return new Response(res.body, { status: res.status,
    statusText: res.statusText, headers });
}
