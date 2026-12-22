/* Tela Studio PWA service worker (minimal offline review shell).
 *
 * Cache policy (PR #102 review fixes):
 * - App shell: precache index.html, manifest, icons and /assets/* referenced
 *   from index.html; navigation is network-first and only 200 HTML responses
 *   may replace the cached /index.html. /api/*, /docs, /openapi.json navigations
 *   are never cached as the shell.
 * - Reviews: `GET /api/v1/reviews/queue` and `GET /api/v1/reviews/{id}` are
 *   network-first (fresh data wins; cached response only on network failure,
 *   marked with `X-Tela-Offline-Cache: 1`). Cached detail generations are
 *   bounded and never served while online.
 * - Assets: metadata GETs are network-first; `/thumb` is cache-first with
 *   stale-while-revalidate; `/content` is network-first and only cached when
 *   it is a small image (<= 2 MiB and Content-Length present). Full videos /
 *   large originals are never stored in Cache Storage.
 * - Only status 200 responses are cached (206/Range/download responses are
 *   passed through and never passed to Cache.put, which rejects 206).
 * - Every API cache bucket is named `tela-api-<token fingerprint>` using the
 *   same non-reversible fingerprint as localStorage offline namespaces; no
 *   token means no API caching. `CLEAR_API_CACHE` message deletes all buckets.
 * - Mutating requests are never intercepted; offline verdicts are queued in
 *   localStorage (token-scoped) and replayed explicitly by the user.
 */
const BUILD_ID = '__TELA_BUILD_ID__';
const SHELL_CACHE = `tela-shell-${BUILD_ID}`;
const STATIC_CACHE = `tela-static-${BUILD_ID}`;
const API_CACHE_PREFIX = 'tela-api-';
const PRECACHE_URLS = [
  '/',
  '/index.html',
  '/manifest.webmanifest',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-maskable-192.png',
  '/icons/icon-maskable-512.png',
];

const QUEUE_MAX_ENTRIES = 8;
const QUEUE_MAX_BYTES = 4 * 1024 * 1024;
const DETAIL_MAX_ENTRIES = 80;
const DETAIL_MAX_BYTES = 12 * 1024 * 1024;
const META_MAX_ENTRIES = 80;
const META_MAX_BYTES = 4 * 1024 * 1024;
const THUMB_MAX_ENTRIES = 120;
const THUMB_MAX_BYTES = 20 * 1024 * 1024;
const CONTENT_IMAGE_MAX_ENTRIES = 40;
const CONTENT_IMAGE_MAX_BYTES = 16 * 1024 * 1024;
const CONTENT_IMAGE_MAX_RESPONSE_BYTES = 2 * 1024 * 1024;
const STATIC_MAX_ENTRIES = 80;
const STATIC_MAX_BYTES = 30 * 1024 * 1024;

function hex8(value) {
  return (value >>> 0).toString(16).padStart(8, '0');
}

/** Same synchronous fingerprint as frontend/src/lib/offlineKeys.ts. */
function tokenFingerprint(raw) {
  const text = String(raw || '')
    .replace(/^Bearer\s+/i, '')
    .trim();
  if (!text) return null;
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let index = 0; index < text.length; index += 1) {
    const code = text.charCodeAt(index);
    h1 ^= code;
    h1 = Math.imul(h1, 0x01000193);
    h2 ^= code;
    h2 = Math.imul(h2, 0x85ebca6b);
  }
  return `${hex8(h1)}${hex8(h2)}`;
}

function isCacheableResponse(response) {
  return Boolean(response) && response.status === 200 && response.type !== 'opaque' && response.type !== 'opaqueredirect';
}

async function safePut(cache, request, response) {
  if (!isCacheableResponse(response)) return false;
  try {
    await cache.put(request, response.clone());
    return true;
  } catch (_err) {
    // Cache.put rejects 206/partial or quota errors; never fail the request.
    return false;
  }
}

async function touchCacheEntry(cache, request, response) {
  try {
    const clone = response.clone();
    await cache.delete(request);
    await cache.put(request, clone);
  } catch (_err) {
    /* best effort LRU touch */
  }
}

async function trimCache(cache, maxEntries, maxBytes) {
  let keys;
  try {
    keys = await cache.keys();
  } catch (_err) {
    return;
  }
  if (keys.length === 0) return;
  const entries = [];
  let totalBytes = 0;
  for (const key of keys) {
    let bytes = 0;
    try {
      const response = await cache.match(key);
      bytes = Number(response && response.headers.get('content-length')) || 0;
    } catch (_err) {
      bytes = 0;
    }
    entries.push({ key, bytes });
    totalBytes += bytes;
  }
  let index = 0;
  while (index < entries.length && (entries.length - index > maxEntries || totalBytes > maxBytes)) {
    const oldest = entries[index];
    index += 1;
    try {
      await cache.delete(oldest.key);
    } catch (_err) {
      /* ignore */
    }
    totalBytes -= oldest.bytes;
  }
}

function apiTokenFingerprint(request) {
  const auth = request.headers.get('Authorization');
  if (!auth) return null;
  return tokenFingerprint(auth);
}

async function openApiCache(request) {
  const fp = apiTokenFingerprint(request);
  if (!fp) return null;
  return { cache: await caches.open(`${API_CACHE_PREFIX}${fp}`), fp };
}

async function clearApiCaches() {
  const names = await caches.keys();
  await Promise.all(
    names.filter((name) => name.startsWith(API_CACHE_PREFIX)).map((name) => caches.delete(name)),
  );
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

async function networkFirstApi(request, maxEntries, maxBytes) {
  const opened = await openApiCache(request);
  if (!opened) return fetch(request);
  const { cache } = opened;
  try {
    const response = await fetch(request);
    if (!request.headers.has('Range') && isCacheableResponse(response)) {
      await safePut(cache, request, response);
      await trimCache(cache, maxEntries, maxBytes);
    }
    return response;
  } catch (err) {
    const cached = await cache.match(request);
    if (cached) {
      await touchCacheEntry(cache, request, cached);
      return offlineFallback(cached);
    }
    throw err;
  }
}

async function cacheFirstThumb(request) {
  const opened = await openApiCache(request);
  if (!opened) return fetch(request);
  const { cache } = opened;
  const cached = await cache.match(request);
  if (cached) {
    await touchCacheEntry(cache, request, cached);
    fetch(request)
      .then(async (response) => {
        if (!request.headers.has('Range') && isCacheableResponse(response)) {
          await safePut(cache, request, response);
          await trimCache(cache, THUMB_MAX_ENTRIES, THUMB_MAX_BYTES);
        }
      })
      .catch(() => undefined);
    return offlineFallback(cached);
  }
  const response = await fetch(request);
  if (!request.headers.has('Range') && isCacheableResponse(response)) {
    await safePut(cache, request, response);
    await trimCache(cache, THUMB_MAX_ENTRIES, THUMB_MAX_BYTES);
  }
  return response;
}

function cacheableContentImage(response) {
  if (!isCacheableResponse(response)) return false;
  const contentType = (response.headers.get('content-type') || '').toLowerCase();
  if (!contentType.startsWith('image/')) return false;
  const length = Number(response.headers.get('content-length') || 0) || 0;
  return length > 0 && length <= CONTENT_IMAGE_MAX_RESPONSE_BYTES;
}

async function networkFirstContentImage(request) {
  const opened = await openApiCache(request);
  if (!opened) return fetch(request);
  const { cache } = opened;
  try {
    const response = await fetch(request);
    if (!request.headers.has('Range') && cacheableContentImage(response)) {
      await safePut(cache, request, response);
      await trimCache(cache, CONTENT_IMAGE_MAX_ENTRIES, CONTENT_IMAGE_MAX_BYTES);
    }
    return response;
  } catch (err) {
    const cached = await cache.match(request);
    if (cached) {
      await touchCacheEntry(cache, request, cached);
      return offlineFallback(cached);
    }
    throw err;
  }
}

async function precacheShell() {
  const cache = await caches.open(SHELL_CACHE);
  for (const url of PRECACHE_URLS) {
    try {
      const response = await fetch(url, { cache: 'no-cache' });
      if (isCacheableResponse(response)) await cache.put(url, response.clone());
      if ((url === '/index.html' || url === '/') && isCacheableResponse(response)) {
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
        for (const asset of assets) {
          try {
            const assetResponse = await fetch(asset, { cache: 'no-cache' });
            if (isCacheableResponse(assetResponse)) await staticCache.put(asset, assetResponse);
          } catch (_err) {
            /* individual asset precache failures are best effort */
          }
        }
        await trimCache(staticCache, STATIC_MAX_ENTRIES, STATIC_MAX_BYTES);
      }
    } catch (_err) {
      /* offline install: runtime cache will fill in later */
    }
  }
}

async function pruneStaticCache() {
  try {
    const shell = await caches.open(SHELL_CACHE);
    const indexResponse = (await shell.match('/index.html')) || (await shell.match('/'));
    if (!indexResponse) return;
    const html = await indexResponse.text();
    const referenced = new Set();
    const re = /(?:src|href)=["']([^"']+)["']/g;
    let match;
    while ((match = re.exec(html)) !== null) referenced.add(match[1]);
    const staticCache = await caches.open(STATIC_CACHE);
    const keys = await staticCache.keys();
    for (const key of keys) {
      const pathname = new URL(key.url).pathname;
      if (pathname.startsWith('/assets/') && !referenced.has(pathname)) {
        await staticCache.delete(key);
      }
    }
  } catch (_err) {
    /* pruning is best effort */
  }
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
      await pruneStaticCache();
      await self.clients.claim();
    })(),
  );
});

async function staleWhileRevalidateStatic(request) {
  const cache = await caches.open(STATIC_CACHE);
  const cached = await cache.match(request);
  const update = fetch(request)
    .then(async (response) => {
      if (!request.headers.has('Range') && isCacheableResponse(response)) {
        await safePut(cache, request, response);
        await trimCache(cache, STATIC_MAX_ENTRIES, STATIC_MAX_BYTES);
      }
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
    const contentType = (response.headers.get('content-type') || '').toLowerCase();
    if (isCacheableResponse(response) && contentType.includes('text/html')) {
      await safePut(shell, '/index.html', response);
    }
    return response;
  } catch (err) {
    const cached = (await shell.match('/index.html')) || (await shell.match('/'));
    if (cached) return cached;
    throw err;
  }
}

function isNonShellNavigation(pathname) {
  return (
    pathname.startsWith('/api/') ||
    pathname === '/openapi.json' ||
    pathname === '/docs' ||
    pathname.startsWith('/docs/') ||
    pathname === '/redoc' ||
    pathname.startsWith('/redoc/')
  );
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  // Never intercept Range/partial requests: 206 responses reject Cache.put and
  // media players expect the browser's native range handling.
  if (request.headers.has('Range')) return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  if (request.mode === 'navigate') {
    if (isNonShellNavigation(url.pathname)) return;
    if (url.pathname !== '/' && url.pathname !== '/index.html') return;
    event.respondWith(networkFirstNavigation(request));
    return;
  }

  if (url.pathname.startsWith('/api/v1/')) {
    if (url.pathname === '/api/v1/reviews/queue') {
      event.respondWith(networkFirstApi(request, QUEUE_MAX_ENTRIES, QUEUE_MAX_BYTES));
      return;
    }
    if (/^\/api\/v1\/reviews\/[^/]+$/.test(url.pathname)) {
      event.respondWith(networkFirstApi(request, DETAIL_MAX_ENTRIES, DETAIL_MAX_BYTES));
      return;
    }
    const assetMatch = url.pathname.match(/^\/api\/v1\/(?:library\/)?assets\/[^/]+(?:\/(thumb|content))?$/);
    if (assetMatch) {
      const variant = assetMatch[1];
      if (variant === 'thumb') event.respondWith(cacheFirstThumb(request));
      else if (variant === 'content') event.respondWith(networkFirstContentImage(request));
      else event.respondWith(networkFirstApi(request, META_MAX_ENTRIES, META_MAX_BYTES));
      return;
    }
    return;
  }

  if (
    url.pathname === '/' ||
    url.pathname === '/index.html' ||
    url.pathname === '/manifest.webmanifest' ||
    url.pathname.startsWith('/assets/') ||
    url.pathname.startsWith('/icons/')
  ) {
    event.respondWith(staleWhileRevalidateStatic(request));
  }
});

self.addEventListener('message', (event) => {
  if (!event.data || typeof event.data !== 'object') return;
  if (event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
    return;
  }
  if (event.data.type === 'CLEAR_API_CACHE') {
    event.waitUntil(clearApiCaches());
  }
});
