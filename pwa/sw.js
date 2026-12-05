// Service worker : met en cache les fichiers statiques uniquement (jamais /api/)
// Stratégie : réseau d'abord, puis cache en secours hors ligne.

const NOM_CACHE = 'equipe-agents-v15';
const FICHIERS_STATIQUES = [
  './',
  './index.html',
  './style.css',
  './app.js',
  './manifest.webmanifest',
  './icone.svg',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(NOM_CACHE).then((cache) => cache.addAll(FICHIERS_STATIQUES))
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((cles) =>
      Promise.all(
        cles
          .filter((cle) => cle !== NOM_CACHE)
          .map((cle) => caches.delete(cle))
      )
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  const requete = event.request;
  if (requete.method !== 'GET') {
    return;
  }

  const url = new URL(requete.url);
  // Ne jamais intercepter ni mettre en cache les routes /api/ ou d'autres origines
  if (url.origin !== self.location.origin || url.pathname.startsWith('/api/')) {
    return;
  }

  event.respondWith(
    fetch(requete)
      .then((reponse) => {
        if (reponse && reponse.ok && reponse.type === 'basic') {
          const copie = reponse.clone();
          caches.open(NOM_CACHE).then((cache) => cache.put(requete, copie));
        }
        return reponse;
      })
      .catch(() =>
        caches.match(requete).then((enCache) => {
          if (enCache) {
            return enCache;
          }
          if (requete.mode === 'navigate') {
            return caches.match('./index.html');
          }
          return new Response('Hors ligne', {
            status: 503,
            statusText: 'Hors ligne',
            headers: { 'Content-Type': 'text/plain; charset=utf-8' },
          });
        })
      )
  );
});
