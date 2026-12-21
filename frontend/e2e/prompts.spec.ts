import { expect, gotoRoute, statTile, test } from './test';

test.describe('提示詞工坊（Live）', () => {
  test('loads open task, claims lease, heartbeats and submits prompt with provenance', async ({ page, api }) => {
    await gotoRoute(page, 'prompts');

    await expect(page.locator('h1.page-title')).toContainText('提示詞工坊（Live）');
    await expect(page.locator('tr', { hasText: 'pt_open_1' })).toBeVisible();
    await expect(
      page.locator('h2.panel-title', { hasText: '三段式提示詞編輯器 · pt_open_1（EP07-01）' }),
    ).toBeVisible();
    await expect(page.locator('.content')).toContainText('I2VA');
    await expect(page.locator('.content')).toContainText('觸發詞 3dsrx');

    const editor = page.getByLabel('integrated_multimodal_description 編輯區');
    await expect(editor).toHaveValue(/3dsrx/);
    await expect(editor).toHaveValue(/12\.25/);
    await expect(editor).toHaveValue(/What color is it\?/);
    await expect(editor).toHaveValue(/It's yellow!/);

    await expect(page.locator('.check-line.is-ok')).toHaveCount(5);
    await expect(page.locator('.check-line.is-bad')).toHaveCount(0);

    await page.getByRole('button', { name: '原子領單（claim）' }).click();
    await expect(page.getByText(/已原子領單 pt_open_1：expected_version v1/)).toBeVisible();
    await expect(statTile(page, 'lease')).toContainText('leas••••••••3456');
    await expect(page.locator('body')).not.toContainText('lease_e2e_token_123456');
    await expect(page.getByText('200 已領單')).toBeVisible();

    await page.getByRole('button', { name: '♥ heartbeat 續約' }).click();
    await expect(page.getByText(/已續約 pt_open_1 lease 至/)).toBeVisible();

    const claim = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/prompt-tasks/pt_open_1/claim',
    );
    expect(claim).toBeTruthy();
    expect(claim!.headers['idempotency-key']).toBeTruthy();
    expect(claim!.headers.authorization).toBe('Bearer tela_e2e_admin_token');
    const heartbeat = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/prompt-tasks/pt_open_1/heartbeat',
    );
    expect(heartbeat!.body).toEqual({ lease_token: 'lease_e2e_token_123456' });

    await page.getByRole('button', { name: '提交提示詞（PUT /prompt-tasks/pt_open_1）' }).click();

    await expect(page.getByText('200 ready：pt_open_1 已提交（lease／nonce／簽名已核驗）')).toBeVisible();
    await expect(page.locator('.info-note', { hasText: '200 ready：已提交' })).toContainText(
      'task pt_open_1 狀態 submitted，expected_version v2',
    );

    const put = api.requests.find(
      (r) => r.method === 'PUT' && r.path === '/prompt-tasks/pt_open_1',
    );
    expect(put).toBeTruthy();
    expect(put!.headers['idempotency-key']).toBeTruthy();
    expect(put!.body).toMatchObject({
      lease_token: 'lease_e2e_token_123456',
      expected_version: 1,
      source: 'h3-prompt-writing',
      skill_version: '2026-11',
      nonce: 'nonce_e2e',
      signature: 'sig_e2e',
      provider: 'web-ui',
      model: 'manual',
    });
    expect(put!.body.prompt).toContain('integrated_multimodal_description:');
    expect(put!.body.prompt).toContain('overall_soundscape:');
    expect(put!.body.prompt).toContain('non_diegetic_music:');
    expect(put!.body.prompt).toContain('3dsrx');
    expect(put!.body.prompt).toContain('12.25');
    expect(put!.body.prompt).toContain('What color is it?');
    expect(put!.body.prompt).toContain("It's yellow!");

    // After submit the page switches to the submitted chip and reloads.
    const listSubmitted = api.requests.filter(
      (r) => r.method === 'GET' && r.path === '/prompt-tasks' && r.query.status === 'submitted',
    );
    expect(listSubmitted.length).toBeGreaterThan(0);
    await expect(page.locator('tr', { hasText: 'pt_open_1' })).toContainText('submitted');
  });

  test('blocks local 422 submission when the three-section prompt is invalid', async ({ page, api }) => {
    await gotoRoute(page, 'prompts');
    await expect(page.locator('h2.panel-title', { hasText: '三段式提示詞編輯器' })).toBeVisible();

    await page.getByRole('button', { name: '原子領單（claim）' }).click();
    await expect(page.getByText('200 已領單')).toBeVisible();

    await page.getByRole('tab', { name: /③ 非敘事配樂/ }).click();
    await page.getByLabel('non_diegetic_music 編輯區').fill('quiet underscore without the required instruction');
    await expect(page.locator('.check-line.is-bad')).toHaveCount(1);

    await page.getByRole('button', { name: '提交提示詞（PUT /prompt-tasks/pt_open_1）' }).click();

    await expect(page.getByText('422 rejected：1 個問題')).toBeVisible();
    await expect(page.locator('.info-note', { hasText: '422 rejected（本地校驗 1 項）' })).toContainText(
      'non_diegetic_music 需寫明「low volume under the dialogue」',
    );
    expect(
      api.requests.some((r) => r.method === 'PUT' && r.path === '/prompt-tasks/pt_open_1'),
    ).toBe(false);
  });

  test('surfaces 409 lease/version conflict on submit without discarding the editor', async ({ page, api }) => {
    await gotoRoute(page, 'prompts');
    await page.getByRole('button', { name: '原子領單（claim）' }).click();
    await expect(page.getByText('200 已領單')).toBeVisible();

    api.failNext('PUT', '/prompt-tasks/pt_open_1', 409, {
      code: 'stale_version_or_lease_expired',
      message: 'expected_version 或 lease 已失效',
      details: { current_version: 2 },
    });

    await page.getByRole('button', { name: '提交提示詞（PUT /prompt-tasks/pt_open_1）' }).click();

    await expect(page.getByText('409 stale_version_or_lease_expired：請重新領單或載入最新工單')).toBeVisible();
    await expect(page.locator('.info-note', { hasText: '409 衝突（stale_version_or_lease_expired）' })).toBeVisible();
    await expect(
      page.locator('h2.panel-title', { hasText: '三段式提示詞編輯器 · pt_open_1' }),
    ).toBeVisible();
  });

  test('filters prompt tasks by status chip and sends the query', async ({ page, api }) => {
    await gotoRoute(page, 'prompts');
    await expect(page.locator('tr', { hasText: 'pt_open_1' })).toBeVisible();

    await page.locator('button.chip', { hasText: 'submitted' }).click();

    await expect(page.locator('tr', { hasText: 'pt_1' })).toBeVisible();
    await expect(page.locator('tr', { hasText: 'pt_open_1' })).toHaveCount(0);
    const requests = api.requests.filter(
      (r) => r.method === 'GET' && r.path === '/prompt-tasks' && r.query.status === 'submitted',
    );
    expect(requests.length).toBeGreaterThan(0);

    await page.locator('button.chip', { hasText: 'claimed' }).click();
    await expect(page.getByText('沒有 claimed 狀態的工單')).toBeVisible();
  });

  test('creates prompt tasks via POST /episodes/{ep}/prompt-tasks and shows 409 error', async ({ page, api }) => {
    await gotoRoute(page, 'prompts');

    await page.getByRole('button', { name: '＋ 派發工單' }).click();
    const createPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '派發提示詞工單' }),
    });
    await expect(createPanel.getByLabel('episode_id')).toHaveValue('EP07');
    await createPanel.getByLabel('shot_ids（選填，逗號分隔；留空=全部）').fill('EP07-01, EP07-02');
    await createPanel.getByLabel('expected_script_version（選填）').fill('4');
    await createPanel.getByRole('button', { name: '派發工單（POST）' }).click();

    await expect(page.getByText('201 已派發 2 張工單（episode EP07，script v4）')).toBeVisible();
    await expect(page.locator('h2.panel-title', { hasText: '派發提示詞工單' })).toHaveCount(0);

    const post = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/episodes/EP07/prompt-tasks',
    );
    expect(post).toBeTruthy();
    expect(post!.body).toEqual({
      type: 'video',
      shot_ids: ['EP07-01', 'EP07-02'],
      expected_script_version: 4,
    });
    expect(post!.headers['idempotency-key']).toBeTruthy();

    await page.getByRole('button', { name: '＋ 派發工單' }).click();
    api.failNext('POST', '/episodes/EP07/prompt-tasks', 409, {
      code: 'script_missing',
      message: '此集尚無有效劇本版本',
    });
    await page.getByRole('button', { name: '派發工單（POST）' }).click();

    const errorBlock = page.locator('.live-error');
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('派發工單失敗');
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('script_missing');
  });
});
