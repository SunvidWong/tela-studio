import { expect, gotoRoute, statTile, test } from './test';

const VIDEO_FILE = { name: 'twoshot.mp4', mimeType: 'video/mp4', buffer: Buffer.from('fake-video-bytes') };
const IMAGE_FILE = { name: 'ref.png', mimeType: 'image/png', buffer: Buffer.from('fake-image-bytes') };

async function uploadSource(page: import('@playwright/test').Page) {
  await page.locator('#face-swap-video-upload').setInputFiles(VIDEO_FILE);
  await expect(page.locator('#face-swap-source')).toHaveValue('asset_upload_1');
}

async function uploadReference(page: import('@playwright/test').Page) {
  await page.locator('#face-swap-ref-upload').setInputFiles(IMAGE_FILE);
  await expect(page.locator('#face-swap-reference')).toHaveValue('asset_upload_2');
}

test.describe('影片換臉 / 換人（Live；本地 ComfyUI H3 FaceRefine）', () => {
  test('loads ComfyUI/node status, form defaults, cuts toggle and empty states', async ({ page, api }) => {
    await gotoRoute(page, 'face-swap');

    await expect(page.locator('h1.page-title')).toContainText('影片換臉 / 換人（Live）');
    await expect(statTile(page, 'ComfyUI').locator('.stat-value')).toHaveText('可用');
    await expect(statTile(page, 'H3 FaceRefine 節點').locator('.stat-value')).toHaveText('19/19');
    await expect(statTile(page, '預設模型').locator('.stat-value')).toHaveText('6/6');
    await expect(statTile(page, '本地工具').locator('.stat-value')).toHaveText('ffmpeg / Python');
    await expect(page.getByText('修臉 可用')).toBeVisible();
    await expect(page.getByText('換臉 可用')).toBeVisible();
    await expect(page.getByText('角色替換 可用')).toBeVisible();
    await expect(page.getByText('換人 即將上線（501）')).toBeVisible();

    await expect(page.getByLabel('模式')).toHaveValue('refine');
    await expect(page.getByLabel(/Denoise/)).toHaveValue('0.18');
    await expect(page.locator('#face-swap-steps')).toHaveValue('8');
    await expect(page.locator('#face-swap-seed')).toHaveValue('42');
    await expect(page.locator('#face-swap-canvas')).toHaveValue('512');
    await expect(page.locator('#face-swap-crop-factor')).toHaveValue('2.5');
    await expect(page.locator('#face-swap-auto-split')).toBeChecked();
    await expect(page.locator('#face-swap-cuts')).toBeDisabled();
    await expect(page.locator('[data-testid="face-swap-cuts-list"]')).toContainText('自動分鏡');
    await expect(page.locator('#face-swap-reference')).toHaveValue('');
    await expect(page.locator('#face-swap-consent')).not.toBeChecked();
    await expect(page.getByRole('button', { name: '提交換臉任務' })).toBeDisabled();
    await expect(page.getByText('目前沒有換臉紀錄')).toBeVisible();
    await expect(page.locator('#face-swap-mode option[value="replace"]')).toHaveAttribute('disabled', '');

    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/face-swap/status')).toBe(true);
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/face-swap/history')).toBe(true);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/library/assets' && r.query.kind === 'video'),
    ).toBe(true);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/library/assets' && r.query.kind === 'image'),
    ).toBe(true);
  });

  test('uploads source + reference, submits swap with manual cuts, shows progress, completes with compare/QA/history', async ({
    page,
    api,
  }) => {
    api.holdFaceSwapJobs = true;
    await gotoRoute(page, 'face-swap');
    await uploadSource(page);
    await expect(page.getByText(/已上傳源視頻：twoshot\.mp4/)).toBeVisible();

    await page.getByLabel('模式').selectOption('swap');
    await expect(page.getByLabel(/Denoise/)).toHaveValue('0.32');
    await uploadReference(page);
    await expect(page.getByText(/已上傳參考臉圖：ref\.png/)).toBeVisible();

    await page.locator('#face-swap-auto-split').uncheck();
    await expect(page.locator('#face-swap-cuts')).toBeEnabled();
    await page.locator('#face-swap-cuts').fill('64, 96');
    await expect(page.locator('[data-testid="face-swap-cuts-list"]')).toContainText('切點 幀 64');
    await expect(page.locator('[data-testid="face-swap-cuts-list"]')).toContainText('切點 幀 96');

    await page.getByLabel(/Denoise/).fill('0.35');
    await page.locator('#face-swap-crop-factor').fill('2.8');
    await page.locator('#face-swap-feather').fill('20');
    await page.locator('#face-swap-face-select').selectOption('centre_most');
    await page.locator('#face-swap-face-index').fill('1');
    await page.locator('#face-swap-consent').check();
    await expect(page.getByRole('button', { name: '提交換臉任務' })).toBeEnabled();

    await page.getByRole('button', { name: '提交換臉任務' }).click();
    await expect(page.getByText(/已提交換臉任務：fswap_e2e_1/)).toBeVisible();

    const resultPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '任務進度與結果' }),
    });
    const progressPanel = page.locator('[data-testid="face-swap-progress"]');
    await expect(progressPanel).toContainText('第 1/3 鏡', { timeout: 15_000 });
    await expect(progressPanel).toContainText('shot_01');
    await expect(progressPanel).toContainText('rendering');
    await expect(resultPanel.getByRole('button', { name: '取消任務' })).toBeVisible();
    await expect(progressPanel.locator('[data-testid="face-swap-shots"]')).toContainText('shot_01');
    await expect(progressPanel.locator('[data-testid="face-swap-shots"]')).toContainText('shot_03');

    api.holdFaceSwapJobs = false;
    await expect(page.getByText(/換臉完成：fswap_e2e_1/)).toBeVisible({ timeout: 15_000 });
    const output = page.locator('[data-testid="face-swap-output"]');
    await expect(output).toContainText('face_swap_fswap_e2e_1_swap.mp4');
    await expect(output).toContainText('1376×768');
    await expect(output).toContainText('保留原聲');
    await expect(page.locator('[data-testid="face-swap-download"]')).toBeVisible();
    await expect(page.locator('[data-testid="face-swap-download"]')).toHaveAttribute(
      'download',
      'face_swap_fswap_e2e_1_swap.mp4',
    );

    // compare slider
    const compare = page.locator('[data-testid="face-compare-panel"]');
    await expect(compare).toContainText('幀 0');
    await expect(compare).toContainText('幀 52');
    await expect(compare).toContainText('幀 104');
    await expect(compare.locator('img').first()).toBeVisible();
    await compare.locator('[data-testid="face-compare-output"]').waitFor({ state: 'visible' });
    const slider = page.locator('[data-testid="face-compare-slider"]');
    await expect(slider).toHaveValue('50');
    await slider.evaluate((element) => {
      const input = element as HTMLInputElement;
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
      setter?.call(input, '80');
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.dispatchEvent(new Event('change', { bubbles: true }));
    });
    await expect(compare).toContainText('對比滑桿：成片 80%');

    // shots table
    const shots = page.locator('[data-testid="face-swap-shots"]');
    await expect(shots).toContainText('共 3 鏡');
    await expect(shots).toContainText('臉 1 張');
    await expect(shots).toContainText('已重繪');
    await expect(shots).toContainText('denoise 0.35');
    await expect(shots).toContainText('centre_most#1');
    await expect(shots).toContainText('上傳參考圖');

    // QA panel
    const qa = page.locator('[data-testid="face-swap-qa"]');
    await expect(qa).toContainText('QA 通過（pass）');
    await expect(qa).toContainText('分辨率一致');
    await expect(qa).toContainText('框外保持');
    await expect(qa).toContainText('臉框外差異');
    await expect(qa).toContainText('1.2');

    // request body
    const post = api.requests.find((r) => r.method === 'POST' && r.path === '/face-swap/jobs');
    expect(post).toBeTruthy();
    expect(post!.headers['idempotency-key']).toBeTruthy();
    expect(post!.body).toMatchObject({
      source_video: 'asset_upload_1',
      mode: 'swap',
      reference_image: 'asset_upload_2',
      auto_shot_split: false,
      cuts: [64, 96],
      denoise: 0.35,
      steps: 8,
      seed: 42,
      canvas: 512,
      crop_factor: 2.8,
      feather: 20,
      face_select: 'centre_most',
      face_select_index: 1,
      consent_confirmed: true,
    });
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/face-swap/jobs/fswap_e2e_1')).toBe(true);

    // history lists job and loads result
    const historyPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '換臉歷史（最近結果）' }),
    });
    const row = historyPanel.locator('tr', { hasText: 'fswap_e2e_1' });
    await expect(row).toContainText('換臉（swap）');
    await expect(row).toContainText('3 鏡');
    await expect(row).toContainText('face_swap_fswap_e2e_1_swap.mp4');
    await expect(row).toContainText('pass（ok）');
    await row.getByRole('button', { name: '載入結果' }).click();
    await expect(page.locator('[data-testid="face-swap-output"]')).toContainText('face_swap_fswap_e2e_1_swap.mp4');
  });

  test('refine without reference image and with single-shot (auto split off) sends self reference', async ({
    page,
    api,
  }) => {
    await gotoRoute(page, 'face-swap');
    await uploadSource(page);
    await page.locator('#face-swap-auto-split').uncheck();
    await expect(page.locator('[data-testid="face-swap-cuts-list"]')).toContainText('整段視為 1 鏡');
    await page.locator('#face-swap-consent').check();
    await page.getByRole('button', { name: '提交換臉任務' }).click();
    await expect(page.getByText(/已提交換臉任務：fswap_e2e_1/)).toBeVisible();
    await expect(page.getByText(/換臉完成：fswap_e2e_1/)).toBeVisible({ timeout: 15_000 });

    const post = api.requests.find((r) => r.method === 'POST' && r.path === '/face-swap/jobs');
    expect(post!.body).toMatchObject({
      source_video: 'asset_upload_1',
      mode: 'refine',
      reference_image: null,
      auto_shot_split: false,
      cuts: null,
      denoise: 0.18,
      consent_confirmed: true,
    });
    const shots = page.locator('[data-testid="face-swap-shots"]');
    await expect(shots).toContainText('共 1 鏡');
    await expect(shots).toContainText('本人臉 crop');
    await expect(page.locator('[data-testid="face-swap-output"]')).toContainText('face_swap_fswap_e2e_1_refine.mp4');
  });

  test('cancels a running job via POST /face-swap/jobs/{id}/cancel', async ({ page, api }) => {
    api.holdFaceSwapJobs = true;
    await gotoRoute(page, 'face-swap');
    await uploadSource(page);
    await page.locator('#face-swap-consent').check();
    await page.getByRole('button', { name: '提交換臉任務' }).click();

    const resultPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '任務進度與結果' }),
    });
    const progressPanel = page.locator('[data-testid="face-swap-progress"]');
    await expect(resultPanel.getByRole('button', { name: '取消任務' })).toBeVisible({ timeout: 15_000 });
    await resultPanel.getByRole('button', { name: '取消任務' }).click();
    await expect(page.getByText(/已取消換臉任務：fswap_e2e_1/)).toBeVisible();
    await expect(progressPanel).toContainText('已取消');
    await expect(resultPanel.getByRole('button', { name: '取消任務' })).toHaveCount(0);
    expect(
      api.requests.some((r) => r.method === 'POST' && r.path === '/face-swap/jobs/fswap_e2e_1/cancel'),
    ).toBe(true);
    const historyPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '換臉歷史（最近結果）' }),
    });
    await expect(historyPanel.locator('tr', { hasText: 'fswap_e2e_1' })).toContainText('已取消');
  });

  test('validates cuts, swap reference requirement and shows 501/503 submit errors clearly', async ({ page, api }) => {
    await gotoRoute(page, 'face-swap');
    await uploadSource(page);

    // swap without reference disables submit and shows the hint
    await page.getByLabel('模式').selectOption('swap');
    await expect(page.getByText(/換臉模式需要參考臉圖/)).toBeVisible();
    await page.locator('#face-swap-consent').check();
    await expect(page.getByRole('button', { name: '提交換臉任務' })).toBeDisabled();

    // invalid manual cuts block submit
    await page.getByLabel('模式').selectOption('refine');
    await page.locator('#face-swap-auto-split').uncheck();
    await page.locator('#face-swap-cuts').fill('64, abc');
    await expect(page.getByText(/無法解析的切點：abc/)).toBeVisible();
    await expect(page.getByRole('button', { name: '提交換臉任務' })).toBeDisabled();
    await page.locator('#face-swap-cuts').fill('64');
    await expect(page.getByRole('button', { name: '提交換臉任務' })).toBeEnabled();

    // 501 mode_not_implemented from backend is displayed in the error block
    api.failNext('POST', '/face-swap/jobs', 501, {
      code: 'mode_not_implemented',
      message: '換人（person_replace）為預留接口，本版請用修臉或換臉',
      details: { available_modes: ['refine', 'swap'] },
    });
    await page.getByRole('button', { name: '提交換臉任務' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '提交換臉任務失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('mode_not_implemented');
    await expect(errorBlock).toContainText('預留接口');

    // 503 ComfyUI unavailable is displayed clearly too
    api.failNext('POST', '/face-swap/jobs', 503, {
      code: 'comfyui_unavailable',
      message: 'ComfyUI unreachable at http://127.0.0.1:8188',
      details: { base_url: 'http://127.0.0.1:8188' },
    });
    await page.getByRole('button', { name: '提交換臉任務' }).click();
    await expect(errorBlock).toContainText('comfyui_unavailable');
    await expect(errorBlock).toContainText('ComfyUI unreachable');
  });

  test('character_swap mode submits details and omits FaceRefine-only fields', async ({ page, api }) => {
    api.holdFaceSwapJobs = true;
    await gotoRoute(page, 'face-swap');
    await uploadSource(page);
    await page.getByLabel('模式').selectOption('character_swap');
    await expect(page.locator('#face-swap-steps')).toHaveValue('6');
    await expect(page.getByText(/角色替換模式需要參考臉圖/)).toBeVisible();
    await uploadReference(page);
    await page.locator('#face-swap-details').fill('young east asian man, short black hair');
    await page.locator('#face-swap-action').fill('two static shots; looks down then smiles');
    await page.locator('#face-swap-consent').check();
    await expect(page.getByRole('button', { name: '提交換臉任務' })).toBeEnabled();
    await page.getByRole('button', { name: '提交換臉任務' }).click();
    await expect(page.getByText(/已提交換臉任務：fswap_e2e_1/)).toBeVisible();

    const post = api.requests.find((r) => r.method === 'POST' && r.path === '/face-swap/jobs');
    expect(post).toBeTruthy();
    const body = post!.body as Record<string, unknown>;
    expect(body.mode).toBe('character_swap');
    expect(body.source_video).toBe('asset_upload_1');
    expect(body.reference_image).toBe('asset_upload_2');
    expect(body.details).toBe('young east asian man, short black hair');
    expect(body.action).toBe('two static shots; looks down then smiles');
    expect(body.auto_details).toBe(false);
    expect(body.steps).toBe(6);
    for (const key of [
      'denoise',
      'canvas',
      'crop_factor',
      'feather',
      'mask_dilation',
      'face_select',
      'face_select_index',
    ]) {
      expect(key in body).toBe(false);
    }
  });
});
