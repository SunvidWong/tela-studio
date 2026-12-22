import { expect, gotoRoute, statTile, test } from './test';

test.describe('資產庫（Live）', () => {
  test('loads all assets, opens preview, filters by kind and previews content', async ({ page, api }) => {
    await gotoRoute(page, 'assets');

    await expect(page.locator('h1.page-title')).toContainText('資產庫（Live）');
    await expect(page.getByLabel('集數')).toHaveValue('EP07');
    await expect(statTile(page, '全部資產（/assets）').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '全部資產（/assets）')).toContainText('limit 24 · offset 0');
    await expect(statTile(page, '剪輯產物 artifacts').locator('.stat-value')).toHaveText('1');
    await expect(statTile(page, '音樂庫').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '訓練 Skill').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '聲音卡').locator('.stat-value')).toHaveText('3');

    const assetsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '全部資產（GET /assets，read／admin）' }),
    });
    await expect(assetsPanel).toContainText('audio_m1');
    await expect(assetsPanel).toContainText('r_ep07_frame');
    await expect(assetsPanel).toContainText('fake-ace-step · ace-step-1.5-fake');
    await expect(assetsPanel).toContainText('license: unverified');

    await assetsPanel
      .locator('tr', { hasText: 'audio_m1' })
      .getByRole('button', { name: '詳情／預覽' })
      .click();
    await expect(page.locator('.result-box', { hasText: 'Asset 詳情與預覽' })).toContainText('audio_m1');
    await expect(page.locator('.result-box', { hasText: 'Asset 詳情與預覽' })).toContainText(
      'blob: URL 已建立',
    );
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/assets/audio_m1'),
    ).toBe(true);
    await expect.poll(() =>
      api.requests.some((r) => r.method === 'GET' && r.path === '/assets/audio_m1/thumb'),
    ).toBe(true);

    await assetsPanel.getByRole('button', { name: '載入內容預覽' }).click();
    await expect(assetsPanel.locator('pre.code-block', { hasText: 'fixture content audio_m1' })).toBeVisible();
    const contentReq = api.requests.find(
      (r) => r.method === 'GET' && r.path === '/assets/audio_m1/content',
    );
    expect(contentReq).toBeTruthy();
    expect(contentReq!.headers.authorization).toBe('Bearer tela_e2e_admin_token');

    await assetsPanel.getByRole('button', { name: '關閉詳情（釋放 blob URL）' }).click();
    await expect(page.locator('.result-box', { hasText: 'Asset 詳情與預覽' })).toHaveCount(0);

    await assetsPanel.getByLabel('kind／type 篩選').fill('render');
    await assetsPanel.getByRole('button', { name: '套用篩選' }).click();
    await expect(assetsPanel.locator('tr', { hasText: 'r_ep07_frame' })).toBeVisible();
    await expect(assetsPanel.locator('tr', { hasText: 'audio_m1' })).toHaveCount(0);
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/assets' &&
          r.query.kind === 'render' &&
          r.query.limit === '24' &&
          r.query.offset === '0',
      ),
    ).toBe(true);

    await assetsPanel.getByRole('button', { name: '清除篩選' }).click();
    await expect(assetsPanel.locator('tr', { hasText: 'audio_m1' })).toBeVisible();
  });

  test('loads artifacts, music, skills and voices tabs with content previews and navigation', async ({ page, api }) => {
    await gotoRoute(page, 'assets');

    await page.getByRole('tab', { name: /剪輯產物 artifacts/ }).click();
    const artifactsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '剪輯產物（GET /episodes/EP07/artifacts）' }),
    });
    await expect(artifactsPanel).toContainText('art_ep07_srt');
    await expect(artifactsPanel).toContainText('srt');
    await expect(artifactsPanel).toContainText('v1 · cut cut_ep07_v1 @ v1');

    await artifactsPanel.getByRole('button', { name: '看內容' }).click();
    await expect(artifactsPanel.locator('pre.code-block', { hasText: 'What color is it?' })).toBeVisible();
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' && r.path === '/episodes/EP07/artifacts/art_ep07_srt/content',
      ),
    ).toBe(true);

    await artifactsPanel.getByRole('button', { name: 'metadata' }).click();
    await expect(artifactsPanel.locator('.result-box', { hasText: 'artifact metadata' })).toContainText(
      'art_ep07_srt',
    );
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/episodes/EP07/artifacts/art_ep07_srt',
      ),
    ).toBe(true);

    await artifactsPanel.getByRole('button', { name: 'URL' }).click();
    await expect(page.getByText(/內容 URL：\/api\/v1\/episodes\/EP07\/artifacts\/art_ep07_srt\/content/)).toBeVisible();

    await artifactsPanel.getByLabel('kind 篩選').fill('fcpxml');
    await expect(artifactsPanel).toContainText('此集數尚無 artifacts');
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/episodes/EP07/artifacts' &&
          r.query.kind === 'fcpxml',
      ),
    ).toBe(true);

    await page.getByRole('tab', { name: /^音樂庫/ }).click();
    const musicPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '音樂庫（GET /library/music）' }),
    });
    await expect(musicPanel).toContainText('music_colors_v2');
    await expect(musicPanel).toContainText('music_jingle_v1');
    await expect(musicPanel).toContainText('fake-ace-step · ace-step-1.5-fake');

    await page.getByRole('tab', { name: /^訓練 Skill/ }).click();
    const skillsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '訓練 Skill／LoRA（GET /training/skills）' }),
    });
    await expect(skillsPanel).toContainText('skill_e2e_evaluated');
    await expect(skillsPanel).toContainText('skill_e2e_promoted');
    await expect(skillsPanel).toContainText('3dsrx_ollie');
    await expect(skillsPanel.locator('tr', { hasText: 'skill_e2e_promoted' })).toContainText('promoted');

    await page.getByRole('tab', { name: /^角色聲音卡/ }).click();
    const voicesPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '角色聲音卡（GET /voices）' }),
    });
    await expect(voicesPanel).toContainText('Ollie 聲音卡');
    await expect(voicesPanel).toContainText('Pinch 聲音卡（缺同意）');
    await expect(voicesPanel).toContainText('Stella 聲音卡（已撤銷）');
    await expect(voicesPanel.locator('tr', { hasText: 'Ollie 聲音卡' })).toContainText('dubbing valid');
    await expect(voicesPanel.locator('tr', { hasText: 'Ollie 聲音卡' })).toContainText('clone valid');
    await expect(voicesPanel.locator('tr', { hasText: 'Pinch 聲音卡' })).toContainText('dubbing invalid');

    await voicesPanel.getByRole('button', { name: '前往配音與聲音' }).click();
    await expect(page).toHaveURL(/#\/voice$/);
    await expect(page.locator('h1.page-title')).toContainText('配音與聲音（Live）');
  });

  test('creates, views, edits, archives and deletes character cards with 409 conflict', async ({ page, api }) => {
    await gotoRoute(page, 'assets');
    await page.getByRole('tab', { name: /角色卡（\/library\/characters）/ }).click();

    const panel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '角色卡（GET/POST/PATCH/DELETE /library/characters）' }),
    });
    await expect(panel).toContainText('Ollie');
    await expect(panel).toContainText('char_e2e_ollie');
    await expect(panel).toContainText('Pinch');
    await expect(panel).toContainText('#主角');
    await expect(panel).toContainText('library/characters/ollie/ref_01.png');

    await panel.locator('tr', { hasText: 'char_e2e_ollie' }).getByRole('button', { name: '詳情' }).click();
    const detailBox = panel.locator('.result-box', { hasText: '角色卡詳情（GET /library/characters/char_e2e_ollie）' });
    await expect(detailBox).toBeVisible();
    await expect(detailBox).toContainText('library/characters/ollie/ref_01.png');
    await expect(detailBox).toContainText('正面全身');
    await expect(detailBox).toContainText('v1 · updated_by fixture');

    await panel.getByRole('button', { name: '＋ 新增角色卡' }).click();
    await panel.getByLabel('name（必填）').fill('E2E 新角色');
    await panel.getByLabel('role').fill('e2e_role');
    await panel.getByLabel('description').fill('created by e2e');
    await panel.getByLabel('tags（逗號分隔）').fill('e2e, test');
    await panel
      .getByLabel('reference_images（每行 path | caption；data_root 相對路徑）')
      .fill('library/characters/e2e/ref_01.png | 正面');
    await panel.getByRole('button', { name: '建立角色卡（POST）' }).click();

    await expect(page.getByText('已建立角色卡 E2E 新角色（char_e2e_3）')).toBeVisible();
    const create = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/library/characters',
    );
    expect(create).toBeTruthy();
    expect(create!.headers['idempotency-key']).toBeTruthy();
    expect(create!.headers.authorization).toBe('Bearer tela_e2e_admin_token');
    expect(create!.body).toEqual({
      name: 'E2E 新角色',
      role: 'e2e_role',
      description: 'created by e2e',
      appearance: null,
      prompt_tokens: [],
      reference_images: [{ path: 'library/characters/e2e/ref_01.png', caption: '正面' }],
      voice_id: null,
      tags: ['e2e', 'test'],
      status: 'active',
      notes: null,
    });
    await expect(panel.locator('tr', { hasText: 'char_e2e_3' })).toBeVisible();

    await panel.locator('tr', { hasText: 'char_e2e_3' }).getByRole('button', { name: '編輯' }).click();
    await expect(panel).toContainText('編輯角色卡 char_e2e_3（PATCH；expected_version 1）');
    await panel.getByLabel('name（必填）').fill('E2E 新角色 v2');
    await panel.getByRole('button', { name: '儲存變更（PATCH）' }).click();
    await expect(page.getByText('已更新角色卡 E2E 新角色 v2（v2）')).toBeVisible();
    const patch = api.requests.find(
      (r) => r.method === 'PATCH' && r.path === '/library/characters/char_e2e_3',
    );
    expect(patch).toBeTruthy();
    expect(patch!.headers['idempotency-key']).toBeTruthy();
    expect(patch!.body).toMatchObject({
      name: 'E2E 新角色 v2',
      status: 'active',
      expected_version: 1,
    });

    await panel.locator('tr', { hasText: 'char_e2e_3' }).getByRole('button', { name: '封存' }).click();
    await expect(page.getByText('角色卡 E2E 新角色 v2 狀態 → archived（v3）')).toBeVisible();
    await expect(panel.locator('tr', { hasText: 'char_e2e_3' })).toContainText('archived');

    await panel.locator('tr', { hasText: 'char_e2e_3' }).getByRole('button', { name: '刪除' }).click();
    await panel.locator('tr', { hasText: 'char_e2e_3' }).getByRole('button', { name: '確認刪除' }).click();
    await expect(page.getByText(/已刪除角色卡 E2E 新角色 v2（軟刪除；/)).toBeVisible();
    expect(
      api.requests.some(
        (r) => r.method === 'DELETE' && r.path === '/library/characters/char_e2e_3',
      ),
    ).toBe(true);
    await expect(panel.locator('tr', { hasText: 'char_e2e_3' })).toHaveCount(0);

    await panel.getByRole('button', { name: '＋ 新增角色卡' }).click();
    await panel.getByLabel('name（必填）').fill('Ollie');
    await panel.getByRole('button', { name: '建立角色卡（POST）' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '角色卡操作失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('name_conflict');
  });

  test('creates and deletes scenes and filters by status', async ({ page, api }) => {
    await gotoRoute(page, 'assets');
    await page.getByRole('tab', { name: /場景卡（\/library\/scenes）/ }).click();

    const panel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '場景卡（GET/POST/PATCH/DELETE /library/scenes）' }),
    });
    await expect(panel).toContainText('海邊花園');
    await expect(panel).toContainText('動物園入口');
    await expect(panel).toContainText('seaside garden');

    await panel.locator('tr', { hasText: '海邊花園' }).getByRole('button', { name: '詳情' }).click();
    await expect(panel.locator('.result-box', { hasText: '場景卡詳情' })).toContainText('bright sunny');

    await panel.getByRole('button', { name: '＋ 新增場景卡' }).click();
    await panel.getByLabel('name（必填）').fill('E2E 場景');
    await panel.getByLabel('location').fill('studio');
    await panel.getByLabel('time_of_day').fill('night');
    await panel.getByLabel('lighting').fill('dim');
    await panel.getByLabel('description').fill('created by e2e');
    await panel.getByRole('button', { name: '建立場景卡（POST）' }).click();

    await expect(page.getByText('已建立場景卡 E2E 場景（scene_e2e_3）')).toBeVisible();
    const create = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/library/scenes',
    );
    expect(create).toBeTruthy();
    expect(create!.headers['idempotency-key']).toBeTruthy();
    expect(create!.body).toMatchObject({
      name: 'E2E 場景',
      location: 'studio',
      time_of_day: 'night',
      lighting: 'dim',
      description: 'created by e2e',
      status: 'active',
    });
    await expect(panel.locator('tr', { hasText: 'scene_e2e_3' })).toBeVisible();

    await panel.getByLabel('status').selectOption('archived');
    await expect(panel).toContainText('後端尚無場景卡');
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/library/scenes' && r.query.status === 'archived',
      ),
    ).toBe(true);

    await panel.getByLabel('status').selectOption('');
    await panel.locator('tr', { hasText: 'scene_e2e_3' }).getByRole('button', { name: '刪除' }).click();
    await panel.locator('tr', { hasText: 'scene_e2e_3' }).getByRole('button', { name: '確認刪除' }).click();
    await expect(page.getByText(/已刪除場景卡 E2E 場景（軟刪除）/)).toBeVisible();
    expect(
      api.requests.some(
        (r) => r.method === 'DELETE' && r.path === '/library/scenes/scene_e2e_3',
      ),
    ).toBe(true);
  });

  test('registers models, shows availability=false, filters by kind and handles invalid_path', async ({ page, api }) => {
    await gotoRoute(page, 'assets');
    await page.getByRole('tab', { name: /模型註冊（checkpoint／LoRA）/ }).click();

    const panel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '模型註冊：檢查點／LoRA' }),
    });
    await expect(panel).toContainText('h3-int4-fast8');
    await expect(panel).toContainText('3dsrx-v2');
    await expect(panel.locator('tr', { hasText: 'h3-int4-fast8' })).toContainText('availability=true');
    await expect(panel.locator('tr', { hasText: '3dsrx-v2' })).toContainText(
      'availability=false（檔案不存在／不可用）',
    );
    await expect(panel.locator('tr', { hasText: '3dsrx-v2' })).toContainText('license: verified');

    await panel.locator('tr', { hasText: '3dsrx-v2' }).getByRole('button', { name: '詳情' }).click();
    const detailBox = panel.locator('.result-box', { hasText: '模型詳情' });
    await expect(detailBox).toContainText('mdl_e2e_lora_3dsrx');
    await expect(detailBox).toContainText('availability=false：後端在 data_root 下找不到');
    await expect(detailBox).toContainText('models/loras/missing/3dsrx-v2.safetensors');

    await panel.getByLabel('kind').selectOption('lora');
    await expect(panel.locator('tr', { hasText: '3dsrx-v2' })).toBeVisible();
    await expect(panel.locator('tr', { hasText: 'h3-int4-fast8' })).toHaveCount(0);
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/library/models' && r.query.kind === 'lora',
      ),
    ).toBe(true);

    await panel.getByRole('button', { name: '＋ 註冊模型' }).click();
    await panel.getByLabel('kind（建立時選）').selectOption('lora');
    await panel.getByLabel('name（必填）').fill('e2e-lora');
    await panel.getByLabel(/path（必填；data_root 相對路徑/).fill('models/loras/e2e-lora.safetensors');
    await panel.getByLabel('base_model').fill('qwen-image-2.1');
    await panel.getByLabel(/trigger_word（如 3dsrx/).fill('3dsrx_e2e');
    await panel.getByLabel('recommended_strength（0..2）').fill('0.75');
    await panel.getByLabel('tags（逗號分隔）').fill('e2e');
    await panel.getByLabel('notes').fill('registered by e2e');
    await panel.getByRole('button', { name: '註冊模型（POST）' }).click();

    await expect(page.getByText('已註冊 lora e2e-lora（mdl_e2e_lora_3；availability=true）')).toBeVisible();
    const create = api.requests.find((r) => r.method === 'POST' && r.path === '/library/loras');
    expect(create).toBeTruthy();
    expect(create!.headers['idempotency-key']).toBeTruthy();
    expect(create!.body).toMatchObject({
      name: 'e2e-lora',
      kind: 'lora',
      path: 'models/loras/e2e-lora.safetensors',
      base_model: 'qwen-image-2.1',
      trigger_word: '3dsrx_e2e',
      recommended_strength: 0.75,
      license_status: 'unverified',
      tags: ['e2e'],
      notes: 'registered by e2e',
    });
    await expect(panel.locator('tr', { hasText: 'mdl_e2e_lora_3 ·' })).toBeVisible();

    await panel.getByRole('button', { name: '＋ 註冊模型' }).click();
    await panel.getByLabel('kind（建立時選）').selectOption('lora');
    await panel.getByLabel('name（必填）').fill('bad-path-lora');
    await panel.getByLabel(/path（必填；data_root 相對路徑/).fill('/absolute/path.safetensors');
    await panel.getByRole('button', { name: '註冊模型（POST）' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '模型註冊操作失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 422');
    await expect(errorBlock).toContainText('invalid_path');
    await expect(errorBlock).toContainText('must_be_relative_inside_data_root');
  });

  test('uploads library assets, previews blobs, updates license, soft-deletes and purges', async ({ page, api }) => {
    await gotoRoute(page, 'assets');
    await page.getByRole('tab', { name: 'Library 上傳與資產庫' }).click();

    const panel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '資源上傳與 Library 資產庫' }),
    });
    await expect(panel).toContainText('asset_e2e_notes');
    await expect(panel).toContainText('ollie_notes.txt');
    await expect(panel).toContainText('asset_e2e_ref');
    await expect(panel).toContainText('ollie_ref.png');

    await panel.locator('tr', { hasText: 'asset_e2e_notes' }).getByRole('button', { name: '詳情／預覽' }).click();
    const preview = panel.locator('.result-box', { hasText: 'Library asset 詳情與預覽' }).first();
    await expect(preview).toContainText('ollie_notes.txt');
    await expect(preview).toContainText('library/uploads/aa/');
    await expect.poll(() =>
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/library/assets/asset_e2e_notes/thumb',
      ),
    ).toBe(true);

    await preview.getByRole('button', { name: '載入內容預覽（fetch + Authorization blob）' }).click();
    await expect(preview.locator('pre.code-block', { hasText: 'fixture library content asset_e2e_notes' })).toBeVisible();
    const contentReq = api.requests.find(
      (r) => r.method === 'GET' && r.path === '/library/assets/asset_e2e_notes/content',
    );
    expect(contentReq).toBeTruthy();
    expect(contentReq!.headers.authorization).toBe('Bearer tela_e2e_admin_token');

    await panel.getByRole('button', { name: '⬆ 上傳資產' }).click();
    const uploadForm = panel.locator('.live-form-inline', { hasText: '上傳資源（POST /library/uploads' });
    await uploadForm.getByLabel('filename（必填）').fill('uploaded.txt');
    await uploadForm.getByLabel('content_type（選填，後端依副檔名推測）').fill('text/plain');
    await uploadForm.getByLabel('episode_id（選填）').fill('EP07');
    await uploadForm.getByLabel('tags（逗號分隔）').fill('e2e, upload');
    await uploadForm
      .getByLabel(/data URL／base64/)
      .fill('data:text/plain;base64,SGVsbG8=');
    await uploadForm.getByRole('button', { name: '上傳（POST /library/uploads）' }).click();

    await expect(page.getByText(/上傳完成：asset_upload_1（text，/)).toBeVisible();
    const upload = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/library/uploads',
    );
    expect(upload).toBeTruthy();
    expect(upload!.headers['idempotency-key']).toBeTruthy();
    expect(upload!.body).toMatchObject({
      filename: 'uploaded.txt',
      content_type: 'text/plain',
      data_base64: 'data:text/plain;base64,SGVsbG8=',
      source: 'upload',
      episode_id: 'EP07',
      tags: ['e2e', 'upload'],
      notes: null,
    });
    await expect(panel.locator('tr', { hasText: 'asset_upload_1' })).toBeVisible();
    await expect(panel.locator('.result-box', { hasText: '上傳結果' })).toContainText('uploaded.txt');

    const licensePanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'License 驗證' }),
    }).last();
    await licensePanel.getByLabel('license_status').selectOption('verified');
    await licensePanel.getByLabel(/evidence（文字/).fill('contract #123');
    await licensePanel.getByLabel('notes').fill('approved by e2e');
    await licensePanel.getByRole('button', { name: '更新 license（POST /library/assets/{id}/license）' }).click();

    await expect(
      page.getByText('已設定 license_status=verified（verified_by e2e-admin；synced library_asset）'),
    ).toBeVisible();
    const licenseReq = api.requests.find(
      (r) =>
        r.method === 'POST' && r.path === '/library/assets/asset_upload_1/license',
    );
    expect(licenseReq).toBeTruthy();
    expect(licenseReq!.headers['idempotency-key']).toBeTruthy();
    expect(licenseReq!.body).toMatchObject({
      license_status: 'verified',
      evidence: 'contract #123',
      notes: 'approved by e2e',
      expected_version: 1,
    });
    await expect(licensePanel.locator('.result-box', { hasText: 'license 更新完成' })).toContainText(
      'license: verified',
    );

    await panel.locator('tr', { hasText: 'asset_upload_1' }).getByRole('button', { name: '軟刪除' }).click();
    await panel.locator('tr', { hasText: 'asset_upload_1' }).getByRole('button', { name: '確認軟刪除' }).click();
    await expect(page.getByText(/軟刪除 asset asset_upload_1：deleted=true purged=false/)).toBeVisible();
    const softDelete = api.requests.find(
      (r) => r.method === 'DELETE' && r.path === '/library/assets/asset_upload_1',
    );
    expect(softDelete).toBeTruthy();
    expect(softDelete!.headers['idempotency-key']).toBeTruthy();
    await expect(panel.locator('tr', { hasText: 'asset_upload_1' })).toHaveCount(0);

    await panel.locator('tr', { hasText: 'asset_e2e_ref' }).getByRole('button', { name: '詳情／預覽' }).click();
    const purgeLicense = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'License 驗證' }),
    }).last();
    await purgeLicense.getByRole('button', { name: '永久清除（purge=true，需 admin）' }).click();
    await expect(purgeLicense).toContainText('確定要永久清除檔案？');
    await purgeLicense.getByRole('button', { name: '確認永久清除' }).click();

    await expect(page.getByText(/永久清除 asset asset_e2e_ref：deleted=true purged=true/)).toBeVisible();
    const purgeDelete = api.requests.find(
      (r) =>
        r.method === 'DELETE' &&
        r.path === '/library/assets/asset_e2e_ref' &&
        r.query.purge === 'true',
    );
    expect(purgeDelete).toBeTruthy();
    await expect(panel.locator('tr', { hasText: 'asset_e2e_ref' })).toHaveCount(0);
  });

  test('shows error states for assets list and character list with retry', async ({ page, api }) => {
    api.failUntilCleared('GET', '/assets', 500, {
      code: 'internal_error',
      message: 'asset index unavailable',
    });

    await gotoRoute(page, 'assets');
    const assetsError = page.locator('.live-error', { hasText: '讀取 assets 失敗' });
    await expect(assetsError).toBeVisible();
    await expect(assetsError).toContainText('HTTP 500');
    await expect(assetsError).toContainText('asset index unavailable');

    api.clearFailures();
    await assetsError.getByRole('button', { name: '重新整理' }).click();
    await expect(page.locator('tr', { hasText: 'audio_m1' })).toBeVisible();

    api.failUntilCleared('GET', '/library/characters', 500, {
      code: 'internal_error',
      message: 'character store unavailable',
    });
    await page.getByRole('tab', { name: /角色卡（\/library\/characters）/ }).click();
    const charactersError = page.locator('.live-error', { hasText: '讀取角色卡失敗' });
    await expect(charactersError).toBeVisible();
    await expect(charactersError).toContainText('character store unavailable');
    api.clearFailures();
    await charactersError.getByRole('button', { name: '重新整理' }).click();
    await expect(page.locator('tr', { hasText: 'char_e2e_ollie' })).toBeVisible();
  });

  test('character similarity shows advisory/reliability and sends mode/include_details', async ({ page, api }) => {
    await gotoRoute(page, 'assets');
    await page.getByRole('tab', { name: /角色卡（\/library\/characters）/ }).click();
    const panel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '角色卡（GET/POST/PATCH/DELETE /library/characters）' }),
    });
    const row = panel.locator('tr', { hasText: 'char_e2e_ollie' });
    await expect(row.getByRole('button', { name: '找相似' })).toBeVisible();
    await row.getByRole('button', { name: '找相似' }).click();

    await expect(
      page.getByText(/角色相似度 Ollie：backend local，reliability low，advisory=true/),
    ).toBeVisible();
    const simBox = panel.locator('.result-box', {
      hasText: '角色相似度（POST /library/characters/char_e2e_ollie/similarity）',
    });
    await expect(simBox).toContainText('reliability：low');
    await expect(simBox).toContainText('advisory=true');
    await expect(simBox).toContainText('semantic=false');
    await expect(simBox).toContainText('local_feature_hash / v1');
    await expect(simBox).toContainText('duplicate 0.8 · related 0.65');
    await expect(simBox).toContainText('advisory／reliability=low');
    await expect(simBox).toContainText('advisory_same_character_suspected');
    await expect(simBox).toContainText('Pinch');
    await expect(simBox).toContainText('0.91');
    const first = api.requests.find(
      (r) =>
        r.method === 'POST' &&
        r.path === '/library/characters/char_e2e_ollie/similarity',
    );
    expect(first).toBeTruthy();
    expect(first!.body).toEqual({ mode: 'auto', include_details: true });
    expect(first!.headers.authorization).toBe('Bearer tela_e2e_admin_token');

    await panel.getByLabel('相似度 mode').selectOption('text');
    await row.getByRole('button', { name: '找相似' }).click();
    await expect
      .poll(
        () =>
          api.requests.filter(
            (r) =>
              r.method === 'POST' &&
              r.path === '/library/characters/char_e2e_ollie/similarity',
          ).length,
      )
      .toBeGreaterThan(1);
    const all = api.requests.filter(
      (r) =>
        r.method === 'POST' &&
        r.path === '/library/characters/char_e2e_ollie/similarity',
    );
    expect(all[all.length - 1].body).toEqual({ mode: 'text', include_details: true });
    await simBox.getByRole('button', { name: '關閉' }).click();
    await expect(simBox).toHaveCount(0);
  });

  test('non-producer hides character similarity button and explains scope', async ({ page, api }) => {
    api.principal = {
      agent: 'reader',
      scopes: ['read'],
      admin: false,
      series_restricted: false,
    };
    await gotoRoute(page, 'assets');
    await page.getByRole('tab', { name: /角色卡（\/library\/characters）/ }).click();
    const panel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '角色卡（GET/POST/PATCH/DELETE /library/characters）' }),
    });
    await expect(panel.locator('tr', { hasText: 'char_e2e_ollie' })).toBeVisible();
    await expect(panel.getByRole('button', { name: '找相似' })).toHaveCount(0);
    await expect(panel).toContainText('需要 produce 或 admin scope');
    expect(
      api.requests.some((r) => r.path.includes('/similarity')),
    ).toBe(false);
  });

  test('admin deletes artifacts with confirmation and shows artifact_in_use guard details', async ({ page, api }) => {
    await gotoRoute(page, 'assets');
    await page.getByRole('tab', { name: /剪輯產物 artifacts/ }).click();
    const panel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '剪輯產物（GET /episodes/EP07/artifacts）' }),
    });
    const row = panel.locator('tr', { hasText: 'art_ep07_srt' });
    await expect(row.getByRole('button', { name: '刪除' })).toBeVisible();

    api.failNext('DELETE', '/artifacts/art_ep07_srt', 409, {
      code: 'artifact_in_use',
      message: 'artifact_in_use',
      details: {
        artifact_id: 'art_ep07_srt',
        references: [
          { type: 'delivery_receipt', id: 'del_e2e_1', episode_id: 'EP07', cut_id: 'cut_ep07_v1' },
        ],
        hint: 'referenced by delivery receipt; pass cascade=true or admin force=true',
      },
    });
    await row.getByRole('button', { name: '刪除' }).click();
    await row.getByRole('button', { name: '確認刪除' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '刪除 artifact 失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('artifact_in_use');
    await expect(errorBlock).toContainText('delivery_receipt del_e2e_1');
    await expect(errorBlock).toContainText('提示：referenced by delivery receipt');
    await expect(row).toBeVisible();

    await row.getByRole('button', { name: 'force 刪除（admin）' }).click();
    await expect(
      page.getByText(/已刪除 artifact art_ep07_srt（reclaimed 512 B/),
    ).toBeVisible();
    const deletes = api.requests.filter(
      (r) => r.method === 'DELETE' && r.path === '/artifacts/art_ep07_srt',
    );
    expect(deletes).toHaveLength(2);
    expect(deletes[0].query).toEqual({});
    expect(deletes[1].query.force).toBe('true');
    await expect(panel.locator('tr', { hasText: 'art_ep07_srt' })).toHaveCount(0);
    await expect(panel).toContainText('此集數尚無 artifacts');
  });
});
