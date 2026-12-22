import { expect, test, type Page } from '@playwright/test';

const TOKEN = 'tela_sw_fixture_token';

interface SwFetchResult {
  ok: boolean;
  status?: number;
  offline?: string | null;
  contentType?: string;
  data?: any;
  error?: string;
}

async function swFetch(page: Page, path: string, options: { headers?: Record<string, string> } = {}): Promise<SwFetchResult> {
  return page.evaluate(async ({ path, extraHeaders, token }) => {
    try {
      const res = await fetch(path, {
        headers: { Authorization: `Bearer ${token}`, ...extraHeaders },
      });
      const contentType = res.headers.get('content-type') || '';
      let data: unknown = null;
      if (contentType.includes('application/json')) {
        data = await res.json();
      } else {
        const buffer = await res.arrayBuffer();
        data = { bytes: buffer.byteLength, contentType };
      }
      return {
        ok: res.ok,
        status: res.status,
        offline: res.headers.get('X-Tela-Offline-Cache'),
        contentType,
        data,
      };
    } catch (err) {
      return { ok: false, error: err instanceof Error ? err.message : String(err) };
    }
  }, { path, extraHeaders: options.headers ?? {}, token: TOKEN });
}

async function apiCachedPaths(page: Page): Promise<string[]> {
  return page.evaluate(async () => {
    const names = (await caches.keys()).filter((name) => name.startsWith('tela-api-'));
    const paths: string[] = [];
    for (const name of names) {
      const cache = await caches.open(name);
      const keys = await cache.keys();
      for (const key of keys) paths.push(new URL(key.url).pathname);
    }
    return paths.sort();
  });
}

test.describe('PWA production service worker cache policy', () => {
  test('network-first reviews, bounded asset caching, non-shell navigation safety, offline review and token cache clearing', async ({
    page,
    context,
  }) => {
    test.setTimeout(60_000);
    const pageErrors: string[] = [];
    page.on('pageerror', (err) => pageErrors.push(String(err)));

    await page.addInitScript(() => {
      window.localStorage.setItem('tela-api-token', 'tela_sw_fixture_token');
      window.localStorage.setItem('tela-selected-series', 'ollie');
      window.localStorage.setItem('tela-selected-episode', 'EP07');
    });

    await page.request.post('/__test__/reset');
    await page.goto('/#/review');
    await expect(page.locator('.queue-card')).toHaveCount(1, { timeout: 15_000 });
    await page.evaluate(() => navigator.serviceWorker.ready);
    await page.reload();
    await page.waitForFunction(() => Boolean(navigator.serviceWorker.controller), null, {
      timeout: 20_000,
    });
    await expect(page.locator('.queue-card')).toHaveCount(1, { timeout: 15_000 });

    // Cache names use a build id and token fingerprint (never the raw token).
    const cacheKeys = await page.evaluate(() => caches.keys());
    expect(cacheKeys.some((name) => /^tela-shell-[0-9a-f]{10}$/.test(name))).toBe(true);
    expect(cacheKeys).not.toContain('tela-shell-v1');
    expect(cacheKeys.some((name) => /^tela-api-[0-9a-f]{16}$/.test(name))).toBe(true);
    expect(cacheKeys.join('|')).not.toContain(TOKEN);
    // SW bucket name and localStorage offline namespace use the same fingerprint.
    const fingerprintPair = await page.evaluate(async () => {
      const keys = await caches.keys();
      const apiCache = keys.find((name) => name.startsWith('tela-api-')) ?? null;
      const offlineKey = Object.keys(window.localStorage).find((key) => key.endsWith(':review-queue')) ?? null;
      return {
        apiCache,
        fp: offlineKey ? offlineKey.split(':')[1] : null,
      };
    });
    expect(fingerprintPair.fp).toMatch(/^[0-9a-f]{16}$/);
    expect(fingerprintPair.apiCache).toBe(`tela-api-${fingerprintPair.fp}`);

    // Online: reviews detail/queue and metadata are network-first (fresh wins).
    let queueOnline = await swFetch(page, '/api/v1/reviews/queue?status=pending');
    expect(queueOnline.status).toBe(200);
    expect(queueOnline.offline).toBeNull();
    expect(queueOnline.data[0].expected_version).toBe(1);
    let detailOnline = await swFetch(page, '/api/v1/reviews/rv_sw_1');
    expect(detailOnline.data.expected_version).toBe(1);
    expect(detailOnline.offline).toBeNull();
    let metaOnline = await swFetch(page, '/api/v1/assets/a_meta');
    expect(metaOnline.data.rev).toBe(1);

    const bumped = await (await page.request.post('/__test__/bump')).json();
    expect(bumped.reviewVersion).toBe(2);

    queueOnline = await swFetch(page, '/api/v1/reviews/queue?status=pending');
    expect(queueOnline.data[0].expected_version).toBe(2);
    expect(queueOnline.offline).toBeNull();
    detailOnline = await swFetch(page, '/api/v1/reviews/rv_sw_1');
    expect(detailOnline.data.expected_version).toBe(2);
    expect(detailOnline.offline).toBeNull();
    metaOnline = await swFetch(page, '/api/v1/assets/a_meta');
    expect(metaOnline.data.rev).toBe(2);
    expect(metaOnline.offline).toBeNull();

    // Warm image/thumb caches; full video must not be cached.
    const thumb = await swFetch(page, '/api/v1/assets/a_img/thumb');
    expect(thumb.status).toBe(200);
    expect(thumb.contentType).toContain('image/png');
    const smallImage = await swFetch(page, '/api/v1/assets/a_img/content');
    expect(smallImage.status).toBe(200);
    const video = await swFetch(page, '/api/v1/assets/a_vid/content');
    expect(video.status).toBe(200);
    expect(video.data.bytes).toBe(3 * 1024 * 1024);

    // Range request returns 206 and must not break the SW / enter Cache Storage.
    const range = await swFetch(page, '/api/v1/assets/a_img/thumb', {
      headers: { Range: 'bytes=0-9' },
    });
    expect(range.status).toBe(206);
    expect(range.contentType).toContain('image/png');

    const cachedPaths = await apiCachedPaths(page);
    expect(cachedPaths).toContain('/api/v1/reviews/queue');
    expect(cachedPaths).toContain('/api/v1/reviews/rv_sw_1');
    expect(cachedPaths).toContain('/api/v1/assets/a_meta');
    expect(cachedPaths).toContain('/api/v1/assets/a_img/thumb');
    expect(cachedPaths).toContain('/api/v1/assets/a_img/content');
    expect(cachedPaths).not.toContain('/api/v1/assets/a_vid/content');

    // Navigating to non-shell documents (/api JSON, /docs) must not overwrite /index.html.
    const jsonNav = await page.goto('/api/v1/openapi.json');
    expect(jsonNav?.status()).toBe(200);
    expect(jsonNav?.headers()['content-type']).toContain('application/json');
    expect(await jsonNav?.json()).toMatchObject({ openapi: '3.1.0' });
    let cachedIndexHtml = await page.evaluate(async () => {
      const cached = await caches.match('/index.html');
      return cached ? cached.text() : '';
    });
    expect(cachedIndexHtml).toContain('<!doctype html');
    expect(cachedIndexHtml).not.toContain('API docs');
    expect(cachedIndexHtml).not.toContain('"openapi"');

    const docsNav = await page.goto('/docs');
    expect(docsNav?.status()).toBe(200);
    expect(await page.locator('body').innerText()).toContain('API docs');
    cachedIndexHtml = await page.evaluate(async () => {
      const cached = await caches.match('/index.html');
      return cached ? cached.text() : '';
    });
    expect(cachedIndexHtml).toContain('<!doctype html');
    expect(cachedIndexHtml).not.toContain('API docs');

    // Back to app, then offline: SW serves cached reviews/images with the offline header.
    await page.goto('/#/review');
    await expect(page.locator('.queue-card')).toHaveCount(1);
    await context.setOffline(true);

    const queueOffline = await swFetch(page, '/api/v1/reviews/queue?status=pending');
    expect(queueOffline.status).toBe(200);
    expect(queueOffline.offline).toBe('1');
    expect(queueOffline.data[0].expected_version).toBe(2);
    const detailOffline = await swFetch(page, '/api/v1/reviews/rv_sw_1');
    expect(detailOffline.offline).toBe('1');
    expect(detailOffline.data.expected_version).toBe(2);
    const metaOffline = await swFetch(page, '/api/v1/assets/a_meta');
    expect(metaOffline.offline).toBe('1');
    expect(metaOffline.data.rev).toBe(2);
    const thumbOffline = await swFetch(page, '/api/v1/assets/a_img/thumb');
    expect(thumbOffline.status).toBe(200);
    expect(thumbOffline.offline).toBe('1');
    const imageOffline = await swFetch(page, '/api/v1/assets/a_img/content');
    expect(imageOffline.status).toBe(200);
    expect(imageOffline.offline).toBe('1');
    const videoOffline = await swFetch(page, '/api/v1/assets/a_vid/content');
    expect(videoOffline.ok).toBe(false);

    // Offline reload renders the cached app shell + cached review queue.
    await page.goto('/#/review');
    await expect(page.locator('.shell')).toBeVisible({ timeout: 15_000 });
    await expect(page.locator('.queue-card')).toHaveCount(1, { timeout: 15_000 });
    await expect(page.getByTestId('offline-banner')).toContainText('離線模式');
    await expect(page.getByText(/離線模式（唯讀）/)).toBeVisible();
    await expect(page.locator('h2.panel-title', { hasText: '離線快取／唯讀待同步' })).toBeVisible();

    // Offline verdict is queued in token-scoped localStorage instead of POSTing.
    await page.getByRole('button', { name: 'pass 通過' }).click();
    await expect(page.getByText(/離線唯讀：rv_sw_1 → pass 已暫存待同步/)).toBeVisible();
    const pendingKeys = await page.evaluate(() =>
      Object.keys(window.localStorage).filter((key) => key.endsWith(':pending-verdicts')),
    );
    expect(pendingKeys).toHaveLength(1);
    expect(pendingKeys[0]).toMatch(/^tela-offline-v2:[0-9a-f]{16}:pending-verdicts$/);

    await context.setOffline(false);
    await page.evaluate(() => window.dispatchEvent(new Event('online')));

    // SW CLEAR_API_CACHE removes every tela-api-* bucket but keeps the shell cache.
    await page.evaluate(() => navigator.serviceWorker.controller?.postMessage({ type: 'CLEAR_API_CACHE' }));
    await expect
      .poll(async () => page.evaluate(async () => (await caches.keys()).filter((name) => name.startsWith('tela-api-')).length))
      .toBe(0);
    const remainingCaches = await page.evaluate(() => caches.keys());
    expect(remainingCaches.some((name) => /^tela-shell-[0-9a-f]{10}$/.test(name))).toBe(true);

    expect(pageErrors).toEqual([]);
  });
});
