import { expect, gotoRoute, statTile, test } from './test';

test.describe('生成任務（Live）', () => {
  test('lists jobs, counts statuses and filters by tab', async ({ page }) => {
    await gotoRoute(page, 'jobs');

    await expect(page.locator('h1.page-title')).toContainText('生成任務（Live）');
    await expect(page.locator('.content')).toContainText('job_running');
    await expect(page.locator('.content')).toContainText('job_queued');
    await expect(page.locator('.content')).toContainText('job_done');
    await expect(page.locator('.content')).toContainText('job_parked');

    await expect(statTile(page, '執行中').locator('.stat-value')).toHaveText('1');
    await expect(statTile(page, '排隊中').locator('.stat-value')).toHaveText('1');
    await expect(statTile(page, '已完成').locator('.stat-value')).toHaveText('1');
    await expect(statTile(page, '擱置 parked').locator('.stat-value')).toHaveText('1');

    await page.getByRole('tab', { name: /已完成/ }).click();
    await expect(page.locator('tr', { hasText: 'job_done' })).toBeVisible();
    await expect(page.locator('tr', { hasText: 'job_running' })).toHaveCount(0);

    await page.getByRole('tab', { name: /失敗/ }).click();
    await expect(page.getByText('這個篩選條件沒有任務')).toBeVisible();

    await page.getByRole('tab', { name: /全部/ }).click();
    await expect(page.locator('tr', { hasText: 'job_running' })).toBeVisible();
  });

  test('opens job detail and patches priority with expected_version', async ({ page, api }) => {
    await gotoRoute(page, 'jobs');

    const row = page.locator('tr', { hasText: 'job_running' });
    await row.getByRole('button', { name: '詳情' }).click();

    await expect(page.locator('h2.panel-title', { hasText: '任務詳情（GET /jobs/job_running）' })).toBeVisible();
    await expect(page.locator('.content')).toContainText('job.queued');
    await expect(page.locator('.content')).toContainText('job.started');

    await page.getByLabel('priority').fill('25');
    await page.getByRole('button', { name: '設定優先級（PATCH）' }).click();

    await expect(page.getByText('已更新 job_running 優先級為 25')).toBeVisible();

    const patch = api.requests.find((r) => r.method === 'PATCH' && r.path === '/jobs/job_running');
    expect(patch).toBeTruthy();
    expect(patch!.body).toEqual({ priority: 25, expected_version: 1 });
  });

  test('cancels a queued job via POST /jobs/{id}/cancel', async ({ page, api }) => {
    await gotoRoute(page, 'jobs');

    const row = page.locator('tr', { hasText: 'job_queued' });
    await row.getByRole('button', { name: '取消' }).click();

    await expect(page.getByText('已取消 job_queued（狀態 cancelled，cancel_requested=true）')).toBeVisible();
    await expect(page.locator('tr', { hasText: 'job_queued' })).toContainText('已取消');

    const cancel = api.requests.find((r) => r.method === 'POST' && r.path === '/jobs/job_queued/cancel');
    expect(cancel).toBeTruthy();
    expect(cancel!.body).toEqual({ expected_version: 1 });
  });

  test('validates free render prompt and submits POST /renders (202)', async ({ page, api }) => {
    await gotoRoute(page, 'jobs');

    await page.getByRole('button', { name: '＋ 自由生成（POST /renders）' }).click();
    await page.getByRole('button', { name: '提交自由生成（202）' }).click();
    await expect(page.getByText('自由生成需要 prompt')).toBeVisible();

    await page.getByLabel('prompt（必填）').fill('a yellow duckling in a sunny garden');
    await page.getByLabel('priority').fill('7');
    await page.getByRole('button', { name: '提交自由生成（202）' }).click();

    await expect(page.getByText('202 Accepted：已建立自由生成 job job_free_1／render r_free_1')).toBeVisible();
    await expect(page.locator('h2.panel-title', { hasText: '自由生成（POST /renders）' })).toHaveCount(0);

    const render = api.requests.find((r) => r.method === 'POST' && r.path === '/renders');
    expect(render).toBeTruthy();
    expect(render!.body.prompt).toBe('a yellow duckling in a sunny garden');
    expect(render!.body.priority).toBe(7);
    expect(render!.body.type).toBe('video');
    expect(render!.headers['idempotency-key']).toBeTruthy();
  });
});
