import { expect, gotoRoute, test } from './test';

function readOfflineStorage(page: import('@playwright/test').Page) {
  return page.evaluate(() => {
    const keys = Object.keys(window.localStorage).filter((key) =>
      key.startsWith('tela-offline-v2:'),
    );
    const parse = (key: string) => {
      const raw = window.localStorage.getItem(key);
      if (!raw) return null;
      try {
        return JSON.parse(raw);
      } catch {
        return null;
      }
    };
    const queueKey = keys.find((key) => key.endsWith(':review-queue'));
    const pendingKey = keys.find((key) => key.endsWith(':pending-verdicts'));
    return {
      keys,
      queueKey: queueKey ?? null,
      pendingKey: pendingKey ?? null,
      queue: queueKey ? parse(queueKey) : null,
      pending: pendingKey ? parse(pendingKey) : null,
    };
  });
}

test.describe('PWA 離線審核（manifest／service worker／offline review）', () => {
  test('serves manifest and service worker with offline review cache strategy', async ({ page }) => {
    await gotoRoute(page, 'overview');
    await expect(page.locator('link[rel="manifest"]')).toHaveAttribute('href', '/manifest.webmanifest');

    const manifestResponse = await page.request.get('/manifest.webmanifest');
    expect(manifestResponse.ok()).toBe(true);
    const manifest = await manifestResponse.json();
    expect(manifest.name).toContain('Tela Studio');
    expect(manifest.short_name).toBe('Tela Studio');
    expect(manifest.display).toBe('standalone');
    expect(manifest.start_url).toBe('/');
    expect(manifest.icons.length).toBeGreaterThanOrEqual(4);
    const sizes = manifest.icons.map((icon: { sizes: string }) => icon.sizes);
    expect(sizes).toContain('192x192');
    expect(sizes).toContain('512x512');
    const purposes = manifest.icons.map((icon: { purpose: string }) => icon.purpose);
    expect(purposes).toContain('any');
    expect(purposes).toContain('maskable');
    expect(purposes.every((purpose: string) => !purpose.includes(' '))).toBe(true);

    const iconResponse = await page.request.get('/icons/icon-192.png');
    expect(iconResponse.ok()).toBe(true);
    expect(iconResponse.headers()['content-type']).toContain('image/png');
    const maskableResponse = await page.request.get('/icons/icon-maskable-512.png');
    expect(maskableResponse.ok()).toBe(true);

    const swResponse = await page.request.get('/sw.js');
    expect(swResponse.ok()).toBe(true);
    const swText = await swResponse.text();
    expect(swText).toContain('tela-shell-');
    expect(swText).toContain('CLEAR_API_CACHE');
    expect(swText).toContain('/api/v1/reviews/queue');
    expect(swText).toContain('tela-api-');
    expect(swText).toContain('networkFirstApi');
    expect(swText).toContain('cacheFirstThumb');
    expect(swText).toContain('CONTENT_IMAGE_MAX_RESPONSE_BYTES');
    expect(swText).toContain('text/html');
    expect(swText).toContain('isNonShellNavigation');
    expect(swText).toContain("request.method !== 'GET'");
    // Dev-only HMR paths must no longer be cached by the SW.
    expect(swText).not.toContain("url.pathname.startsWith('/src/')");
    expect(swText).not.toContain("url.pathname.startsWith('/@vite/')");
  });

  test('review center shows cached queue offline, queues verdicts as pending and replays after reconnect', async ({
    page,
    api,
    context,
  }) => {
    await gotoRoute(page, 'review');
    await expect(page.locator('.queue-card')).toHaveCount(2);
    await expect(page.locator('h2.panel-title', { hasText: 'render · EP07-01' })).toBeVisible();

    // Queue load is cached in token-scoped localStorage for offline fallback.
    await expect
      .poll(async () => {
        const storage = await readOfflineStorage(page);
        return (storage.queue?.entries?.__latest__?.records ?? []).length;
      })
      .toBeGreaterThanOrEqual(2);
    const initialStorage = await readOfflineStorage(page);
    expect(initialStorage.queueKey).toMatch(/^tela-offline-v2:[0-9a-f]{16}:review-queue$/);
    expect(initialStorage.queueKey).not.toContain('tela_e2e_admin_token');

    await context.setOffline(true);
    await page.evaluate(() => window.dispatchEvent(new Event('offline')));

    await expect(page.getByTestId('offline-banner')).toBeVisible();
    await expect(page.getByTestId('offline-banner')).toContainText('離線模式');
    await expect(page.getByTestId('offline-banner')).toHaveAttribute('data-offline', 'true');

    // Reloading the queue offline falls back to the cached records (no error block).
    await page.getByRole('button', { name: '重新整理佇列' }).click();
    await expect(page.locator('.queue-card')).toHaveCount(2);
    await expect(page.locator('.live-error')).toHaveCount(0);
    await expect(page.getByText(/離線模式（唯讀）/)).toBeVisible();
    await expect(
      page.locator('h2.panel-title', { hasText: '待審佇列（GET /reviews/queue）［離線快取／唯讀待同步］' }),
    ).toBeVisible();

    const verdictRequestsBefore = api.requests.filter(
      (r) => r.method === 'POST' && r.path === '/reviews/rv_pending_1/verdict',
    ).length;

    await page.getByRole('button', { name: 'pass 通過' }).click();
    await expect(
      page.getByText(/離線唯讀：rv_pending_1 → pass 已暫存待同步/),
    ).toBeVisible();
    await expect(page.locator('h2.panel-title', { hasText: '離線待同步判定（1 筆' })).toBeVisible();

    expect(
      api.requests.filter((r) => r.method === 'POST' && r.path === '/reviews/rv_pending_1/verdict').length,
    ).toBe(verdictRequestsBefore);

    const pendingStorage = await readOfflineStorage(page);
    expect(pendingStorage.pendingKey).toMatch(/^tela-offline-v2:[0-9a-f]{16}:pending-verdicts$/);
    expect(pendingStorage.pending).toHaveLength(1);
    expect(pendingStorage.pending[0].review_id).toBe('rv_pending_1');
    expect(pendingStorage.pending[0].verdict).toBe('pass');
    expect(pendingStorage.pending[0].status).toBe('pending');
    expect(pendingStorage.pending[0].token_fp).toMatch(/^[0-9a-f]{16}$/);
    expect(initialStorage.queueKey?.split(':')[1]).toBe(pendingStorage.pending[0].token_fp);
    expect(String(pendingStorage.pending[0].idempotency_key)).toContain('offline-rv_pending_1');

    // Reconnect: banner switches to pending sync and queue reloads from fixtures.
    await context.setOffline(false);
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await expect(page.getByTestId('offline-banner')).toContainText('已恢復連線');
    await expect(page.getByTestId('offline-banner')).toHaveAttribute('data-pending', '1');
    await expect(page.getByText(/已恢復連線：重新載入審核佇列/)).toBeVisible();

    await page.getByRole('button', { name: '同步待同步判定' }).click();
    await expect(page.getByText(/待同步判定：成功 1 筆/)).toBeVisible();

    const posted = api.requests.filter(
      (r) => r.method === 'POST' && r.path === '/reviews/rv_pending_1/verdict',
    );
    expect(posted).toHaveLength(verdictRequestsBefore + 1);
    expect(posted[posted.length - 1].headers['idempotency-key']).toBe(pendingStorage.pending[0].idempotency_key);
    expect(posted[posted.length - 1].body).toMatchObject({
      verdict: 'pass',
      expected_version: 2,
      subject_type: 'render',
      subject_id: 'EP07-01',
      gate: 'Q2',
    });

    const storageAfter = await readOfflineStorage(page);
    expect(storageAfter.pending).toBeNull();
    await expect(page.locator('h2.panel-title', { hasText: '離線待同步判定' })).toHaveCount(0);
    await expect(page.getByTestId('offline-banner')).toHaveCount(0);
  });

  test('pending verdicts can be discarded and are cleared when token changes or is cleared', async ({
    page,
    context,
  }) => {
    await gotoRoute(page, 'review');
    await expect(page.locator('.queue-card')).toHaveCount(2);
    await expect
      .poll(async () => (await readOfflineStorage(page)).queueKey)
      .not.toBeNull();
    const oldQueueKey = (await readOfflineStorage(page)).queueKey;

    await context.setOffline(true);
    await page.evaluate(() => window.dispatchEvent(new Event('offline')));
    await page.getByRole('button', { name: 'pass 通過' }).click();
    await expect(page.locator('h2.panel-title', { hasText: '離線待同步判定（1 筆' })).toBeVisible();

    // P2: failed/stale entries can be discarded from the panel.
    const pendingPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '離線待同步判定' }),
    });
    await pendingPanel.getByRole('button', { name: '丟棄' }).click();
    await expect(page.getByText('已丟棄待同步判定：rv_pending_1 → pass')).toBeVisible();
    await expect(page.locator('h2.panel-title', { hasText: '離線待同步判定' })).toHaveCount(0);
    let storage = await readOfflineStorage(page);
    expect(storage.pendingKey).toBeNull();

    // Queue another pending verdict, reconnect, then switch token in settings.
    await page.getByRole('button', { name: 'pass 通過' }).click();
    await expect(page.locator('h2.panel-title', { hasText: '離線待同步判定（1 筆' })).toBeVisible();
    await context.setOffline(false);
    await page.evaluate(() => window.dispatchEvent(new Event('online')));

    await gotoRoute(page, 'settings');
    await page.getByLabel('API token 輸入').fill('tela_second_user_token');
    await page.getByRole('button', { name: '儲存 token' }).click();
    await expect(page.getByText(/已儲存 token/)).toBeVisible();

    storage = await readOfflineStorage(page);
    expect(storage.keys).toEqual([]);
    expect(storage.queueKey).toBeNull();
    expect(storage.pendingKey).toBeNull();
    expect(await page.evaluate((key) => window.localStorage.getItem(key), oldQueueKey ?? '')).toBeNull();

    // Reload a queue under the new token, then clear token: caches must disappear.
    await gotoRoute(page, 'review');
    await expect(page.locator('.queue-card')).toHaveCount(2);
    await expect
      .poll(async () => (await readOfflineStorage(page)).queueKey)
      .not.toBeNull();
    const newQueueKey = (await readOfflineStorage(page)).queueKey;
    expect(newQueueKey).not.toBe(oldQueueKey);

    await gotoRoute(page, 'settings');
    await page.getByRole('button', { name: '清除 token' }).click();
    await expect(page.getByText('已清除 token（localStorage）')).toBeVisible();
    storage = await readOfflineStorage(page);
    expect(storage.keys).toEqual([]);
    expect(await page.evaluate((key) => window.localStorage.getItem(key), newQueueKey ?? '')).toBeNull();
  });
});
