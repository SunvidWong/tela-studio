import { expect, gotoRoute, statTile, test } from './test';

test.describe('系統狀態／GPU 歷史／C: 掃描歷史／OpenAPI 摘要（Live）', () => {
  test('settings system tab renders all four new panels with live fixture data', async ({ page, api }) => {
    await gotoRoute(page, 'settings');
    await page.getByRole('tab', { name: '系統狀態與 API' }).click();

    const statusPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '系統狀態總覽（GET /system/status；唯讀彙總）' }),
    });
    await expect(statusPanel).toBeVisible();
    await expect(statusPanel).toContainText('status：ok');
    await expect(statusPanel).toContainText(/service\s*ok/);
    await expect(statusPanel).toContainText(/gpu_history\s*available/);
    await expect(statusPanel).toContainText(/c_scan\s*unknown/);
    await expect(statusPanel).toContainText(/c_scan_history\s*available/);
    await expect(statusPanel).toContainText(/backups\s*none/);
    await expect(statusPanel).toContainText('total 4 · active 2');
    await expect(statusPanel).toContainText('job_running');
    await expect(statusPanel).toContainText('job_parked');
    await expect(statusPanel).toContainText('engine crashed twice');

    const gpuHistoryPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'GPU 指標歷史（GET /system/gpu/history；唯讀）' }),
    });
    await expect(gpuHistoryPanel).toBeVisible();
    await expect(gpuHistoryPanel).toContainText('status：available');
    await expect(gpuHistoryPanel).toContainText('NVIDIA RTX 6000D');
    await expect(gpuHistoryPanel).toContainText('samples 2');
    await expect(gpuHistoryPanel).toContainText('19 / 12 / 26 / 26%');
    await expect(gpuHistoryPanel).toContainText('python.exe');
    await expect(gpuHistoryPanel).toContainText('最新樣本利用率小圖');

    await expect(gpuHistoryPanel.getByLabel('hours（0.05–720）')).toHaveValue('24');
    await gpuHistoryPanel.getByLabel('hours（0.05–720）').fill('6');
    await gpuHistoryPanel.getByLabel('limit（1–5000）').fill('5');
    await gpuHistoryPanel.getByRole('button', { name: '重新整理' }).click();
    await expect
      .poll(() =>
        api.requests.some(
          (r) =>
            r.method === 'GET' &&
            r.path === '/system/gpu/history' &&
            r.query.hours === '6' &&
            r.query.limit === '5',
        ),
      )
      .toBe(true);

    const cscanHistoryPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'C: 掃描歷史與告警（GET /system/c-scan/history；唯讀）' }),
    });
    await expect(cscanHistoryPanel).toBeVisible();
    await expect(cscanHistoryPanel).toContainText('status：available');
    await expect(cscanHistoryPanel).toContainText('alert_entries 1');
    await expect(cscanHistoryPanel).toContainText('c-scan-e2e-2');
    await expect(cscanHistoryPanel).toContainText('FOUND');
    await expect(cscanHistoryPanel).toContainText('findings_threshold_exceeded');
    await expect(cscanHistoryPanel).toContainText('c-scan-e2e-1');
    await expect(cscanHistoryPanel).toContainText('paths_included：false');
    await cscanHistoryPanel.getByLabel('include_findings（顯示路徑明細）').check();
    await expect
      .poll(() =>
        api.requests.some(
          (r) =>
            r.method === 'GET' &&
            r.path === '/system/c-scan/history' &&
            r.query.include_findings === 'true',
        ),
      )
      .toBe(true);

    const openApiPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'OpenAPI 摘要（GET /system/openapi-summary；唯讀）' }),
    });
    await expect(openApiPanel).toBeVisible();
    await expect(statTile(page, 'OpenAPI paths').locator('.stat-value')).toHaveText('182');
    await expect(statTile(page, 'Operations').locator('.stat-value')).toHaveText('222');
    await expect(statTile(page, 'Schemas').locator('.stat-value')).toHaveText('64');
    await expect(openApiPanel).toContainText('HTTPBearer');
    await expect(openApiPanel).toContainText('system');
    await expect(openApiPanel).toContainText('pipeline · 28');

    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/system/status' &&
          r.query.recent_limit === '5',
      ),
    ).toBe(true);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/system/openapi-summary'),
    ).toBe(true);
  });

  test('overview renders compact system status panel', async ({ page, api }) => {
    await gotoRoute(page, 'overview');
    const panel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '系統狀態總覽（GET /system/status；唯讀彙總）' }),
    });
    await expect(panel).toBeVisible();
    await expect(panel).toContainText(/service\s*ok/);
    await expect(panel).toContainText(/gpu_history\s*available/);
    await expect(panel).toContainText(/backups\s*none/);
    await expect(statTile(page, '服務狀態').locator('.stat-value')).toHaveText('ok');
    await expect(statTile(page, 'GPU 歷史樣本').locator('.stat-value')).toHaveText('available');
    await expect(statTile(page, 'C: 掃描告警').locator('.stat-value')).toHaveText('1');
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/system/status' &&
          r.query.recent_limit === '5',
      ),
    ).toBe(true);
  });
});
