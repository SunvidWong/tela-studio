/* Tela Studio PWA service worker (minimal offline review shell).
 *
 * - Precaches the app shell (index.html, manifest, icons and build assets
 *   referenced from index.html) and runtime-caches same-origin static assets.
 * - Network-first for GET /api/v1/reviews/queue with a cache fallback (scoped
 *   per Authorization header so cached review data never crosses tokens).
 * - Cache-first runtime cache for review image/thumbnail GETs
 *   (/api/v1/assets/*, /api/v1/library/assets/*, /api/v1/reviews/*).
 * - Never intercepts mutating requests: offline verdicts are queued in the
 *   page's localStorage and replayed explicitly by the user.
 */
const SHELL_CACHE = 'tela-shell-v1';
const STATIC_CACHE = 'tela-static-v1';
const API_CACHE_PREFIX = 'tela-api-';
const PRECACHE_URLS = ['/', '/index.html', '/manifest.webmanifest', '/icons/icon-192.png', '/icons/icon-512.png'];

async function precacheShell() {
  const cache = await caches.open(SHELL_CACHE);
  await Promise.all(
    PRECACHE_URLS.map(async (url) => {
      try {
        const response = await fetch(url, { cache: 'no-cache' });
        if (response.ok) await cache.put(url, response.clone());
        if (url === '/index.html' || url === '/') {
          const html = await response.clone().text();
          const assets = new Set();
          const re = /(?:src|href)=["']([^"']+)["']/g;
          let match;
          while ((match = re.exec(html)) !== null) {
            const value = match[1];
            if (value.startsWith('/assets/') || value.startsWith('/icons/') || value === '/manifest.webmanifest') {
              assets.add(value);
            }
          }
          const staticCache = await caches.open(STATIC_CACHE);
          await Promise.all(
            Array.from(assets).map(async (asset) => {
              try {
                const assetResponse = await fetch(asset, { cache: 'no-cache' });
                if (assetResponse.ok) await staticCache.put(asset, assetResponse.clone());
              } catch (_err) {
                /* individual asset precache failures are best effort */
              }
            }),
          );
        }
      } catch (_err) {
        /* offline install: runtime cache will fill in later */
      }
    }),
  );
}

self.addEventListener('install', (event) => {
  event.waitUntil(precacheShell().then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const names = await caches.keys();
      await Promise.all(
        names
          .filter((name) => {
            if (name === SHELL_CACHE || name === STATIC_CACHE) return false;
            if (name.startsWith(API_CACHE_PREFIX)) return false;
            return true;
          })
          .map((name) => caches.delete(name)),
      );
      await self.clients.claim();
    })(),
  );
});

async function tokenCacheName(request) {
  const auth = request.headers.get('Authorization') || 'anonymous';
  try {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(auth));
    const hex = Array.from(new Uint8Array(digest))
      .slice(0, 8)
      .map((byte) => byte.toString(16).padStart(2, '0'))
      .join('');
    return `${API_CACHE_PREFIX}${hex}`;
  } catch (_err) {
    return `${API_CACHE_PREFIX}default`;
  }
}

function offlineFallback(response) {
  if (!response) return undefined;
  const headers = new Headers(response.headers);
  headers.set('X-Tela-Offline-Cache', '1');
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

async function networkFirstApi(request) {
  const cacheName = await tokenCacheName(request);
  const cache = await caches.open(cacheName);
  try {
    const response = await fetch(request);
    if (response && response.ok) await cache.put(request, response.clone());
    return response;
  } catch (err) {
    const cached = await cache.match(request);
    if (cached) return offlineFallback(cached);
    throw err;
  }
}

async function cacheFirstApi(request) {
  const cacheName = await tokenCacheName(request);
  const cache = await caches.open(cacheName);
  const cached = await cache.match(request);
  if (cached) {
    // Refresh in the background when possible.
    fetch(request)
      .then((response) => {
        if (response && response.ok) return cache.put(request, response.clone());
        return undefined;
      })
      .catch(() => undefined);
    return offlineFallback(cached);
  }
  const response = await fetch(request);
  if (response && response.ok) await cache.put(request, response.clone());
  return response;
}

async function staleWhileRevalidateStatic(request) {
  const cache = await caches.open(STATIC_CACHE);
  const cached = await cache.match(request);
  const update = fetch(request)
    .then((response) => {
      if (response && response.ok) return cache.put(request, response.clone()).then(() => response);
      return response;
    })
    .catch(() => undefined);
  if (cached) {
    update.catch(() => undefined);
    return cached;
  }
  const response = await update;
  if (response) return response;
  const shell = await caches.open(SHELL_CACHE);
  return (await shell.match(request)) || (await shell.match('/index.html')) || Response.error();
}

async function networkFirstNavigation(request) {
  const shell = await caches.open(SHELL_CACHE);
  try {
    const response = await fetch(request);
    if (response && response.ok) await shell.put('/index.html', response.clone());
    return response;
  } catch (err) {
    const cached = (await shell.match('/index.html')) || (await shell.match('/'));
    if (cached) return cached;
    throw err;
  }
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (request.mode === 'navigate') {
    event.respondWith(networkFirstNavigation(request));
    return;
  }

  if (url.pathname.startsWith('/api/v1/')) {
    if (url.pathname === '/api/v1/reviews/queue') {
      event.respondWith(networkFirstApi(request));
      return;
    }
    if (
      url.pathname.startsWith('/api/v1/reviews/') ||
      url.pathname.startsWith('/api/v1/assets/') ||
      url.pathname.startsWith('/api/v1/library/assets/')
    ) {
      event.respondWith(cacheFirstApi(request));
      return;
    }
    return;
  }

  if (
    url.pathname === '/' ||
    url.pathname === '/index.html' ||
    url.pathname === '/manifest.webmanifest' ||
    url.pathname.startsWith('/assets/') ||
    url.pathname.startsWith('/src/') ||
    url.pathname.startsWith('/icons/') ||
    url.pathname.startsWith('/@vite/') ||
    url.pathname.startsWith('/node_modules/')
  ) {
    event.respondWith(staleWhileRevalidateStatic(request));
  }
});

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') self.skipWaiting();
});
