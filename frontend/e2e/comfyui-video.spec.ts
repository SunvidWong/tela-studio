import { expect, gotoRoute, statTile, test } from './test';

test.describe('ComfyUI 視頻（Live；SingularityV3）', () => {
  test('loads ComfyUI/VRAM/lease status, template defaults and empty history', async ({ page, api }) => {
    await gotoRoute(page, 'comfyui-video');

    await expect(page.locator('h1.page-title')).toContainText('ComfyUI 視頻（Live）');
    await expect(statTile(page, 'ComfyUI').locator('.stat-value')).toHaveText('可用');
    await expect(statTile(page, '9 節點（8 類）').locator('.stat-value')).toHaveText('8/8');
    await expect(statTile(page, '預設模型').locator('.stat-value')).toHaveText('5/5');
    await expect(statTile(page, 'GPU 顯存').locator('.stat-value')).toHaveText('85000 / 85651 MB');
    await expect(page.getByText('僅提交時用 GPU（lease）')).toBeVisible();

    await expect(page.locator('#comfy-video-image-asset')).toHaveValue('asset_e2e_ref');
    await expect(page.locator('#comfy-video-prompt-mode')).toHaveValue('same');
    await expect(page.locator('#comfy-video-segment-count')).toHaveValue('2');
    await expect(page.locator('#comfy-video-resolution')).toHaveValue('landscape_16_9');
    await expect(page.getByText('1920 × 1088')).toBeVisible();
    await expect(page.locator('#comfy-video-steps')).toHaveValue('8');
    await expect(page.locator('#comfy-video-high-steps')).toHaveValue('2');
    await expect(page.locator('#comfy-video-second-pass')).toBeChecked();
    await expect(page.locator('#comfy-video-seed')).toHaveValue('');
    await expect(page.locator('#comfy-video-unet')).toHaveValue(
      'Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_int8_convrot.safetensors',
    );
    await expect(page.getByText('目前沒有 ComfyUI 視頻紀錄')).toBeVisible();
    await expect(page.getByText('尚未提交視頻任務')).toBeVisible();

    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/comfyui-video/status')).toBe(true);
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/comfyui-video/templates')).toBe(true);
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/comfyui-video/history' && r.query.limit === '20',
      ),
    ).toBe(true);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/library/assets' && r.query.kind === 'image'),
    ).toBe(true);
  });

  test('submits SingularityV3 job, polls progress, completes with mp4 + thumbnail + params and history', async ({
    page,
    api,
  }) => {
    await gotoRoute(page, 'comfyui-video');
    await expect(page.locator('#comfy-video-image-asset')).toHaveValue('asset_e2e_ref');

    await page.locator('#comfy-video-prompt').fill('A cinematic lakeside transformation, no text.');
    await page.locator('#comfy-video-seed').fill('424242');
    await page.getByRole('button', { name: '生成視頻（申請 GPU lease）' }).click();

    await expect(page.getByText(/已提交 ComfyUI 視頻任務：cvid_e2e_1/)).toBeVisible();
    await expect(page.getByText(/視頻生成完成：cvid_e2e_1/)).toBeVisible({ timeout: 15_000 });

    const resultPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '生成結果與進度' }),
    });
    await expect(resultPanel).toContainText('cvid_e2e_1');
    await expect(resultPanel).toContainText('seed 424242');
    await expect(resultPanel).toContainText('1920×1088');
    await expect(resultPanel).toContainText('2 段');
    await expect(resultPanel).toContainText('SelfLift 2 步');
    await expect(resultPanel).toContainText('[0–192] / [187–396]');
    await expect(resultPanel).toContainText('100%');

    const output = page.locator('[data-testid="comfy-video-output"]');
    await expect(output).toBeVisible();
    await expect(output).toContainText('SingularityV3_cvid_e2e_1_00001_.mp4');
    await expect(output).toContainText('1920×1088');
    await expect(output).toContainText('396 幀');
    await expect(output).toContainText('library/videos/comfyui_video/vid_e2e_cvid_e2e_1.mp4');
    await expect(output).toContainText('library/images/comfyui_video/vthumb_e2e_cvid_e2e_1.png');
    await expect(page.locator('[data-testid="comfy-video-download"]')).toHaveAttribute(
      'download',
      'SingularityV3_cvid_e2e_1_00001_.mp4',
    );
    await expect(page.locator('[data-testid="comfy-video-thumb"]')).toBeVisible();

    const post = api.requests.find((r) => r.method === 'POST' && r.path === '/comfyui-video/jobs');
    expect(post).toBeTruthy();
    expect(post!.headers['idempotency-key']).toBeTruthy();
    expect(post!.body).toMatchObject({
      prompt: 'A cinematic lakeside transformation, no text.',
      seed: 424242,
      input_image: 'asset_e2e_ref',
      resolution: 'landscape_16_9',
      segment_count: 2,
      steps: 8,
      second_pass: true,
      second_pass_high_steps: 2,
      filename_prefix: 'video/SingularityV3',
    });
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/comfyui-video/jobs/cvid_e2e_1')).toBe(true);

    const historyPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'ComfyUI 視頻歷史' }),
    });
    const row = historyPanel.locator('tr', { hasText: 'cvid_e2e_1' });
    await expect(row).toContainText('seed 424242');
    await expect(row).toContainText('2 段');
    await expect(row).toContainText('library/videos/comfyui_video/vid_e2e_cvi');
    await expect(row).toContainText('縮圖：有');
    await row.getByRole('button', { name: '載入' }).click();
    await expect(page.locator('[data-testid="comfy-video-output"]')).toContainText(
      'SingularityV3_cvid_e2e_1_00001_.mp4',
    );
  });

  test('supports per-segment prompts, shows running progress and cancels via /interrupt', async ({
    page,
    api,
  }) => {
    api.holdComfyVideoJobs = true;
    await gotoRoute(page, 'comfyui-video');
    await expect(page.locator('#comfy-video-image-asset')).toHaveValue('asset_e2e_ref');

    await page.locator('#comfy-video-prompt-mode').selectOption('segments');
    await page.locator('#comfy-video-segment-prompt-0').fill('Segment one prompt');
    await page.locator('#comfy-video-segment-prompt-1').fill('Segment two prompt');
    await page.locator('#comfy-video-resolution').selectOption('portrait_9_16');
    await expect(page.getByText('1088 × 1920')).toBeVisible();
    await page.getByRole('button', { name: '生成視頻（申請 GPU lease）' }).click();

    await expect(page.getByText(/已提交 ComfyUI 視頻任務：cvid_e2e_1/)).toBeVisible();
    const resultPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '生成結果與進度' }),
    });
    await expect(resultPanel).toContainText('running · 25%', { timeout: 15_000 });
    await expect(resultPanel).toContainText('ComfyUI 运行中');
    await expect(resultPanel).toContainText('node 30');
    const cancelButton = resultPanel.getByRole('button', { name: '取消生成（/interrupt）' });
    await expect(cancelButton).toBeVisible();
    await cancelButton.click();

    await expect(page.getByText(/已取消視頻任務：cvid_e2e_1/)).toBeVisible();
    await expect(resultPanel).toContainText('已取消');
    await expect(resultPanel.getByRole('button', { name: '取消生成（/interrupt）' })).toHaveCount(0);

    const post = api.requests.find((r) => r.method === 'POST' && r.path === '/comfyui-video/jobs');
    expect(post!.body).toMatchObject({
      prompt: null,
      segment_prompts: ['Segment one prompt', 'Segment two prompt'],
      input_image: 'asset_e2e_ref',
      resolution: 'portrait_9_16',
      segment_count: 2,
    });
    expect(
      api.requests.some(
        (r) => r.method === 'POST' && r.path === '/comfyui-video/jobs/cvid_e2e_1/cancel',
      ),
    ).toBe(true);
    const historyPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'ComfyUI 視頻歷史' }),
    });
    await expect(historyPanel.locator('tr', { hasText: 'cvid_e2e_1' })).toContainText('已取消');
  });
});
