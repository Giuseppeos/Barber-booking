const CACHE = 'barber-v1';
self.addEventListener('install', e=>{
  e.waitUntil(caches.open(CACHE).then(c=>c.addAll([
    '/static/manifest.json'
  ])));
});
self.addEventListener('fetch', e=>{
  const url = new URL(e.request.url);
  // Cache-first per statici, network-first per API/HTML
  if (url.pathname.startsWith('/static/')) {
    e.respondWith(caches.match(e.request).then(r=> r || fetch(e.request)));
  } else {
    e.respondWith(fetch(e.request).catch(()=>caches.match(e.request)));
  }
});
