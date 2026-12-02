// Service worker: gjør at Busslogg kan installeres som app og åpnes selv med dårlig nett.
// Henter alltid ferske data når det går (nettverk først), og bruker lagret kopi som reserve.
// Sanntidsdata fra Entur og kartfliser lagres aldri.
const CACHE = 'busslogg-v1';
const SKALL = ['./', './index.html', './manifest.json', './ikon-192.png'];

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SKALL)).catch(() => {}));
  self.skipWaiting();
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys()
    .then(k => Promise.all(k.filter(n => n !== CACHE).map(n => caches.delete(n))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
  const u = new URL(e.request.url);
  if (e.request.method !== 'GET') return;
  if (u.hostname === 'api.entur.io' || u.hostname.endsWith('tile.openstreetmap.org')) return;
  const egen = u.origin === self.location.origin;
  if (!egen && u.hostname !== 'unpkg.com') return;
  const nokkel = egen ? u.origin + u.pathname : e.request.url;
  e.respondWith(
    fetch(e.request).then(svar => {
      if (svar.ok) {
        const kopi = svar.clone();
        caches.open(CACHE).then(c => c.put(nokkel, kopi));
      }
      return svar;
    }).catch(() => caches.match(nokkel).then(m => m || caches.match('./index.html')))
  );
});
