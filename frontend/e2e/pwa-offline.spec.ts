import { expect, gotoRoute, test } from './test';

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
    expect(manifest.icons.length).toBeGreaterThanOrEqual(2);
    const sizes = manifest.icons.map((icon: { sizes: string }) => icon.sizes);
    expect(sizes).toContain('192x192');
    expect(sizes).toContain('512x512');

    const iconResponse = await page.request.get('/icons/icon-192.png');
    expect(iconResponse.ok()).toBe(true);
    expect(iconResponse.headers()['content-type']).toContain('image/png');

    const swResponse = await page.request.get('/sw.js');
    expect(swResponse.ok()).toBe(true);
    const swText = await swResponse.text();
    expect(swText).toContain('tela-shell-v1');
    expect(swText).toContain('/api/v1/reviews/queue');
    expect(swText).toContain('tela-api-');
    expect(swText).toContain('/api/v1/library/assets/');
    expect(swText).toContain("request.method !== 'GET'");
  });

  test('review center shows cached queue offline, queues verdicts as pending and replays after reconnect', async ({
    page,
    api,
    context,
  }) => {
    await gotoRoute(page, 'review');
    await expect(page.locator('.queue-card')).toHaveCount(2);
    await expect(page.locator('h2.panel-title', { hasText: 'render · EP07-01' })).toBeVisible();

    // Queue load is cached in localStorage for offline fallback.
    await expect
      .poll(() =>
        page.evaluate(() => {
          const raw = window.localStorage.getItem('tela-offline-review-queue-v1');
          if (!raw) return 0;
          const parsed = JSON.parse(raw);
          return (parsed.entries?.__latest__?.records ?? []).length;
        }),
      )
      .toBeGreaterThanOrEqual(2);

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
    await expect(page.getByText(/離線待同步判定（1 筆；localStorage）/)).toBeVisible();

    expect(
      api.requests.filter((r) => r.method === 'POST' && r.path === '/reviews/rv_pending_1/verdict').length,
    ).toBe(verdictRequestsBefore);

    const pending = await page.evaluate(() => {
      const raw = window.localStorage.getItem('tela-offline-pending-verdicts-v1');
      return raw ? JSON.parse(raw) : [];
    });
    expect(pending).toHaveLength(1);
    expect(pending[0].review_id).toBe('rv_pending_1');
    expect(pending[0].verdict).toBe('pass');
    expect(pending[0].status).toBe('pending');
    expect(String(pending[0].idempotency_key)).toContain('offline-rv_pending_1');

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
    expect(posted[posted.length - 1].headers['idempotency-key']).toBe(pending[0].idempotency_key);
    expect(posted[posted.length - 1].body).toMatchObject({
      verdict: 'pass',
      expected_version: 2,
      subject_type: 'render',
      subject_id: 'EP07-01',
      gate: 'Q2',
    });

    const pendingAfter = await page.evaluate(() => {
      const raw = window.localStorage.getItem('tela-offline-pending-verdicts-v1');
      return raw ? JSON.parse(raw) : [];
    });
    expect(pendingAfter).toEqual([]);
    await expect(page.locator('h2.panel-title', { hasText: '離線待同步判定' })).toHaveCount(0);
    await expect(page.getByTestId('offline-banner')).toHaveCount(0);
  });
});
