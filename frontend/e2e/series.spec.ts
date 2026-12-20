import { expect, gotoRoute, statTile, test } from './test';

test.describe('系列（Live）', () => {
  test('lists series, switches tabs and saves audio_policy via PUT', async ({ page, api }) => {
    await gotoRoute(page, 'series');

    await expect(page.locator('h1.page-title')).toContainText('系列（Live）');
    await expect(page.locator('.content')).toContainText('EP07');
    await expect(page.locator('.content')).toContainText('Colors All Around');
    await expect(page.locator('.content')).toContainText('EP08');
    await expect(statTile(page, 'audio_policy').locator('.stat-value')).toHaveText('native');

    await page.getByRole('tab', { name: /Kiko 冒險系列/ }).click();
    await expect(page.locator('.content')).toContainText('K01');
    await expect(page.locator('.content')).toContainText('Kiko 的冒險');
    await expect(statTile(page, 'audio_policy').locator('.stat-value')).toHaveText('native_music_off');

    await page.getByRole('tab', { name: /Ollie 兒童英語系列/ }).click();
    await expect(statTile(page, 'audio_policy').locator('.stat-value')).toHaveText('native');

    await page.locator('button.policy-card', { hasText: 'native_music_off' }).click();
    await expect(page.locator('.content')).toContainText('尚未儲存：目前選 native_music_off，已儲存值為 native');

    await page.getByRole('button', { name: '儲存音訊政策' }).click();

    await expect(page.getByText('已儲存 ollie 的 audio_policy = native_music_off（version v3）')).toBeVisible();
    await expect(statTile(page, 'audio_policy').locator('.stat-value')).toHaveText('native_music_off');

    const put = api.requests.find((r) => r.method === 'PUT' && r.path === '/series/ollie/audio-policy');
    expect(put).toBeTruthy();
    expect(put!.body).toEqual({ expected_version: 2, audio_policy: 'native_music_off' });
    expect(put!.headers['idempotency-key']).toBeTruthy();
    expect(put!.headers.authorization).toBe('Bearer tela_e2e_admin_token');
  });

  test('surfaces 409 stale_version when saving audio_policy with old version', async ({ page, api }) => {
    api.failNext('PUT', '/series/ollie/audio-policy', 409, {
      code: 'stale_version',
      message: '系列版本已更新',
      details: { current_version: 3 },
    });

    await gotoRoute(page, 'series');
    await page.locator('button.policy-card', { hasText: 'external_dub' }).click();
    await page.getByRole('button', { name: '儲存音訊政策' }).click();

    const errorBlock = page.locator('.live-error');
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('儲存音訊政策失敗');
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('stale_version');
    await expect(errorBlock).toContainText('目前版本：3');
    await expect(errorBlock).toContainText('重新整理取得最新版本');
  });

  test('creates an episode with POST /series/{id}/episodes', async ({ page, api }) => {
    await gotoRoute(page, 'series');

    await page.getByRole('button', { name: '＋ 新增集數' }).click();
    await page.getByLabel('集數 title').fill('Colors Everywhere');
    await page.getByLabel('number（選填）').fill('9');
    await page.getByLabel('priority').fill('2');
    await page.getByLabel('target_sentences（每行一句）').fill('Red and blue!\nGreen and yellow!');

    await page.getByRole('button', { name: '新增集數（POST）' }).click();

    await expect(page.getByText('已建立集數 EP09（Colors Everywhere）')).toBeVisible();
    await expect(page.locator('.content')).toContainText('EP09');
    await expect(page.locator('.content')).toContainText('Colors Everywhere');

    const post = api.requests.find((r) => r.method === 'POST' && r.path === '/series/ollie/episodes');
    expect(post).toBeTruthy();
    expect(post!.body).toEqual({
      title: 'Colors Everywhere',
      number: 9,
      target_sentences: ['Red and blue!', 'Green and yellow!'],
      priority: 2,
    });
    expect(post!.headers['idempotency-key']).toBeTruthy();
  });
});
