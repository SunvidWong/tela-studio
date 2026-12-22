import { expect, gotoRoute, statTile, test } from './test';

test.describe('集數詳情（Live）', () => {
  test('loads episode, shots, render list, prompt tasks and audit report', async ({ page, api }) => {
    await gotoRoute(page, 'episode');

    await expect(page.locator('h1.page-title')).toContainText('集數詳情（Live）');
    await expect(statTile(page, '集數').locator('.stat-value')).toHaveText('EP07');
    await expect(statTile(page, '集數')).toContainText('Colors All Around · 系列 ollie');
    await expect(statTile(page, '段落（shots）').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '待審').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, 'Q3 交付').locator('.stat-value')).toHaveText('阻擋');
    await expect(statTile(page, 'Q3 交付')).toContainText('delivery_blocked=true');
    await expect(statTile(page, '引擎').locator('.stat-value')).toHaveText('1');

    const content = page.locator('.content');
    await expect(content).toContainText('EP07-01');
    await expect(content).toContainText('EP07-02');
    await expect(content).toContainText('Ollie 指著黃色貝殼，鏡頭緩慢推近');
    await expect(content).toContainText('What color is it?');
    await expect(content).toContainText('是黃色的！');

    await expect(page.locator('tr', { hasText: 'r_ep07_01' })).toBeVisible();
    await expect(page.locator('tr', { hasText: 'r_ep07_00' })).toContainText('superseded');
    await expect(page.locator('tr', { hasText: 'pt_open_1' }).first()).toBeVisible();
    await expect(page.locator('tr', { hasText: 'pt_1' }).first()).toBeVisible();

    await expect(content).toContainText('total_reviews');
    await expect(content).toContainText('rv_pending_1、rv_pending_2');
    await expect(content).toContainText('rv_decided_1');
    await expect(content).toContainText('pass 1 · fail 0 · unsure 0');

    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/episodes/EP07'),
    ).toBe(true);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/episodes/EP07/prompt-tasks'),
    ).toBe(true);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/episodes/EP07/audit-report'),
    ).toBe(true);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/shots/EP07-01/renders'),
    ).toBe(true);
  });

  test('selects another shot, opens render detail and runs VLM shadow review', async ({ page, api }) => {
    await gotoRoute(page, 'episode');
    await expect(page.locator('h2.panel-title', { hasText: '分鏡 × 首幀／影片／提示詞（shots）' })).toBeVisible();

    await page.locator('button.shot-card', { hasText: 'EP07-02' }).click();
    await expect(page.locator('.panel-foot-note')).toContainText('已選取：EP07-02');
    await expect(page.locator('.content')).toContainText('Stella 轉圈展示紅色貝殼');
    await expect(page.locator('.content')).toContainText('是紅色的！');
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/shots/EP07-02/renders'),
    ).toBe(true);

    await page.locator('button.shot-card', { hasText: 'EP07-01' }).click();
    await page.locator('tr', { hasText: 'r_ep07_01' }).getByRole('button', { name: 'GET 詳情' }).click();

    const detailPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Render 詳情（GET /renders/r_ep07_01）' }),
    });
    await expect(detailPanel).toBeVisible();
    await expect(detailPanel).toContainText('fixture render preview prompt');
    await expect(detailPanel).toContainText('"seed": 12345');
    const renderRequest = api.requests.find(
      (r) => r.method === 'GET' && r.path === '/renders/r_ep07_01',
    );
    expect(renderRequest).toBeTruthy();

    await detailPanel.getByRole('button', { name: 'POST /renders/{id}/vlm-review' }).click();
    await expect(page.getByText('VLM 影子預審完成：ollama/qwen3-vl:8b，建議 unsure（shadow=true）')).toBeVisible();
    const vlmBox = detailPanel.locator('.result-box');
    await expect(vlmBox).toContainText('shadow=true');
    await expect(vlmBox).toContainText('VLM shadow result for r_ep07_01');
    await expect(vlmBox).toContainText('角色數量與外觀');
    await expect(vlmBox).toContainText('首幀描述符合');
    await expect(vlmBox).toContainText('00:04–00:06');
    await expect(vlmBox).toContainText('0.62');

    const vlm = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/renders/r_ep07_01/vlm-review',
    );
    expect(vlm).toBeTruthy();
    expect(vlm!.headers['idempotency-key']).toBeTruthy();
  });

  test('submits render and retake with payload, idempotency and 202 handling', async ({ page, api }) => {
    await gotoRoute(page, 'episode');
    await expect(page.locator('h2.panel-title', { hasText: '提交生成／重做（EP07-01）' })).toBeVisible();

    await page.getByLabel('priority').fill('3');
    await page.getByLabel('seed（留空自動）').fill('42');
    await page
      .getByLabel('prompt override（留空使用該段最新已提交提示詞）')
      .fill('3dsrx, Ollie points at a yellow shell, 12.25s continuous timeline');
    await page.getByRole('button', { name: '提交生成（POST render，202）' }).click();

    await expect(
      page.getByText('202 Accepted：job job_shot_render／render r_shot_new（video v1，gpu shared）'),
    ).toBeVisible();

    const render = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/shots/EP07-01/render',
    );
    expect(render).toBeTruthy();
    expect(render!.headers['idempotency-key']).toBeTruthy();
    expect(render!.body).toMatchObject({
      type: 'video',
      engine: 'mock',
      prompt: '3dsrx, Ollie points at a yellow shell, 12.25s continuous timeline',
      seed: 42,
      priority: 3,
      gpu: { mode: 'shared' },
    });

    await page.getByRole('button', { name: '單段重做（retake base r_shot_new）' }).click();
    await expect(page.getByText('202 Accepted：已建立重做任務 job_shot_retake（base r_shot_new）')).toBeVisible();

    const retake = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/shots/EP07-01/retake',
    );
    expect(retake).toBeTruthy();
    expect(retake!.headers['idempotency-key']).toBeTruthy();
    expect(retake!.body).toMatchObject({
      engine: 'mock',
      priority: 3,
      seed: 42,
      gpu: { mode: 'shared' },
      base_render_id: 'r_shot_new',
    });
  });

  test('switches to an episode without shots and shows 404/500 error states with retry', async ({ page, api }) => {
    await gotoRoute(page, 'episode');
    await expect(statTile(page, '集數').locator('.stat-value')).toHaveText('EP07');

    const episodeInput = page.getByLabel('episode id');
    await episodeInput.fill('EP08');
    await page.getByRole('button', { name: '載入集數' }).click();

    await expect(statTile(page, '集數').locator('.stat-value')).toHaveText('EP08');
    await expect(page.locator('.content')).toContainText('My Family');
    await expect(page.getByText('此集數沒有 shots')).toBeVisible();
    await expect(page.getByText('此集尚無提示詞工單')).toBeVisible();
    expect(api.requests.some((r) => r.method === 'GET' && r.path === '/episodes/EP08')).toBe(true);

    await episodeInput.fill('EP99');
    await page.getByRole('button', { name: '載入集數' }).click();
    const notFound = page.locator('.live-error');
    await expect(notFound).toBeVisible();
    await expect(notFound).toContainText('讀取集數失敗');
    await expect(notFound).toContainText('HTTP 404');
    await expect(notFound).toContainText('not_found');
    await expect(notFound).toContainText('找不到集數 EP99');
  });

  test('shows 500 error on initial episode fetch and recovers on retry', async ({ page, api }) => {
    api.failUntilCleared('GET', '/episodes/EP07', 500, {
      code: 'internal_error',
      message: 'episode store unavailable',
    });

    await gotoRoute(page, 'episode');

    const errorBlock = page.locator('.live-error');
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('讀取集數失敗');
    await expect(errorBlock).toContainText('HTTP 500');
    await expect(errorBlock).toContainText('internal_error');
    await expect(errorBlock).toContainText('episode store unavailable');

    api.clearFailures();
    await errorBlock.getByRole('button', { name: '重新整理' }).click();
    await expect(statTile(page, '集數').locator('.stat-value')).toHaveText('EP07');
    await expect(page.locator('.live-error')).toHaveCount(0);
  });

  test('admin deletes a render with confirmation, shows render_in_use guard and can force', async ({ page, api }) => {
    await gotoRoute(page, 'episode');
    const rendersPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Renders（GET /shots/EP07-01/renders）' }),
    });
    const row = rendersPanel.locator('tr', { hasText: 'r_ep07_01' });
    await expect(row.getByRole('button', { name: '刪除' })).toBeVisible();

    api.failNext('DELETE', '/renders/r_ep07_01', 409, {
      code: 'render_in_use',
      message: 'render_in_use',
      details: {
        render_id: 'r_ep07_01',
        references: [
          { type: 'cut', id: 'cut_ep07_v1', episode_id: 'EP07', status: 'frozen', version: 1 },
        ],
        hint: 'render is referenced by cuts; an admin token can pass force=true',
      },
    });
    await row.getByRole('button', { name: '刪除' }).click();
    await expect(row.getByRole('button', { name: 'force 刪除（admin）' })).toBeVisible();
    await row.getByRole('button', { name: '確認刪除' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '刪除 render 失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('render_in_use');
    await expect(errorBlock).toContainText('cut cut_ep07_v1');
    await expect(errorBlock).toContainText('提示：render is referenced by cuts');
    await expect(row).toBeVisible();

    await row.getByRole('button', { name: 'force 刪除（admin）' }).click();
    await expect(page.getByText(/已刪除 render r_ep07_01（reclaimed 1024 B/)).toBeVisible();
    const deletes = api.requests.filter(
      (r) => r.method === 'DELETE' && r.path === '/renders/r_ep07_01',
    );
    expect(deletes).toHaveLength(2);
    expect(deletes[0].query).toEqual({});
    expect(deletes[1].query.force).toBe('true');
    await expect(rendersPanel.locator('tr', { hasText: 'r_ep07_01' })).toHaveCount(0);
  });

  test('read-only token hides render delete buttons and shows scope/guard note', async ({ page, api }) => {
    api.principal = {
      agent: 'reader',
      scopes: ['read'],
      admin: false,
      series_restricted: false,
    };
    await gotoRoute(page, 'episode');
    const rendersPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Renders（GET /shots/EP07-01/renders）' }),
    });
    await expect(rendersPanel.locator('tr', { hasText: 'r_ep07_01' })).toBeVisible();
    await expect(rendersPanel.getByRole('button', { name: '刪除' })).toHaveCount(0);
    await expect(rendersPanel).toContainText('刪除 render（DELETE /renders/{id}）需要 produce 或 admin scope');
    expect(
      api.requests.some((r) => r.method === 'DELETE' && r.path.startsWith('/renders/')),
    ).toBe(false);
  });

  test('producer deletes a render without force; force stays admin-only', async ({ page, api }) => {
    api.principal = {
      agent: 'producer',
      scopes: ['read', 'produce'],
      admin: false,
      series_restricted: false,
    };
    await gotoRoute(page, 'episode');
    const rendersPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Renders（GET /shots/EP07-01/renders）' }),
    });
    const row = rendersPanel.locator('tr', { hasText: 'r_ep07_01' });
    await row.getByRole('button', { name: '刪除' }).click();
    await expect(row.getByRole('button', { name: '確認刪除' })).toBeVisible();
    await expect(row.getByRole('button', { name: 'force 刪除（admin）' })).toHaveCount(0);
    await row.getByRole('button', { name: '確認刪除' }).click();
    await expect(page.getByText(/已刪除 render r_ep07_01（reclaimed 1024 B/)).toBeVisible();
    const del = api.requests.find(
      (r) => r.method === 'DELETE' && r.path === '/renders/r_ep07_01',
    );
    expect(del).toBeTruthy();
    expect(del!.query).toEqual({});
    await expect(rendersPanel.locator('tr', { hasText: 'r_ep07_01' })).toHaveCount(0);
  });
});
