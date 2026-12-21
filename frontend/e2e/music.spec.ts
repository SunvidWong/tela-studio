import { expect, gotoRoute, statTile, test } from './test';

test.describe('音樂與音效（Live）', () => {
  test('loads library, tracks and delivery gate; selects music into the episode cut', async ({ page, api }) => {
    await gotoRoute(page, 'music');

    await expect(page.locator('h1.page-title')).toContainText('音樂與音效（Live）');
    await expect(page.getByLabel('集數')).toHaveValue('EP07');
    await expect(statTile(page, '音樂庫').locator('.stat-value')).toHaveText('1');
    await expect(statTile(page, '音軌').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '交付 gate').locator('.stat-value')).toHaveText('阻擋 1');
    await expect(statTile(page, '交付 gate')).toContainText('checked 2 · allowed 1');
    await expect(statTile(page, '本次候選').locator('.stat-value')).toHaveText('0');

    const gatePanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '交付 gate 與 license 提示' }),
    });
    await expect(gatePanel).toContainText('gate 阻擋 1');
    await expect(gatePanel).toContainText('music_colors_v2');
    await expect(gatePanel).toContainText('license_unverified');

    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/audio/delivery-gate' &&
          r.query.episode_id === 'EP07' &&
          r.query.informative === 'true',
      ),
    ).toBe(true);
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/audio/tracks' &&
          r.query.episode === 'EP07',
      ),
    ).toBe(true);
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/library/music' &&
          r.query.episode === 'EP07',
      ),
    ).toBe(true);

    await page.getByRole('tab', { name: /音樂庫/ }).click();
    const libraryPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '音樂庫（GET /library/music）' }),
    });
    await expect(libraryPanel).toContainText('music_colors_v2');
    await expect(libraryPanel).toContainText('light acoustic ukulele');

    await libraryPanel.getByRole('button', { name: '選用' }).click();

    await expect(
      page.getByText('已選用 music_colors_v2 套入 cut cut_ep07_v1 v2（license_status unverified；deliverable=false）'),
    ).toBeVisible();
    const selectionPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '選用結果' }),
    });
    await expect(selectionPanel).toContainText('selection sel_e2e_1');
    await expect(selectionPanel).toContainText('cut cut_ep07_v1 v2（draft）');
    await expect(selectionPanel).toContainText('license_unverified');
    await expect(selectionPanel).toContainText('music:music_colors_v2@v2');

    const select = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/episodes/EP07/music:select',
    );
    expect(select).toBeTruthy();
    expect(select!.headers['idempotency-key']).toBeTruthy();
    expect(select!.body).toEqual({ asset_id: 'music_colors_v2', track_type: 'music' });

    await page.getByRole('tab', { name: /音軌 \/ audio tracks/ }).click();
    const tracksPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '音軌／音訊資產（GET /audio/tracks）' }),
    });
    await expect(tracksPanel).toContainText('music_colors_v2');
    await expect(tracksPanel).toContainText('sfx_garden_v1');

    await tracksPanel.getByLabel('type').selectOption('sfx');
    await expect(tracksPanel).toContainText('sfx_garden_v1');
    await expect(tracksPanel.locator('tr', { hasText: 'music_colors_v2' })).toHaveCount(0);
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/audio/tracks' &&
          r.query.type === 'sfx' &&
          r.query.episode === 'EP07',
      ),
    ).toBe(true);
  });

  test('generates music and sfx, shows fake adapter metadata and looks up a generation', async ({ page, api }) => {
    await gotoRoute(page, 'music');

    await page.getByRole('button', { name: '生成配樂（POST /audio/music:generate）' }).click();

    await expect(
      page.getByText('已生成 music musicgen_e2e_1：asset music_e2e_1（license_status unverified；deliverable=false）'),
    ).toBeVisible();
    const resultBox = page.locator('.result-box', { hasText: 'generation' }).first();
    await expect(resultBox).toContainText('musicgen_e2e_1');
    await expect(resultBox).toContainText('fake adapter：fake-ace-step ace-step-1.5-fake');
    await expect(resultBox).toContainText('asset metadata.placeholder=true');
    await expect(resultBox).toContainText('music_e2e_1 v1 · 12.25s');

    const musicPost = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/audio/music:generate',
    );
    expect(musicPost).toBeTruthy();
    expect(musicPost!.headers['idempotency-key']).toBeTruthy();
    expect(musicPost!.body).toMatchObject({
      prompt: 'playful ukulele and glockenspiel, storybook, warm',
      style: 'light acoustic ukulele, glockenspiel, storybook, warm',
      bpm: 92,
      duration_sec: 12.25,
      instrumental: true,
      episode_id: 'EP07',
      language: 'en',
      title: null,
      lyrics: null,
      provider: null,
    });

    const lookupPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '查詢 generation' }),
    });
    await lookupPanel.getByLabel('generation id').fill('musicgen_e2e_1');
    await lookupPanel.getByRole('button', { name: '查詢 generation' }).click();
    await expect(page.getByText('已載入 generation musicgen_e2e_1（succeeded）')).toBeVisible();
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/audio/generations/musicgen_e2e_1',
      ),
    ).toBe(true);

    await page.getByRole('tab', { name: /音效／環境音/ }).click();
    await expect(page.getByLabel(/duration_sec（預設 2/)).toHaveValue('2');
    await page.getByRole('button', { name: '生成音效（POST /audio/sfx:generate）' }).click();

    await expect(
      page.getByText('已生成 sfx sfxgen_e2e_2：asset sfx_e2e_2（license_status unverified；deliverable=false）'),
    ).toBeVisible();
    const sfxPost = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/audio/sfx:generate',
    );
    expect(sfxPost).toBeTruthy();
    expect(sfxPost!.body.duration_sec).toBe(2);
    await expect(page.locator('.result-box', { hasText: 'sfxgen_e2e_2' }).first()).toContainText(
      'fake adapter：fake-sfx-step sfx-step-fake',
    );
  });

  test('shows 409 delivery_blocked for non-informative gate check', async ({ page, api }) => {
    await gotoRoute(page, 'music');
    await expect(page.locator('h2.panel-title', { hasText: '交付 gate 與 license 提示' })).toBeVisible();

    await page.getByRole('button', { name: '非 informative 檢查（409）' }).click();

    const errorBlock = page.locator('.live-error');
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('操作失敗');
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('delivery_blocked');
    await expect(errorBlock).toContainText('音訊交付 gate 阻擋');

    const strict = api.requests.find(
      (r) =>
        r.method === 'GET' &&
        r.path === '/audio/delivery-gate' &&
        r.query.episode_id === 'EP07' &&
        r.query.informative !== 'true',
    );
    expect(strict).toBeTruthy();
  });

  test('shows error states for music library, tracks and retries', async ({ page, api }) => {
    api.failUntilCleared('GET', '/library/music', 500, {
      code: 'internal_error',
      message: 'music library unavailable',
    });
    api.failUntilCleared('GET', '/audio/tracks', 500, {
      code: 'internal_error',
      message: 'track store unavailable',
    });

    await gotoRoute(page, 'music');
    await page.getByRole('tab', { name: /音樂庫/ }).click();

    const libraryError = page.locator('.live-error', { hasText: '讀取音樂庫失敗' });
    await expect(libraryError).toBeVisible();
    await expect(libraryError).toContainText('HTTP 500');
    await expect(libraryError).toContainText('music library unavailable');

    await page.getByRole('tab', { name: /音軌 \/ audio tracks/ }).click();
    const tracksError = page.locator('.live-error', { hasText: '讀取音軌失敗' });
    await expect(tracksError).toBeVisible();
    await expect(tracksError).toContainText('HTTP 500');

    api.clearFailures();
    await page.getByRole('tab', { name: /音樂庫/ }).click();
    const libraryErrorAgain = page.locator('.live-error', { hasText: '讀取音樂庫失敗' });
    await expect(libraryErrorAgain).toBeVisible();
    await libraryErrorAgain.getByRole('button', { name: '重新整理' }).click();
    await expect(page.getByRole('tab', { name: /音樂庫/ })).toContainText('1');
  });
});
