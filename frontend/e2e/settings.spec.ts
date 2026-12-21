import { expect, gotoRoute, statTile, test } from './test';

test.describe('設定（Live）', () => {
  test('shows API connection panel, saves and clears localStorage token', async ({ page }) => {
    await gotoRoute(page, 'settings');

    await expect(page.locator('h1.page-title')).toContainText('設定');
    await expect(page.locator('h2.panel-title', { hasText: 'API 連線與認證' })).toBeVisible();
    await expect(page.locator('.content')).toContainText('tela••••••••oken');

    await page.getByLabel('API token 輸入').fill('tela_new_secret_9999');
    await page.getByRole('button', { name: '儲存 token' }).click();

    await expect(
      page.getByText('已儲存 token 到瀏覽器 localStorage（介面只顯示遮罩；不寫入 log／console）'),
    ).toBeVisible();
    expect(await page.evaluate(() => window.localStorage.getItem('tela-api-token'))).toBe(
      'tela_new_secret_9999',
    );
    await expect(page.locator('.content')).toContainText('tela••••••••9999');
    await expect(page.locator('body')).not.toContainText('tela_new_secret_9999');

    await page.getByRole('button', { name: '清除 token' }).click();
    await expect(page.getByText('已清除 token（localStorage）')).toBeVisible();
    expect(await page.evaluate(() => window.localStorage.getItem('tela-api-token'))).toBeNull();
    await expect(page.locator('.content')).toContainText('未設定 token');
  });

  test('runs health check and connection test against /health and /system/host', async ({ page, api }) => {
    await gotoRoute(page, 'settings');

    await page.getByRole('button', { name: '執行健康檢查' }).click();
    await expect(
      page.getByText('健康檢查成功：GET /health → ok；host Linux/x86_64 · Python 3.12.8'),
    ).toBeVisible();

    await page.getByRole('button', { name: '測試連線（/health + /system/host）' }).click();
    await expect(
      page.getByText('連線測試成功：GET /health + GET /system/host'),
    ).toBeVisible();
    await expect(
      page.locator('.info-note', { hasText: '連線成功：health=' }),
    ).toContainText('host=Linux / x86_64 / Python 3.12.8');

    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/health')).toBe(true);
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/system/host')).toBe(true);
  });

  test('renders live Operations tiles and panels without faking scan/backup data', async ({ page }) => {
    await gotoRoute(page, 'settings');

    await expect(statTile(page, '磁碟空間')).toContainText('free');
    await expect(statTile(page, 'C: 掃描 baseline').locator('.stat-value')).toHaveText('unknown');
    await expect(statTile(page, '備份（GET /system/backups）').locator('.stat-value')).toHaveText('none');
    await expect(statTile(page, 'GPU 租約').locator('.stat-value')).toHaveText('1 active');
    const gpuTile = statTile(page, 'GPU 即時指標');
    await expect(gpuTile.locator('.stat-value')).toHaveText('12%');
    await expect(gpuTile).toContainText('NVIDIA RTX 6000D');
    await expect(gpuTile).toContainText('1234/85651 MB');
    await expect(gpuTile).toContainText('34°C');
    await expect(gpuTile).toContainText('+1 卡');

    const gpuPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'GPU 即時指標（GET /system/gpu' }),
    });
    await expect(gpuPanel).toContainText('status：available');
    await expect(gpuPanel).toContainText('NVIDIA RTX 6000D');
    await expect(gpuPanel).toContainText('12%');
    await expect(gpuPanel).toContainText('1234 / 85651 MB');
    await expect(gpuPanel).toContainText('34°C');
    await expect(gpuPanel).toContainText('NVIDIA GeForce GTX 1660 Ti');
    await expect(gpuPanel).toContainText('66.1%');
    await expect(gpuPanel).toContainText('51°C');

    const diskPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '磁碟用量' }),
    });
    await expect(diskPanel).toContainText('<tela-root>');
    await expect(diskPanel).toContainText('low_space');

    const backupsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '備份狀態' }),
    });
    await expect(backupsPanel).toContainText('尚無備份紀錄（none）');

    await page.getByRole('tab', { name: /env／C: 守衛/ }).click();
    const cscanPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'C: 零寫入掃描 baseline' }),
    });
    await expect(cscanPanel).toContainText('status：unknown');
    await expect(cscanPanel).toContainText('scan_executed：false');
    await expect(cscanPanel).toContainText('這不是「掃描通過」，UI 不顯示 0 新檔');

    await page.getByRole('tab', { name: /音訊政策、審核與備份/ }).click();
    const externalPolicy = page.locator('button.policy-card', { hasText: 'external_dub' });
    await externalPolicy.click();
    await expect(externalPolicy).toHaveAttribute('aria-pressed', 'true');
    await page.getByRole('button', { name: '儲存預設音訊政策' }).click();
    await expect(page.getByText(/已儲存預設音訊政策 = external_dub/)).toBeVisible();

    await page.getByRole('tab', { name: /授權與安全/ }).click();
    await expect(page.locator('.content')).toContainText('MiniMax H3 Community License（含地區限制）');
    await expect(page.locator('.content')).toContainText('Apache 2.0');
  });
});
