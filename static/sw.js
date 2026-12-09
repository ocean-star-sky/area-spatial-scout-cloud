/* Area Spatial Scout — Service Worker
   役割は「ホーム画面に追加できること」と「画面の骨組みを素早く出すこと」だけ。
   API 応答・成果物 (調査データ) はキャッシュしない。認証つきの内容を端末に残さないため。 */
const CACHE = 'scout-shell-v4';

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.add('/')).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin || url.pathname.startsWith('/api/')) return;

  if (req.mode === 'navigate') {
    // 画面本体は常に最新を取りに行き、圏外のときだけ手元の骨組みを出す
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res.ok) caches.open(CACHE).then((c) => c.put('/', res.clone()));
          return res.clone();
        })
        .catch(() => caches.match('/'))
    );
    return;
  }
  if (url.pathname.startsWith('/static/')) {
    // 静的資産の URL は中身のハッシュつき (?v=...) なので、同じ URL なら中身も同じ。
    // 手元にあればそれを返し、無ければ取得して保存する。古い版は同時に片付ける。
    event.respondWith(
      caches.open(CACHE).then(async (cache) => {
        const hit = await cache.match(req);
        if (hit) return hit;
        const res = await fetch(req);
        if (res.ok) {
          const stale = await cache.keys();
          await Promise.all(stale
            .filter((k) => new URL(k.url).pathname === url.pathname && k.url !== req.url)
            .map((k) => cache.delete(k)));
          cache.put(req, res.clone());
        }
        return res;
      })
    );
  }
});
