import { expect, gotoRoute, test } from './test';

test.describe('A/B 盲審（Training）', () => {
  test('organizer creates a session, views mapping/votes, aggregates and closes it', async ({ page, api }) => {
    await gotoRoute(page, 'training');
    await page.getByRole('tab', { name: 'A/B 盲審' }).click();

    const organizerPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Organizer：盲審 session' }),
    });
    await expect(organizerPanel).toBeVisible();
    await expect(page.getByText(/持有 train／admin scope 的 token 不可投票/)).toBeVisible();

    await organizerPanel.getByLabel('session_id').fill('brs_e2e_seed');
    await organizerPanel.getByRole('button', { name: /載入 session/ }).click();
    const sessionPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '盲審 session brs_e2e_seed（organizer view）' }),
    });
    await expect(sessionPanel).toBeVisible();
    await expect(sessionPanel).toContainText('pair_001');
    await expect(sessionPanel).toContainText('A 是 candidate');
    await expect(sessionPanel).toContainText('A 是 base');
    await expect(sessionPanel).toContainText('bri_e2e_1');
    await expect(sessionPanel).toContainText('reviewer-1');
    await expect(sessionPanel).toContainText('organizer view contains the secret A/B mapping');
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/training/blind-reviews/brs_e2e_seed',
      ),
    ).toBe(true);

    await sessionPanel.getByRole('button', { name: '計算 aggregate' }).click();
    const aggregateBox = sessionPanel.locator('.result-box', { hasText: 'aggregate' }).first();
    await expect(aggregateBox).toContainText('conclusion：candidate');
    await expect(aggregateBox).toContainText('1 / 0 / 0');
    await expect(aggregateBox).toContainText('pair_001');
    await expect(aggregateBox).toContainText('by_reviewer');
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/training/blind-reviews/brs_e2e_seed/aggregate' &&
          r.query.include_unblinded === undefined,
      ),
    ).toBe(true);

    await sessionPanel.getByLabel('include_unblinded').check();
    await sessionPanel.getByRole('button', { name: '計算 aggregate' }).click();
    await expect
      .poll(() =>
        api.requests.some(
          (r) =>
            r.method === 'GET' &&
            r.path === '/training/blind-reviews/brs_e2e_seed/aggregate' &&
            r.query.include_unblinded === 'true',
        ),
      )
      .toBe(true);

    await organizerPanel.getByRole('button', { name: '＋ 建立盲審 session' }).click();
    await organizerPanel.getByLabel('title（必填）').fill('E2E 盲審');
    await organizerPanel.getByLabel('job_id（選填）').fill('trj_e2e_done');
    await organizerPanel
      .getByLabel(/pairs（每行：base_image \| candidate_image \| prompt/)
      .fill(
        'library/blind/base_1.png | library/blind/cand_1.png | Ollie 在沙灘\nlibrary/blind/base_2.png | library/blind/cand_2.png',
      );
    await organizerPanel
      .getByRole('button', { name: '建立 session（POST /training/blind-reviews）' })
      .click();

    await expect(page.getByText(/已建立盲審 session brs_e2e_2（2 對/)).toBeVisible();
    const create = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/blind-reviews',
    );
    expect(create).toBeTruthy();
    expect(create!.headers['idempotency-key']).toBeTruthy();
    expect(create!.body).toMatchObject({
      title: 'E2E 盲審',
      job_id: 'trj_e2e_done',
      skill_id: null,
      series_id: 'ollie',
    });
    expect(create!.body.pairs).toEqual([
      {
        id: 'pair_001',
        prompt: 'Ollie 在沙灘',
        base_image: 'library/blind/base_1.png',
        candidate_image: 'library/blind/cand_1.png',
      },
      {
        id: 'pair_002',
        prompt: '',
        base_image: 'library/blind/base_2.png',
        candidate_image: 'library/blind/cand_2.png',
      },
    ]);

    const newSessionPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '盲審 session brs_e2e_2（organizer view）' }),
    });
    await expect(newSessionPanel).toBeVisible();
    await expect(newSessionPanel).toContainText('pair_002');
    await expect(newSessionPanel).toContainText('E2E 盲審');

    await newSessionPanel.getByRole('button', { name: '關閉 session（close）' }).click();
    await newSessionPanel.getByRole('button', { name: '確認關閉' }).click();
    await expect(page.getByText(/已關閉盲審 session brs_e2e_2/)).toBeVisible();
    const close = api.requests.find(
      (r) =>
        r.method === 'POST' && r.path === '/training/blind-reviews/brs_e2e_2/close',
    );
    expect(close).toBeTruthy();
    expect(close!.headers['idempotency-key']).toBeTruthy();
    await expect(newSessionPanel).toContainText('closed');
  });

  test('reviewer fetches opaque A/B images, votes twice and completes the session', async ({ page, api }) => {
    api.principal = {
      agent: 'reviewer-e2e',
      scopes: ['read', 'review'],
      admin: false,
      series_restricted: false,
    };
    await gotoRoute(page, 'training');
    await page.getByRole('tab', { name: 'A/B 盲審' }).click();

    await expect(page.getByText(/Reviewer 模式（僅 review scope）/)).toBeVisible();
    await expect(page.locator('h2.panel-title', { hasText: 'Organizer：盲審 session' })).toHaveCount(0);

    const reviewerPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Reviewer：A/B 盲審' }),
    });
    await reviewerPanel.getByLabel('session_id').fill('brs_e2e_seed');
    await reviewerPanel.getByRole('button', { name: '取得下一題（POST next）' }).click();

    const resultBox = reviewerPanel.locator('.result-box').first();
    await expect(resultBox).toContainText('第 1 題');
    await expect(resultBox).toContainText('progress 0/2（剩餘 2）');
    await expect(resultBox).toContainText('Ollie 在沙灘');
    const imgA = resultBox.getByAltText('盲審圖 A');
    const imgB = resultBox.getByAltText('盲審圖 B');
    await expect(imgA).toBeVisible();
    await expect(imgB).toBeVisible();
    await expect(imgA).toHaveAttribute('src', /^blob:/);
    await expect(imgB).toHaveAttribute('src', /^blob:/);
    await expect
      .poll(() =>
        api.requests.some(
          (r) =>
            r.method === 'GET' &&
            r.path === '/training/blind-reviews/brs_e2e_seed/items/bri_e2e_1/image/a',
        ),
      )
      .toBe(true);
    const imageRequest = api.requests.find(
      (r) =>
        r.method === 'GET' &&
        r.path === '/training/blind-reviews/brs_e2e_seed/items/bri_e2e_1/image/b',
    );
    expect(imageRequest).toBeTruthy();
    expect(imageRequest!.headers.authorization).toBe('Bearer tela_e2e_admin_token');
    await expect(resultBox).not.toContainText('base_image');
    await expect(resultBox).not.toContainText('a_is_candidate');

    await resultBox.getByRole('button', { name: 'A 較好' }).click();
    await expect(page.getByText(/已記錄 vote=a（updated=false；answered 1\/2，剩餘 1）/)).toBeVisible();
    await expect(resultBox).toContainText('此題已記錄；請按上方「取得下一題」');
    const firstVote = api.requests.filter(
      (r) => r.method === 'POST' && r.path === '/training/blind-reviews/brs_e2e_seed/votes',
    );
    expect(firstVote).toHaveLength(1);
    expect(firstVote[0].headers['idempotency-key']).toBeTruthy();
    expect(firstVote[0].body).toEqual({ item_id: 'bri_e2e_1', vote: 'a' });

    await reviewerPanel.getByRole('button', { name: '取得下一題（POST next）' }).click();
    await expect(resultBox).toContainText('第 2 題');
    await expect(resultBox).toContainText('progress 1/2（剩餘 1）');
    await expect(resultBox).toContainText('Pinch 在海邊');
    await expect(imgA).toHaveAttribute('src', /^blob:/);
    await expect(resultBox.getByRole('button', { name: 'B 較好' })).toBeEnabled();
    await resultBox.getByRole('button', { name: 'B 較好' }).click();
    await expect(page.getByText(/已記錄 vote=b（updated=false；answered 2\/2，剩餘 0）/)).toBeVisible();
    const allVotes = api.requests.filter(
      (r) => r.method === 'POST' && r.path === '/training/blind-reviews/brs_e2e_seed/votes',
    );
    expect(allVotes).toHaveLength(2);
    expect(allVotes[1].body).toEqual({ item_id: 'bri_e2e_2', vote: 'b' });

    await reviewerPanel.getByRole('button', { name: '取得下一題（POST next）' }).click();
    await expect(page.getByText(/取得第 2 題/)).toHaveCount(0);
    await expect(resultBox).toContainText('全部題目已投完（done=true）');
    await expect(page.getByText(/已無未投票題目/)).toBeVisible();
    expect(
      api.requests.filter(
        (r) => r.method === 'POST' && r.path === '/training/blind-reviews/brs_e2e_seed/next',
      ),
    ).toHaveLength(3);
  });

  test('reviewer sees blind_review_closed when voting a closed session', async ({ page, api }) => {
    api.principal = {
      agent: 'reviewer-e2e',
      scopes: ['read', 'review'],
      admin: false,
      series_restricted: false,
    };
    api.blindReviews.brs_e2e_seed.status = 'closed';
    await gotoRoute(page, 'training');
    await page.getByRole('tab', { name: 'A/B 盲審' }).click();
    const reviewerPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Reviewer：A/B 盲審' }),
    });
    await reviewerPanel.getByLabel('session_id').fill('brs_e2e_seed');
    await reviewerPanel.getByRole('button', { name: '取得下一題（POST next）' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '取得下一題失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('blind_review_closed');
    await expect(errorBlock).toContainText('session 已關閉');
  });

  test('minimal review-only token degrades to unknown permissions when /system/principal is 403 and can still vote', async ({ page, api }) => {
    api.principal = {
      agent: 'reviewer-min',
      scopes: ['review'],
      admin: false,
      series_restricted: false,
    };
    await gotoRoute(page, 'training');
    await page.getByRole('tab', { name: 'A/B 盲審' }).click();

    await expect(page.getByText(/無法讀取 GET \/system\/principal（HTTP 403/)).toBeVisible();
    await expect(page.getByText(/Reviewer 介面（權限未知/)).toBeVisible();
    await expect(page.getByText(/Organizer 介面（權限未知/)).toBeVisible();
    await expect(page.locator('.live-error', { hasText: '讀取 token 權限失敗' })).toHaveCount(0);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/system/principal'),
    ).toBe(true);

    const reviewerPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Reviewer：A/B 盲審' }),
    });
    await reviewerPanel.getByLabel('session_id').fill('brs_e2e_seed');
    await reviewerPanel.getByRole('button', { name: '取得下一題（POST next）' }).click();
    const resultBox = reviewerPanel.locator('.result-box').first();
    await expect(resultBox).toContainText('第 1 題');
    const imgA = resultBox.getByAltText('盲審圖 A');
    await expect(imgA).toBeVisible();
    await expect(imgA).toHaveAttribute('src', /^blob:/);
    await expect
      .poll(() =>
        api.requests.some(
          (r) =>
            r.method === 'GET' &&
            r.path === '/training/blind-reviews/brs_e2e_seed/items/bri_e2e_1/image/a',
        ),
      )
      .toBe(true);
    await expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/training/blind-reviews/brs_e2e_seed',
      ),
    ).toBe(false);

    await resultBox.getByRole('button', { name: 'A 較好' }).click();
    await expect(page.getByText(/已記錄 vote=a（updated=false；answered 1\/2，剩餘 1）/)).toBeVisible();
    expect(
      api.requests.some(
        (r) => r.method === 'POST' && r.path === '/training/blind-reviews/brs_e2e_seed/votes',
      ),
    ).toBe(true);
  });
});
