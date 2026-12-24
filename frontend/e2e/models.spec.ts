import { expect, gotoRoute, statTile, test } from './test';

test.describe('模型與路由（Live）', () => {
  test('loads routes, providers, usage totals and toggles local_only with PATCH', async ({ page, api }) => {
    await gotoRoute(page, 'models');

    await expect(page.locator('h1.page-title')).toContainText('模型與路由（Live）');
    await expect(statTile(page, 'model routes').locator('.stat-value')).toHaveText('1');
    await expect(statTile(page, 'model routes')).toContainText('local_only 1 / 1');
    await expect(statTile(page, 'providers').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, 'providers')).toContainText('2 個可用 · 本地 2');
    await expect(statTile(page, '用量成本').locator('.stat-value')).toHaveText('$0.25');
    await expect(statTile(page, '用量成本')).toContainText('2 筆 · 預扣中 0');
    await expect(statTile(page, 'tokens（in／out）').locator('.stat-value')).toHaveText('1200 / 300');
    await expect(statTile(page, 'tokens（in／out）')).toContainText('12.25s · settled 2');

    const routeRow = page.locator('tr', { hasText: 'prompt.write' });
    await expect(routeRow).toContainText('#1 ollama / qwen3:14b');
    await expect(routeRow).toContainText('— · $1.00 · —');
    await expect(routeRow.locator('button.toggle')).toHaveText('開');

    await routeRow.locator('button.toggle').click();

    await expect(page.getByText('prompt.write：local_only → false（version v2）')).toBeVisible();
    await expect(page.locator('tr', { hasText: 'prompt.write' }).locator('button.toggle')).toHaveText('關');

    const patch = api.requests.find(
      (r) => r.method === 'PATCH' && r.path === '/model-routes',
    );
    expect(patch).toBeTruthy();
    expect(patch!.body).toMatchObject({
      task: 'prompt.write',
      local_only: false,
      expected_version: 1,
      timeout: 30,
    });
    expect(patch!.body.targets).toEqual([
      expect.objectContaining({ provider: 'ollama', model: 'qwen3:14b' }),
    ]);
  });

  test('opens route detail, saves JSON via PATCH, validates JSON and overwrites via POST', async ({ page, api }) => {
    await gotoRoute(page, 'models');

    await page.locator('tr', { hasText: 'prompt.write' }).getByRole('button', { name: '詳情／編輯' }).click();
    const detailPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '路由詳情與編輯（prompt.write）' }),
    });
    await expect(detailPanel).toBeVisible();
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/model-routes/prompt.write',
      ),
    ).toBe(true);

    const editor = detailPanel.getByLabel('路由 JSON 編輯器');
    await expect(editor).toHaveValue(/"task": "prompt.write"/);
    await expect(editor).toHaveValue(/"local_only": true/);

    await editor.fill(
      JSON.stringify(
        {
          task: 'prompt.write',
          targets: [{ provider: 'ollama', model: 'qwen3:14b' }],
          local_only: false,
          budget: { per_episode: null, per_day: 500000, per_call: null },
          timeout: 45,
          expected_version: 1,
        },
        null,
        2,
      ),
    );
    await detailPanel.getByRole('button', { name: '儲存（PATCH /model-routes）' }).click();

    await expect(page.getByText('PATCH /model-routes 成功：prompt.write → v2')).toBeVisible();
    const patch = api.requests.find(
      (r) => r.method === 'PATCH' && r.path === '/model-routes',
    );
    expect(patch).toBeTruthy();
    expect(patch!.body).toMatchObject({
      task: 'prompt.write',
      local_only: false,
      timeout: 45,
      expected_version: 1,
    });
    await expect(detailPanel).toContainText('prompt.write · v2');

    const patchCountBefore = api.requests.filter(
      (r) => r.method === 'PATCH' && r.path === '/model-routes',
    ).length;
    await editor.fill('{not valid json');
    await detailPanel.getByRole('button', { name: '儲存（PATCH /model-routes）' }).click();
    await expect(detailPanel.locator('.info-note', { hasText: 'JSON 解析失敗' })).toBeVisible();
    expect(
      api.requests.filter((r) => r.method === 'PATCH' && r.path === '/model-routes').length,
    ).toBe(patchCountBefore);

    await editor.fill(
      JSON.stringify(
        {
          task: 'prompt.write',
          targets: [{ provider: 'ollama', model: 'qwen3:14b' }],
          local_only: true,
          budget: { per_episode: null, per_day: 1_000_000, per_call: null },
          timeout: 30,
          expected_version: 2,
        },
        null,
        2,
      ),
    );
    await detailPanel.getByRole('button', { name: /建立／覆寫（POST \/model-routes\/prompt\.write）/ }).click();
    await expect(page.getByText('POST /model-routes/prompt.write 成功：v3')).toBeVisible();
    const post = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/model-routes/prompt.write',
    );
    expect(post).toBeTruthy();
    expect(post!.body).toMatchObject({ local_only: true, expected_version: 2, timeout: 30 });
  });

  test('lists providers, fetches models and tests connectivity', async ({ page, api }) => {
    await gotoRoute(page, 'models');
    await page.getByRole('tab', { name: /供應商與模型/ }).click();

    const fakeCard = page.locator('.provider-card', { hasText: 'fake' }).filter({ hasText: 'FakeProvider' });
    await expect(fakeCard).toBeVisible();
    await expect(fakeCard).toContainText('fake-chat、fake-vl');
    await expect(fakeCard).toContainText('本地');
    await expect(fakeCard).toContainText('啟用');
    await expect(fakeCard).toContainText('可用');
    const ollamaCard = page.locator('.provider-card', { hasText: 'OllamaProvider' });
    await expect(ollamaCard).toContainText('qwen3:14b');

    await fakeCard.getByRole('button', { name: '取得模型' }).click();
    await expect(page.getByText('GET /providers/fake/models：1 個模型')).toBeVisible();
    await expect(fakeCard).toContainText('GET models（1）');
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/providers/fake/models',
      ),
    ).toBe(true);

    await fakeCard.getByRole('button', { name: '測試連線' }).click();
    await expect(page.getByText('POST /providers/fake/test：OK（12.3 ms）')).toBeVisible();
    await expect(fakeCard).toContainText('OK · 12.3 ms');
    const testReq = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/providers/fake/test',
    );
    expect(testReq).toBeTruthy();
    expect(testReq!.headers.authorization).toBe('Bearer tela_e2e_admin_token');
  });

  test('filters usage ledger with query params and clears filters', async ({ page, api }) => {
    await gotoRoute(page, 'models');
    await page.getByRole('tab', { name: /用量帳本/ }).click();

    await expect(page.locator('tr', { hasText: 'pc_e2e_1' })).toContainText('review.vlm');
    await expect(page.locator('tr', { hasText: 'pc_e2e_1' })).toContainText('ollama / qwen3-vl:8b');
    await expect(page.locator('tr', { hasText: 'pc_e2e_1' })).toContainText('$0.2500');
    await expect(page.locator('tr', { hasText: 'pc_e2e_2' })).toContainText('prompt.write');
    await expect(page.locator('.content')).toContainText('外送資料');
    await expect(page.locator('tr', { hasText: 'pc_e2e_1' })).toContainText('review_image');
    await expect(page.locator('tr', { hasText: 'pc_e2e_2' })).toContainText('本地／無');

    const filterPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '用量篩選' }),
    });
    await filterPanel.getByLabel('task').fill('review.vlm');
    await filterPanel.getByLabel('provider').fill('ollama');
    await filterPanel.getByRole('button', { name: '查詢（GET /usage）' }).click();

    await expect(page.locator('tr', { hasText: 'pc_e2e_1' })).toBeVisible();
    await expect(page.locator('tr', { hasText: 'pc_e2e_2' })).toHaveCount(0);
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/usage' &&
          r.query.task === 'review.vlm' &&
          r.query.provider === 'ollama',
      ),
    ).toBe(true);

    await filterPanel.getByRole('button', { name: '清除篩選' }).click();
    await expect(page.locator('tr', { hasText: 'pc_e2e_2' })).toBeVisible();
  });

  test('shows 500 load error, retries, and surfaces 409 stale_version on route PATCH', async ({ page, api }) => {
    api.failUntilCleared('GET', '/model-routes', 500, {
      code: 'internal_error',
      message: 'route store unavailable',
    });

    await gotoRoute(page, 'models');

    const errorBlock = page.locator('.live-error', { hasText: '讀取 model-routes 失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 500');
    await expect(errorBlock).toContainText('route store unavailable');

    api.clearFailures();
    await errorBlock.getByRole('button', { name: '重新整理' }).click();
    await expect(page.locator('tr', { hasText: 'prompt.write' })).toBeVisible();
    await expect(errorBlock).toHaveCount(0);

    api.failNext('PATCH', '/model-routes', 409, {
      code: 'stale_version',
      message: '路由版本已更新',
      details: { current_version: 2 },
    });
    await page.locator('tr', { hasText: 'prompt.write' }).locator('button.toggle').click();

    const actionError = page.locator('.live-error', {
      hasText: '路由操作失敗（PATCH／POST 需 admin scope）',
    });
    await expect(actionError).toBeVisible();
    await expect(actionError).toContainText('HTTP 409');
    await expect(actionError).toContainText('stale_version');
    await expect(actionError).toContainText('目前版本：2');
  });

  test('parses API docs into a setup draft, tests with a one-shot key and saves without the key', async ({ page, api }) => {
    await gotoRoute(page, 'models');
    await page.getByRole('tab', { name: /接入助手/ }).click();

    await expect(page.locator('h2.panel-title', { hasText: '模型接入助手' })).toBeVisible();
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/providers/setup')).toBe(true);

    const docs = [
      'Base URL: https://api.demo.example/v1/chat/completions',
      'Models: demo-chat, demo-vl',
      'POST /chat/completions',
    ].join('\n');
    await page.getByLabel('API 文件文字').fill(docs);
    await page.getByRole('button', { name: /產生草稿/ }).click();

    await expect(page.locator('.panel-title', { hasText: '草稿檢查：demo-provider' })).toBeVisible();
    await expect(page.locator('.content')).toContainText('靜態模板');
    await expect(page.locator('.content')).toContainText('demo-chat');
    expect(
      api.requests.some(
        (r) => r.method === 'POST' && r.path === '/providers/setup:draft' && r.body?.docs === docs,
      ),
    ).toBe(true);

    const oneShotKey = ['sk', 'one-shot', 'key', '1234567890'].join('-');
    await page.getByLabel('接入測試 API key').fill(oneShotKey);
    await page.getByRole('button', { name: /測試連線/ }).click();
    await expect(page.getByText('測試連線 OK：2 個模型（key 只用於本次測試，不會保存）')).toBeVisible();
    await expect(page.locator('.content')).toContainText('連線成功：HTTP 200');
    await expect(page.locator('body')).not.toContainText(oneShotKey);
    const testReq = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/providers/setup:test',
    );
    expect(testReq).toBeTruthy();
    expect(testReq!.body).toMatchObject({ base_url: 'https://api.demo.example/v1', api_key: oneShotKey, allow_private: false });

    await page.getByRole('button', { name: /保存接入配置（不含 key）/ }).click();
    await expect(page.getByText('已保存接入配置 demo-provider v1（不含 API key）')).toBeVisible();
    const saveReq = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/providers/setup:save',
    );
    expect(saveReq).toBeTruthy();
    expect(saveReq!.body.provider_id).toBe('demo-provider');
    expect(saveReq!.body.base_url).toBe('https://api.demo.example/v1');
    expect(saveReq!.body.expected_version).toBeUndefined();
    expect(saveReq!.body.api_key).toBeUndefined();
    expect(JSON.stringify(saveReq!.body)).not.toContain(oneShotKey);
    await expect(page.locator('.content')).toContainText('TELA_DEMO_PROVIDER_API_KEY');
    await expect(page.locator('tr', { hasText: 'demo-provider' })).toContainText('v1');
    await expect(page.locator('body')).not.toContainText(oneShotKey);
  });

  test('surfaces SSRF-blocked private/metadata targets and allows admin opt-in for loopback', async ({ page, api }) => {
    await gotoRoute(page, 'models');
    await page.getByRole('tab', { name: /接入助手/ }).click();
    await page.getByLabel('API 文件文字').fill('Base URL: https://api.demo.example/v1\nModels: demo-chat');
    await page.getByRole('button', { name: /產生草稿/ }).click();

    const baseUrl = page.getByLabel('base_url', { exact: true });
    await baseUrl.fill('http://169.254.169.254/latest/meta-data');
    await page.getByRole('button', { name: /測試連線/ }).click();
    const errorBlock = page.locator('.live-error', { hasText: '接入助手操作失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('ssrf_blocked');
    await expect(errorBlock).toContainText('link_local_or_metadata');
    await expect(errorBlock).toContainText('SSRF 防護');

    await baseUrl.fill('http://127.0.0.1:11434');
    await page.getByRole('button', { name: /測試連線/ }).click();
    await expect(errorBlock).toContainText('loopback_blocked');

    await page.getByLabel('允許本機與內網位址').check();
    await page.getByRole('button', { name: /測試連線/ }).click();
    await expect(page.getByText('測試連線 OK：2 個模型（key 只用於本次測試，不會保存）')).toBeVisible();
    const lastTest = [...api.requests].reverse().find((r) => r.method === 'POST' && r.path === '/providers/setup:test');
    expect(lastTest?.body).toMatchObject({ base_url: 'http://127.0.0.1:11434', allow_private: true });
  });
});
