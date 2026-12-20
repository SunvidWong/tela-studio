import { expect, gotoRoute, statTile, test } from './test';

test.describe('Agent 與 API（Live）', () => {
  test('loads API keys, connections, audit count and approvals stats', async ({ page }) => {
    await gotoRoute(page, 'agent-api');

    await expect(page.locator('h1.page-title')).toContainText('Agent 與 API（Live）');
    await expect(page.locator('.content')).toContainText('Agent A Key');
    await expect(page.locator('.content')).toContainText('agent-a');
    await expect(page.locator('.content')).toContainText('tela_act…');
    await expect(page.locator('.content')).toContainText('key_old');

    await expect(statTile(page, 'API keys').locator('.stat-value')).toHaveText('1/2 有效');
    await expect(statTile(page, 'Agent 連線').locator('.stat-value')).toHaveText('2 筆');
    await expect(statTile(page, 'Audit 事件').locator('.stat-value')).toHaveText('6 筆');
    await expect(statTile(page, '待審批').locator('.stat-value')).toHaveText('1');
  });

  test('creates an API key, shows one-time secret and hides it after closing', async ({ page, api }) => {
    await gotoRoute(page, 'agent-api');

    await page.getByLabel('名稱（選填）').fill('QA Key');
    await page.getByLabel('agent（必填）').fill('qa-agent');
    await page.getByRole('checkbox', { name: /produce/ }).check();
    await page.getByLabel('series_scope（逗號分隔，留空＝全部）').fill('ollie');
    await page.getByRole('button', { name: '建立 API key', exact: true }).click();

    const secret = 'tela_e2e_secret_abcdef1234567890';
    await expect(page.locator('h2.panel-title', { hasText: '一次性明文 API key（只顯示這次）' })).toBeVisible();
    await expect(page.locator('.content')).toContainText(secret);
    await expect(page.getByText('已建立 API key：明文只顯示一次，請立即複製；列表只保留 prefix/hint')).toBeVisible();

    const post = api.requests.find((r) => r.method === 'POST' && r.path === '/api-keys');
    expect(post).toBeTruthy();
    expect(post!.body).toEqual({
      name: 'QA Key',
      agent: 'qa-agent',
      scopes: ['read', 'produce'],
      series_scope: ['ollie'],
      rate_limit: 60,
      daily_write_limit: 1000,
    });
    expect(post!.headers['idempotency-key']).toBeTruthy();

    // One-time secret must not be persisted to localStorage.
    const stored = await page.evaluate(() => JSON.stringify(window.localStorage));
    expect(stored).not.toContain(secret);

    await page.getByRole('button', { name: '關閉（不再顯示）' }).click();
    await expect(page.locator('h2.panel-title', { hasText: '一次性明文 API key（只顯示這次）' })).toHaveCount(0);
    await expect(page.locator('body')).not.toContainText(secret);
    await expect(page.locator('tr', { hasText: 'QA Key' })).toBeVisible();
  });

  test('revokes an API key only after confirmation', async ({ page, api }) => {
    await gotoRoute(page, 'agent-api');

    const row = page.locator('tr', { hasText: 'Agent A Key' });
    await row.getByRole('button', { name: '撤銷' }).click();

    await expect(page.locator('.content')).toContainText('確認撤銷 API key？');
    await page.locator('.info-note', { hasText: '確認撤銷 API key？' }).getByRole('button', { name: '確認' }).click();

    await expect(page.getByText('已撤銷 API key key_agent-a（狀態 revoked）')).toBeVisible();

    const revoke = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/api-keys/key_agent-a/revoke',
    );
    expect(revoke).toBeTruthy();
    expect(revoke!.headers['idempotency-key']).toBeTruthy();

    const updatedRow = page.locator('tr', { hasText: 'Agent A Key' });
    await expect(updatedRow).toContainText('已撤銷');
    await expect(updatedRow.getByRole('button', { name: '撤銷' })).toHaveCount(0);
  });

  test('filters audit events with type prefix and shows payload', async ({ page, api }) => {
    await gotoRoute(page, 'agent-api');

    await page.getByRole('tab', { name: /Audit/ }).click();
    await page.getByLabel('type').fill('api_key');
    await page.getByRole('button', { name: '查詢（重設 after）' }).click();

    await expect(page.locator('.content')).toContainText('count / limit');
    await expect(page.locator('.kv', { hasText: 'count / limit' })).toContainText('2 / 50');
    await expect(page.locator('.content')).toContainText('api_key.created');
    await expect(page.locator('.content')).toContainText('api_key.revoked');
    await expect(page.locator('tr', { hasText: 'episode.produce_planned' })).toHaveCount(0);

    const audit = api.requests.filter((r) => r.method === 'GET' && r.path === '/audit/events');
    expect(audit.some((r) => r.query.type === 'api_key' && r.query.limit === '50')).toBe(true);

    const firstRow = page.locator('tr', { hasText: 'api_key.created' }).first();
    await firstRow.getByRole('button', { name: 'payload' }).click();
    await expect(page.locator('.result-box', { hasText: 'audit payload' })).toContainText('key_agent-a');
  });

  test('approves a pending approval request with reason', async ({ page, api }) => {
    await gotoRoute(page, 'agent-api');

    await page.getByRole('tab', { name: /審批佇列/ }).click();
    await expect(page.locator('.content')).toContainText('apr_pending_1');
    await expect(page.locator('.content')).toContainText('apr_done_1');

    await page.getByLabel('決定原因（選填；approve／reject 共用）').fill('reviewed by e2e');
    const row = page.locator('tr', { hasText: 'apr_pending_1' });
    await row.getByRole('button', { name: '批准' }).click();

    await expect(
      page.getByText('apr_pending_1 → approved（POST /approvals/apr_pending_1/approve）'),
    ).toBeVisible();

    const approve = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/approvals/apr_pending_1/approve',
    );
    expect(approve).toBeTruthy();
    expect(approve!.body).toEqual({ reason: 'reviewed by e2e' });
    expect(approve!.headers['idempotency-key']).toBeTruthy();
  });
});
