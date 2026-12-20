import { expect, gotoRoute, statTile, test } from './test';

test.describe('總覽（Live）', () => {
  test('renders dashboard data from /api/v1 fixtures and navigates', async ({ page }) => {
    await gotoRoute(page, 'overview');

    await expect(page.locator('h1.page-title')).toContainText('總覽（Live）');

    const healthTile = statTile(page, '後端健康');
    await expect(healthTile.locator('.stat-value')).toHaveText('ok');
    await expect(healthTile).toContainText('Linux · x86_64 · Python 3.12.8');

    await expect(statTile(page, '佇列').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, /待審$/).locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '待審批').locator('.stat-value')).toHaveText('1');
    await expect(statTile(page, 'API keys').locator('.stat-value')).toHaveText('1/2');

    await expect(page.locator('.content')).toContainText('deterministic mock engine (e2e fixture)');
    await expect(page.locator('.content')).toContainText('verified');
    await expect(page.locator('.content')).toContainText('render · EP07-01');
    await expect(page.locator('.content')).toContainText('apr_pending_1');
    await expect(page.locator('.content')).toContainText('prompt.write');
    await expect(page.locator('.content')).toContainText('api_key.created');

    // W4 Operations (read-only) tiles: disk / c-scan unknown / backups none / gpu leases
    await expect(statTile(page, '磁碟空間')).toContainText('free');
    await expect(statTile(page, 'C: 掃描 baseline').locator('.stat-value')).toHaveText('unknown');
    await expect(statTile(page, 'C: 掃描 baseline')).toContainText('尚無 baseline／尚未執行');
    await expect(statTile(page, '備份（GET /system/backups）').locator('.stat-value')).toHaveText('none');
    await expect(statTile(page, 'GPU 租約').locator('.stat-value')).toHaveText('1 active');

    await page.locator('.page-header').getByRole('button', { name: '生成任務 →' }).click();
    await expect(page).toHaveURL(/#\/jobs$/);
    await expect(page.locator('h1.page-title')).toContainText('生成任務（Live）');
    await expect(page.locator('.content')).toContainText('job_running');
  });

  test('engine probe posts Idempotency and shows notice + refreshed state', async ({ page, api }) => {
    await gotoRoute(page, 'overview');
    const mockRow = page.locator('tr', { hasText: 'deterministic mock engine' });
    await expect(mockRow).toBeVisible();

    await mockRow.getByRole('button', { name: '能力探測' }).click();

    await expect(page.getByText('已探測引擎 mock：verified')).toBeVisible();
    await expect(page.getByText('上一個操作：probe mock → verified（health healthy）')).toBeVisible();

    const probeRequests = api.requests.filter((r) => r.method === 'POST' && r.path === '/engines/mock/probe');
    expect(probeRequests).toHaveLength(1);
    expect(probeRequests[0].headers.authorization).toBe('Bearer tela_e2e_admin_token');
  });

  test('shows error state on failed overview fetch and recovers on retry', async ({ page, api }) => {
    // React StrictMode issues the initial overview effect twice; fail both attempts.
    api.failNext('GET', '/system/host', 500, { code: 'internal_error', message: 'host probe failed' });
    api.failNext('GET', '/system/host', 500, { code: 'internal_error', message: 'host probe failed' });

    await gotoRoute(page, 'overview');

    const errorBlock = page.locator('.live-error');
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('總覽資料讀取失敗');
    await expect(errorBlock).toContainText('HTTP 500');
    await expect(errorBlock).toContainText('internal_error');
    await expect(errorBlock).toContainText('host probe failed');

    await errorBlock.getByRole('button', { name: '重新整理' }).click();

    await expect(statTile(page, '後端健康').locator('.stat-value')).toHaveText('ok');
    await expect(page.locator('.live-error')).toHaveCount(0);
  });
});
