import { expect, gotoRoute, test } from './test';

test.describe('審核中心（Live）', () => {
  test('loads pending queue, selects detail and runs VLM shadow review', async ({ page, api }) => {
    await gotoRoute(page, 'review');

    await expect(page.locator('h1.page-title')).toContainText('審核中心（Live）');
    await expect(page.locator('.content')).toContainText('rv_pending_1');
    await expect(page.locator('.content')).toContainText('rv_pending_2');
    await expect(page.locator('.content')).toContainText('render · EP07-01');
    await expect(page.locator('h2.panel-title', { hasText: 'render · EP07-01' })).toBeVisible();
    await expect(page.locator('.content')).toContainText('expected_version 2');

    const detailRequest = api.requests.find((r) => r.method === 'GET' && r.path === '/reviews/rv_pending_1');
    expect(detailRequest).toBeTruthy();

    await page.getByRole('button', { name: 'POST /renders/EP07-01/vlm-review' }).click();

    await expect(
      page.getByText('VLM 影子預審完成：ollama/qwen3-vl:8b，建議 unsure（shadow=true）'),
    ).toBeVisible();
    await expect(page.locator('.content')).toContainText('VLM shadow result for EP07-01');
    await expect(page.locator('.content')).toContainText('角色數量與外觀');
    await expect(page.locator('.content')).toContainText('首幀描述符合');
    await expect(page.locator('.content')).toContainText('0.62');

    const vlm = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/renders/EP07-01/vlm-review',
    );
    expect(vlm).toBeTruthy();
    expect(vlm!.headers['idempotency-key']).toBeTruthy();
  });

  test('filters queue by gate and selects matching record', async ({ page, api }) => {
    await gotoRoute(page, 'review');
    await expect(page.locator('.content')).toContainText('render · EP07-01');

    await page.getByLabel('gate').selectOption('Q0');

    await expect(page.locator('.content')).toContainText('prompt · pt_1');
    await expect(page.locator('.queue-card', { hasText: 'render · EP07-01' })).toHaveCount(0);

    const queueRequests = api.requests.filter((r) => r.method === 'GET' && r.path === '/reviews/queue');
    expect(queueRequests.some((r) => r.query.gate === 'Q0' && r.query.status === 'pending')).toBe(true);
  });

  test('submits verdict with expected_version, body fields and Idempotency-Key', async ({ page, api }) => {
    await gotoRoute(page, 'review');
    await expect(page.locator('h2.panel-title', { hasText: 'render · EP07-01' })).toBeVisible();

    await page.getByLabel('reason_code').fill('character_look_mismatch');
    await page.getByLabel('tags（逗號分隔）').fill('color, hands');
    await page.getByLabel('notes').fill('please fix the hands');
    await page.getByRole('button', { name: 'fail 退回' }).click();

    await expect(page.getByText('已送出判定：rv_pending_1 → fail（status=decided）')).toBeVisible();

    const verdict = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/reviews/rv_pending_1/verdict',
    );
    expect(verdict).toBeTruthy();
    expect(verdict!.headers['idempotency-key']).toBeTruthy();
    expect(verdict!.body).toMatchObject({
      expected_version: 2,
      verdict: 'fail',
      subject_type: 'render',
      subject_id: 'EP07-01',
      gate: 'Q2',
      reason_code: 'character_look_mismatch',
      tags: ['color', 'hands'],
      notes: 'please fix the hands',
      reviewer: 'web-ui',
      agent_name: 'web-ui',
    });

    // Pending queue reloads after the decision, so only rv_pending_2 remains.
    await expect(page.locator('.queue-card', { hasText: 'rv_pending_1' })).toHaveCount(0);
    await expect(page.locator('.queue-card', { hasText: 'rv_pending_2' })).toBeVisible();
  });

  test('surfaces 409 stale_version error on verdict submit', async ({ page, api }) => {
    await gotoRoute(page, 'review');
    await expect(page.locator('h2.panel-title', { hasText: 'render · EP07-01' })).toBeVisible();

    api.failNext('POST', '/reviews/rv_pending_1/verdict', 409, {
      code: 'stale_version',
      message: '版本已更新',
      details: { current_version: 3 },
      request_id: 'req_e2e_conflict',
    });

    await page.getByRole('button', { name: 'pass 通過' }).click();

    const errorBlock = page.locator('.live-error');
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('送出判定失敗');
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('stale_version');
    await expect(errorBlock).toContainText('目前版本：3');
    await expect(errorBlock).toContainText('X-Request-ID：req_e2e_conflict');
  });

  test('loads audit report for an episode', async ({ page, api }) => {
    await gotoRoute(page, 'review');

    const auditPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '集數審計報告' }),
    });
    await auditPanel.getByLabel('audit episode id').fill('EP07');
    await auditPanel.getByRole('button', { name: '載入審計報告' }).click();

    await expect(auditPanel).toContainText('rv_pending_1、rv_pending_2');
    await expect(auditPanel).toContainText('total_reviews');
    await expect(auditPanel).toContainText('delivery_blocked');
    await expect(auditPanel).toContainText('Q3');
    await expect(auditPanel).toContainText('rv_decided_1');

    const report = api.requests.find(
      (r) => r.method === 'GET' && r.path === '/episodes/EP07/audit-report',
    );
    expect(report).toBeTruthy();
  });
});
