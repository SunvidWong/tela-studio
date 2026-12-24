import { expect, gotoRoute, statTile, test } from './test';

test.describe('總覽（Live）', () => {
  test('renders dashboard data from /api/v1 fixtures and navigates', async ({ page, api }) => {
    await gotoRoute(page, 'overview');

    await expect(page.locator('h1.page-title')).toContainText('總覽（Live）');

    const healthTile = statTile(page, '後端健康');
    await expect(healthTile.locator('.stat-value')).toHaveText('ok');
    await expect(healthTile).toContainText('Linux · x86_64 · Python 3.12.8');

    await expect(statTile(page, '佇列').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '引擎').locator('.stat-value')).toHaveText('1/2 啟用');
    await expect(statTile(page, '引擎')).toContainText('1 個健康 · 1 provisional');
    await expect(statTile(page, '用量成本').locator('.stat-value')).toHaveText('$0.25');
    await expect(statTile(page, /待審$/).locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '待審批').locator('.stat-value')).toHaveText('1');
    await expect(statTile(page, 'API keys').locator('.stat-value')).toHaveText('1/2');
    await expect(statTile(page, 'Agent 連線').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '全部資產').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '最近 Audit').locator('.stat-value')).toHaveText('5');

    await expect(page.locator('.content')).toContainText('deterministic mock engine (e2e fixture)');
    await expect(page.locator('.content')).toContainText('verified');
    await expect(page.locator('.content')).toContainText('render · EP07-01');
    await expect(page.locator('.content')).toContainText('apr_pending_1');
    await expect(page.locator('.content')).toContainText('prompt.write');
    await expect(page.locator('.content')).toContainText('api_key.created');

    // 專案體檢 compact panel (GET /health/project)
    const healthPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '項目體檢（GET /health/project）' }),
    });
    await expect(healthPanel).toBeVisible();
    await expect(healthPanel).toContainText('blocking 0');
    await expect(healthPanel).toContainText('warnings 3');
    await expect(healthPanel).toContainText('mock_engine_only');
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/health/project')).toBe(true);

    // W4 Operations (read-only) tiles: disk / c-scan unknown / backups none / gpu leases
    await expect(statTile(page, '磁碟空間')).toContainText('free');
    await expect(statTile(page, 'C: 掃描 baseline').locator('.stat-value')).toHaveText('unknown');
    await expect(statTile(page, 'C: 掃描 baseline')).toContainText('尚無 baseline／尚未執行');
    await expect(statTile(page, '備份（GET /system/backups）').locator('.stat-value')).toHaveText('none');
    await expect(statTile(page, 'GPU 租約').locator('.stat-value')).toHaveText('1 active');
    const gpuTile = statTile(page, 'GPU 即時指標');
    await expect(gpuTile.locator('.stat-value')).toHaveText('12%');
    await expect(gpuTile).toContainText('NVIDIA RTX 6000D');
    await expect(gpuTile).toContainText('1234/85651 MB');
    await expect(gpuTile).toContainText('34°C');
    const gpuPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'GPU 即時指標（GET /system/gpu' }),
    });
    await expect(gpuPanel).toContainText('NVIDIA GeForce GTX 1660 Ti');
    await expect(gpuPanel).toContainText('66.1%');
    await expect(gpuPanel).toContainText('51°C');
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/system/gpu')).toBe(true);

    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/audit/events' && r.query.limit === '5',
      ),
    ).toBe(true);
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/assets' &&
          r.query.limit === '1' &&
          r.query.offset === '0',
      ),
    ).toBe(true);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/agents/connections'),
    ).toBe(true);
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/api-keys')).toBe(true);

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
    // Fail every attempt until explicitly cleared so this does not depend on StrictMode fetch counts.
    api.failUntilCleared('GET', '/system/host', 500, {
      code: 'internal_error',
      message: 'host probe failed',
    });

    await gotoRoute(page, 'overview');

    const errorBlock = page.locator('.live-error');
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('總覽資料讀取失敗');
    await expect(errorBlock).toContainText('HTTP 500');
    await expect(errorBlock).toContainText('internal_error');
    await expect(errorBlock).toContainText('host probe failed');

    api.clearFailures();
    await errorBlock.getByRole('button', { name: '重新整理' }).click();

    await expect(statTile(page, '後端健康').locator('.stat-value')).toHaveText('ok');
    await expect(page.locator('.live-error')).toHaveCount(0);
  });

  test('shows blocked project health state and recovers from a health API error', async ({ page, api }) => {
    api.failUntilCleared('GET', '/health/project', 500, {
      code: 'internal_error',
      message: 'health probe crashed',
    });
    await gotoRoute(page, 'overview');

    const healthPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '項目體檢（GET /health/project）' }),
    });
    const errorBlock = healthPanel.locator('.live-error', { hasText: '讀取項目體檢失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 500');
    await expect(errorBlock).toContainText('health probe crashed');

    api.clearFailures();
    api.projectHealthBlocked = true;
    await errorBlock.getByRole('button', { name: '重新整理' }).click();

    await expect(healthPanel).toContainText('blocked');
    await expect(healthPanel).toContainText('blocking 1');
    await expect(healthPanel).toContainText('no_engine_available');
    await expect(healthPanel).toContainText('卡住 · no_engine_available');
    await expect(healthPanel).toContainText('沒有可用的生成引擎');
    await expect(healthPanel).not.toContainText('warnings 3');

    api.projectHealthBlocked = false;
    await healthPanel.getByRole('button', { name: '重新整理' }).click();
    await expect(healthPanel).toContainText('warning');
    await expect(healthPanel).toContainText('blocking 0');
    await expect(healthPanel).toContainText('warnings 3');
  });
});
