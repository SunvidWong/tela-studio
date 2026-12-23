import { expect, gotoRoute, statTile, test } from './test';

test.describe('生圖（Live；本地 ComfyUI）', () => {
  test('loads ComfyUI status, preset defaults and workflow tunables', async ({ page, api }) => {
    await gotoRoute(page, 'image');

    await expect(page.locator('h1.page-title')).toContainText('生圖（Live）');
    await expect(statTile(page, 'Checkpoint').locator('.stat-value')).toHaveText('3');
    await expect(statTile(page, 'LoRA').locator('.stat-value')).toHaveText('4');
    await expect(statTile(page, 'Sampler / Scheduler').locator('.stat-value')).toHaveText('3 / 3');
    await expect(statTile(page, 'SeedVR2 / 後期節點').locator('.stat-value')).toHaveText('有 / 有');

    await expect(page.getByLabel('工作流預設')).toHaveValue('krea2-white-marble-t2i');
    await expect(page.getByLabel('模型 Checkpoint')).toHaveValue(
      'Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors',
    );
    await expect(page.getByLabel('LoRA（LoraLoaderModelOnly）')).toHaveValue(
      'krea2\\breast_size_v2_krea2_loraholic.safetensors',
    );
    await expect(page.locator('#image-positive-prompt')).toHaveValue(/雨夜修表铺门口/);
    await expect(page.locator('#image-negative-prompt')).toHaveValue('');
    await expect(page.getByLabel('尺寸／解析度檔')).toHaveValue('portrait_9_16');
    await expect(page.locator('#image-width')).toBeDisabled();
    await expect(page.locator('#image-steps')).toHaveValue('8');
    await expect(page.locator('#image-cfg')).toHaveValue('1');
    await expect(page.getByLabel('Sampler')).toHaveValue('euler');
    await expect(page.getByLabel('Scheduler')).toHaveValue('simple');
    await expect(page.locator('#image-batch')).toHaveValue('1');
    await expect(page.locator('#image-random-seed')).toBeChecked();
    await expect(page.locator('#image-seed')).toBeDisabled();
    await expect(page.locator('#image-upscale-enabled')).not.toBeChecked();
    await expect(page.locator('#image-post-enabled')).not.toBeChecked();
    await expect(page.getByText('1088 × 1920')).toBeVisible();
    await expect(page.getByText('目前沒有生圖紀錄')).toBeVisible();

    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/images/comfyui/status'),
    ).toBe(true);
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/images/presets')).toBe(true);
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/images/history' && r.query.limit === '20',
      ),
    ).toBe(true);
  });

  test('generates an image with LoRA/seed/upscale/postprocess, polls job, opens lightbox and history', async ({
    page,
    api,
  }) => {
    await gotoRoute(page, 'image');
    await expect(page.locator('#image-checkpoint')).toBeVisible();

    await page.locator('#image-checkpoint').selectOption('Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors');
    await page
      .getByLabel('LoRA（LoraLoaderModelOnly）')
      .selectOption('krea2/breast_size_v2_krea2_loraholic.safetensors');
    await page.locator('#image-lora-weight').fill('0.65');
    await expect(page.getByText('LoRA 權重：0.65')).toBeVisible();
    await page.locator('#image-negative-prompt').fill('blurry, lowres');
    await page.getByLabel('尺寸／解析度檔').selectOption('landscape_16_9');
    await expect(page.getByText('1376 × 768')).toBeVisible();

    await page.locator('#image-random-seed').uncheck();
    await page.locator('#image-seed').fill('424242');
    await page.locator('#image-steps').fill('8');
    await page.locator('#image-cfg').fill('1');
    await page.getByLabel('Sampler').selectOption('euler');
    await page.getByLabel('Scheduler').selectOption('simple');
    await page.locator('#image-batch').fill('1');

    await page.locator('#image-upscale-enabled').check();
    await page.locator('#image-upscale-resolution').selectOption('2160');
    await page.getByRole('checkbox', { name: /後期處理/ }).check();
    await page.locator('#image-brightness').fill('1.05');
    await page.locator('#image-grain-power').fill('0.15');

    await page.getByRole('button', { name: '生成圖片' }).click();

    await expect(page.getByText(/已送出 ComfyUI 工作流：imggen_e2e_1/)).toBeVisible();
    await expect(page.locator('[data-testid="image-result-grid"] img').first()).toBeVisible({
      timeout: 15_000,
    });
    const resultPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '生成結果與狀態' }),
    });
    await expect(resultPanel).toContainText('imggen_e2e_1');
    await expect(resultPanel).toContainText('seed 424242');
    await expect(resultPanel).toContainText('1376×768');
    await expect(resultPanel).toContainText('1 張');

    const post = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/images/generate',
    );
    expect(post).toBeTruthy();
    expect(post!.headers['idempotency-key']).toBeTruthy();
    expect(post!.body).toMatchObject({
      preset: 'krea2-white-marble-t2i',
      checkpoint: 'Krea2-turbo-White_Marble-AIO_V1_FP8.safetensors',
      lora_name: 'krea2/breast_size_v2_krea2_loraholic.safetensors',
      lora_weight: 0.65,
      prompt: expect.stringContaining('雨夜修表铺门口'),
      negative_prompt: 'blurry, lowres',
      resolution: 'landscape_16_9',
      steps: 8,
      cfg: 1,
      sampler: 'euler',
      scheduler: 'simple',
      seed: 424242,
      batch_size: 1,
      sage_attention: 'auto',
    });
    expect(post!.body.upscale).toMatchObject({ enabled: true, resolution: 2160 });
    expect(post!.body.postprocess).toMatchObject({
      enabled: true,
      brightness: 1.05,
      grain_power: 0.15,
    });
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/images/jobs/imggen_e2e_1'),
    ).toBe(true);

    // click image -> lightbox with seed/params/download
    await page.locator('[data-testid="image-result-grid"] img').first().click();
    const dialog = page.getByRole('dialog', { name: '圖片放大預覽' });
    await expect(dialog).toBeVisible();
    await expect(dialog).toContainText('seed 424242');
    await expect(dialog).toContainText('krea2/breast_size_v2_krea2_loraholic.safetensors');
    await expect(dialog).toContainText('1376×768');
    await expect(dialog.getByRole('link', { name: '下載 PNG' })).toBeVisible();
    await expect(dialog).toContainText('SeedVR2');
    await expect(dialog).toContainText('目標 2160');
    await dialog.getByRole('button', { name: '關閉圖片預覽' }).click();
    await expect(dialog).toBeHidden();

    // history table lists the completed job and can load it back
    const historyPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '生圖歷史（最近結果）' }),
    });
    await expect(historyPanel.locator('tr', { hasText: 'imggen_e2e_1' })).toContainText('seed 424242');
    await expect(historyPanel.locator('tr', { hasText: 'imggen_e2e_1' })).toContainText('1 張');
    await historyPanel.locator('tr', { hasText: 'imggen_e2e_1' }).getByRole('button', { name: '載入結果' }).click();
    await expect(resultPanel).toContainText('imggen_e2e_1');
    await expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/library/assets/img_e2e_imggen_e2e_1/content'),
    ).toBe(true);
  });

  test('auto-disables the preset LoRA when /object_info does not list it', async ({ page, api }) => {
    api.comfyLorasOverride = ['some/other_lora.safetensors'];
    await gotoRoute(page, 'image');
    await expect(page.getByLabel('LoRA（LoraLoaderModelOnly）')).toHaveValue('');
    await expect(
      page.getByText(/不在 ComfyUI 資源清單中，已自動改為不使用 LoRA/),
    ).toBeVisible();
  });

  test('cancels a running job via POST /images/jobs/{id}/cancel', async ({ page, api }) => {
    api.holdImageJobs = true;
    await gotoRoute(page, 'image');
    await expect(page.locator('#image-checkpoint')).toBeVisible();

    await page.getByRole('button', { name: '生成圖片' }).click();
    const resultPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '生成結果與狀態' }),
    });
    await expect(resultPanel.getByRole('button', { name: '取消生成' })).toBeVisible({
      timeout: 15_000,
    });
    await resultPanel.getByRole('button', { name: '取消生成' }).click();

    await expect(page.getByText(/已取消生圖任務：imggen_e2e_1/)).toBeVisible();
    await expect(resultPanel).toContainText('已取消');
    await expect(resultPanel).toContainText('seed');
    expect(
      api.requests.some(
        (r) => r.method === 'POST' && r.path === '/images/jobs/imggen_e2e_1/cancel',
      ),
    ).toBe(true);
    await expect(resultPanel.getByRole('button', { name: '取消生成' })).toHaveCount(0);
    const historyPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '生圖歷史（最近結果）' }),
    });
    await expect(historyPanel.locator('tr', { hasText: 'imggen_e2e_1' })).toContainText('已取消');
  });

  test('supports custom width/height + upscale scale and shows 503 generate errors clearly', async ({
    page,
    api,
  }) => {
    await gotoRoute(page, 'image');
    await expect(page.locator('#image-resolution')).toBeVisible();

    await page.getByLabel('尺寸／解析度檔').selectOption('custom');
    await page.locator('#image-width').fill('768');
    await page.locator('#image-height').fill('1280');
    await expect(page.getByText('768 × 1280')).toBeVisible();
    await page.locator('#image-upscale-enabled').check();
    await page.locator('#image-upscale-scale').fill('2');
    await page.getByRole('button', { name: '生成圖片' }).click();
    await expect(page.locator('[data-testid="image-result-grid"] img').first()).toBeVisible({
      timeout: 15_000,
    });
    const post = api.requests.find((r) => r.method === 'POST' && r.path === '/images/generate');
    expect(post).toBeTruthy();
    expect(post!.body).toMatchObject({
      resolution: null,
      width: 768,
      height: 1280,
    });
    expect(post!.body.upscale).toMatchObject({ enabled: true, scale: 2, resolution: null });
    const resultPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '生成結果與狀態' }),
    });
    await expect(resultPanel).toContainText('768×1280');
    await expect(resultPanel).toContainText('SeedVR2 2560');

    // 503 from backend -> clear error block; no hang
    api.failNext('POST', '/images/generate', 503, {
      code: 'comfyui_unavailable',
      message: 'ComfyUI unreachable at http://127.0.0.1:8188',
      details: { base_url: 'http://127.0.0.1:8188' },
    });
    await page.getByRole('button', { name: '生成圖片' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '送出生成失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('comfyui_unavailable');
    await expect(errorBlock).toContainText('ComfyUI unreachable');
  });
});
