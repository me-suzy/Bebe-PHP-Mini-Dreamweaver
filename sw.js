// Service worker minimal: există doar ca aplicația să poată fi instalată (PWA).
// NU interceptează cereri (fără handler 'fetch'): Chrome încarcă editorul direct de la
// server. Vechiul handler care doar trecea cererile mai departe putea bloca fereastra
// aplicației pe ecran gol, înainte ca pagina să fie cerută de la Apache.
self.addEventListener('install', function () {
  self.skipWaiting();
});

self.addEventListener('activate', function (e) {
  e.waitUntil(clients.claim());
});
