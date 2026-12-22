import { expect, gotoRoute, statTile, test } from './test';

test.describe('剪輯時間線（Live）', () => {
  test('loads cuts, tracks, artifacts and audit report for the selected episode', async ({ page, api }) => {
    await gotoRoute(page, 'timeline');

    await expect(page.locator('h1.page-title')).toContainText('剪輯時間線（Live）');
    await expect(page.getByLabel('集數')).toHaveValue('EP07');
    await expect(statTile(page, '目前集數').locator('.stat-value')).toHaveText('EP07');
    await expect(statTile(page, 'cuts').locator('.stat-value')).toHaveText('1');

    const content = page.locator('.content');
    await expect(content).toContainText('cut_ep07_v1');
    await expect(content).toContainText('r_ep07_01');
    await expect(content).toContainText('music_colors_v2');
    await expect(content).toContainText('art_ep07_srt');
    await expect(content).toContainText('delivery_blocked=true');

    // Preview artifact text content through GET /artifacts/{id}/content
    const artifactRow = page.locator('tr', { hasText: 'art_ep07_srt' });
    await artifactRow.getByRole('button', { name: '看內容' }).click();
    await expect(page.getByText('artifact 內容預覽')).toBeVisible();
    await expect(page.locator('.result-box', { hasText: 'artifact 內容預覽' })).toContainText(
      'What color is it?',
    );

    const preview = api.requests.find(
      (r) => r.method === 'GET' && r.path === '/episodes/EP07/artifacts/art_ep07_srt/content',
    );
    expect(preview).toBeTruthy();
  });

  test('creates a new cut via POST /episodes/{ep}/cuts', async ({ page, api }) => {
    await gotoRoute(page, 'timeline');
    await expect(page.locator('tr', { hasText: 'cut_ep07_v1' }).first()).toBeVisible();

    await page.getByRole('button', { name: '＋ 新建 cut' }).click();
    await page.getByLabel('render_ids（每行一個；可先從既有 cut 帶入或貼上 render id）').fill('r_ep07_01\nr_ep07_02');
    await page.getByLabel('note（選填）', { exact: true }).fill('e2e cut');
    await page.getByRole('button', { name: '建立 cut（POST）' }).click();

    await expect(page.getByText('已建立 cut cut_ep07_v2（v2，2 片段；舊版保留）')).toBeVisible();
    await expect(page.locator('tr', { hasText: 'cut_ep07_v2' })).toBeVisible();

    const post = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/episodes/EP07/cuts',
    );
    expect(post).toBeTruthy();
    expect(post!.body).toEqual({ render_ids: ['r_ep07_01', 'r_ep07_02'], note: 'e2e cut' });
    expect(post!.headers['idempotency-key']).toBeTruthy();
  });

  test('patches clip trim, approves the cut and assembles (frozen state transition)', async ({ page, api }) => {
    await gotoRoute(page, 'timeline');
    await expect(page.locator('h2.panel-title', { hasText: '時間線 · cut_ep07_v1 v1' })).toBeVisible();

    await page.getByLabel('trim_head_frames').fill('10');
    await page.getByRole('button', { name: '儲存片段（PATCH /cuts/{id}）' }).click();
    await expect(
      page.getByText('已儲存片段 r_ep07_01 的 trim／fade（cut v2；舊版保留）'),
    ).toBeVisible();

    const patch = api.requests.find((r) => r.method === 'PATCH' && r.path === '/cuts/cut_ep07_v1');
    expect(patch).toBeTruthy();
    expect(patch!.body.expected_version).toBe(1);
    expect(patch!.body.clips).toEqual([
      expect.objectContaining({ render_id: 'r_ep07_01', trim_head_frames: 10 }),
    ]);
    expect(patch!.headers['idempotency-key']).toBeTruthy();

    const approveButton = page.getByRole('button', { name: '核准並凍結選片集' });
    await expect(approveButton).toBeEnabled();

    // The assemble button is disabled until the cut is frozen.
    const assembleButton = page.getByRole('button', { name: '送出 assemble' });
    await expect(assembleButton).toBeDisabled();

    await approveButton.click();
    await expect(
      page.getByText('已凍結選片集 cut_ep07_v1（v3，approved_by e2e-reviewer）'),
    ).toBeVisible();

    const approve = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/cuts/cut_ep07_v1/approve',
    );
    expect(approve).toBeTruthy();
    expect(approve!.body.expected_version).toBe(2);
    expect(approve!.headers['idempotency-key']).toBeTruthy();

    await expect(assembleButton).toBeEnabled();
    await assembleButton.click();
    await expect(
      page.getByText('assemble 已建立 job job_asm_1（planned；execute=false；placeholder=true）'),
    ).toBeVisible();
    await expect(page.locator('.result-box', { hasText: 'job job_asm_1' })).toContainText(
      'placeholder=true',
    );

    const assemble = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/episodes/EP07/assemble',
    );
    expect(assemble).toBeTruthy();
    expect(assemble!.body).toMatchObject({ cut_id: 'cut_ep07_v1', execute: false });
  });

  test('updates episode tracks via PATCH with expected_version', async ({ page, api }) => {
    await gotoRoute(page, 'timeline');

    const tracksPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Episode tracks' }),
    });
    await expect(tracksPanel).toContainText('music_colors_v2');

    await tracksPanel.getByLabel('asset_id', { exact: true }).fill('music_colors_v3');
    await tracksPanel.getByLabel('version', { exact: true }).fill('3');
    await tracksPanel.getByRole('button', { name: '設定 lane（PATCH tracks）' }).click();

    await expect(page.getByText('已更新 tracks（v2）；stale cuts 0、updated drafts 0')).toBeVisible();
    await expect(tracksPanel).toContainText('music_colors_v3');

    const patch = api.requests.find(
      (r) => r.method === 'PATCH' && r.path === '/episodes/EP07/tracks',
    );
    expect(patch).toBeTruthy();
    expect(patch!.body.expected_version).toBe(1);
    expect(patch!.body.tracks).toEqual([
      expect.objectContaining({ type: 'music', asset_id: 'music_colors_v3', version: '3' }),
    ]);
    expect(patch!.headers['idempotency-key']).toBeTruthy();
  });

  test('shows delivery_gate_failed error block with gate problems', async ({ page, api }) => {
    await gotoRoute(page, 'timeline');

    api.failNext('POST', '/episodes/EP07/deliver', 409, {
      code: 'delivery_gate_failed',
      message: 'delivery gate failed',
      details: {
        gates: [
          { gate: 'cut_frozen', passed: false, detail: {} },
          { gate: 'audio_license', passed: false, detail: {} },
        ],
        reasons: [
          {
            gate: 'cut_frozen',
            code: 'cut_not_frozen',
            message: 'no frozen cut exists for this episode',
          },
          {
            gate: 'audio_license',
            code: 'license_unverified',
            message: 'audio license unverified',
          },
        ],
      },
    });

    await page.getByRole('button', { name: '交付（deliver）' }).click();

    const errorBlock = page.locator('.live-error');
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('操作失敗');
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('delivery_gate_failed');
    await expect(errorBlock).toContainText(
      '[cut_frozen] cut_not_frozen：no frozen cut exists for this episode',
    );
    await expect(errorBlock).toContainText(
      '[audio_license] license_unverified：audio license unverified',
    );
    await expect(errorBlock).toContainText('交付 gate 未通過（見下方 gates／reasons');
    await expect(page.locator('.content')).toContainText(
      '交付 gate 未通過：請檢查上方 ErrorBlock 的 gates／reasons',
    );
  });

  test('previews a single cut clip inside its trimmed time window', async ({ page, api }) => {
    await gotoRoute(page, 'timeline');

    // Select clip #2 and trim its head to 12 frames (0.5s at 24fps).
    await page.locator('.timeline-clip', { hasText: 'r_ep07_02' }).click();
    const player = page.locator('[data-clip-player="r_ep07_02"]');
    await expect(player).toBeVisible();
    await expect(player).toContainText('0.08s');
    await expect(player).toContainText('12.25s');

    await page.getByLabel('trim_head_frames').fill('12');
    await page.getByRole('button', { name: '儲存片段（PATCH /cuts/{id}）' }).click();
    await expect(
      page.getByText('已儲存片段 r_ep07_02 的 trim／fade（cut v2；舊版保留）'),
    ).toBeVisible();

    await expect(player).toContainText('片段 0.50s → 12.25s');
    await expect(player).toContainText('來源 12.25s');

    // Play loads GET /assets/{render_id}/content (Bearer token, blob URL) and
    // starts inside the trimmed window (fixture webm is 1.5s long).
    await player.getByRole('button', { name: '播放片段' }).click();
    const video = player.locator('video');
    await expect(video).toBeVisible();
    const contentRequest = api.requests.find(
      (r) => r.method === 'GET' && r.path === '/assets/r_ep07_02/content',
    );
    expect(contentRequest).toBeTruthy();
    expect(contentRequest!.headers['authorization']).toBe('Bearer tela_e2e_admin_token');

    await expect
      .poll(async () => video.evaluate((el: HTMLVideoElement) => el.paused), { timeout: 5_000 })
      .toBe(false);
    const startedAt = await video.evaluate((el: HTMLVideoElement) => el.currentTime);
    expect(startedAt).toBeGreaterThanOrEqual(0.45);
    await expect(player).toContainText('暫停片段');

    // Playback stops automatically at min(trimmed end, media duration) = 1.5s.
    await expect
      .poll(async () => video.evaluate((el: HTMLVideoElement) => el.paused), { timeout: 5_000 })
      .toBe(true);
    const endAt = await video.evaluate((el: HTMLVideoElement) => el.currentTime);
    expect(endAt).toBeGreaterThanOrEqual(1.4);
    expect(endAt).toBeLessThanOrEqual(1.6);
    await expect(player).toContainText('播放片段');

    // Restarting after the window end clamps back to the trim start.
    await player.getByRole('button', { name: '⏮ 回到片段開頭' }).click();
    await expect
      .poll(async () => video.evaluate((el: HTMLVideoElement) => el.currentTime))
      .toBeLessThan(0.6);
  });

  test('clip player surfaces asset content errors', async ({ page, api }) => {
    await gotoRoute(page, 'timeline');

    api.failNext('GET', '/assets/r_ep07_01/content', 404, {
      code: 'not_found',
      message: 'missing render file',
    });
    const player = page.locator('[data-clip-player="r_ep07_01"]');
    await expect(player).toBeVisible();
    await player.getByRole('button', { name: '播放片段' }).click();

    await expect(player).toContainText('載入失敗');
    await expect(player.locator('[data-clip-player-error]')).toContainText('missing render file');
  });

  test('admin deletes an episode artifact with confirmation', async ({ page, api }) => {
    await gotoRoute(page, 'timeline');
    const artifactsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Artifacts（GET /episodes/EP07/artifacts）' }),
    });
    const row = artifactsPanel.locator('tr', { hasText: 'art_ep07_srt' });
    await expect(row.getByRole('button', { name: '刪除' })).toBeVisible();
    await row.getByRole('button', { name: '刪除' }).click();
    await row.getByRole('button', { name: '確認刪除' }).click();
    await expect(page.getByText(/已刪除 artifact art_ep07_srt（reclaimed 512 B/)).toBeVisible();
    const del = api.requests.find(
      (r) => r.method === 'DELETE' && r.path === '/artifacts/art_ep07_srt',
    );
    expect(del).toBeTruthy();
    expect(del!.query).toEqual({});
    await expect(artifactsPanel.locator('tr', { hasText: 'art_ep07_srt' })).toHaveCount(0);
    await expect(artifactsPanel).toContainText('尚無 artifacts');
  });

  test('non-admin hides artifact delete buttons', async ({ page, api }) => {
    api.principal = {
      agent: 'reader',
      scopes: ['read'],
      admin: false,
      series_restricted: false,
    };
    await gotoRoute(page, 'timeline');
    const artifactsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Artifacts（GET /episodes/EP07/artifacts）' }),
    });
    await expect(artifactsPanel.locator('tr', { hasText: 'art_ep07_srt' })).toBeVisible();
    await expect(artifactsPanel.getByRole('button', { name: '刪除' })).toHaveCount(0);
    await expect(artifactsPanel).toContainText('刪除（DELETE /artifacts/{id}）需要 produce 或 admin scope');
  });

  test('producer deletes an artifact but force stays admin-only', async ({ page, api }) => {
    api.principal = {
      agent: 'producer',
      scopes: ['read', 'produce'],
      admin: false,
      series_restricted: false,
    };
    await gotoRoute(page, 'timeline');
    const artifactsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Artifacts（GET /episodes/EP07/artifacts）' }),
    });
    const row = artifactsPanel.locator('tr', { hasText: 'art_ep07_srt' });
    await row.getByRole('button', { name: '刪除' }).click();
    await expect(row.getByRole('button', { name: '確認刪除' })).toBeVisible();
    await expect(row.getByRole('button', { name: 'cascade 刪除' })).toBeVisible();
    await expect(row.getByRole('button', { name: 'force 刪除（admin）' })).toHaveCount(0);
    await row.getByRole('button', { name: '確認刪除' }).click();
    await expect(page.getByText(/已刪除 artifact art_ep07_srt（reclaimed 512 B/)).toBeVisible();
    const del = api.requests.find(
      (r) => r.method === 'DELETE' && r.path === '/artifacts/art_ep07_srt',
    );
    expect(del).toBeTruthy();
    expect(del!.query).toEqual({});
    await expect(artifactsPanel.locator('tr', { hasText: 'art_ep07_srt' })).toHaveCount(0);
  });
});
