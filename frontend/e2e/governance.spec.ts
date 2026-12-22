import { expect, gotoRoute, statTile, test } from './test';

test.describe('治理與營運（Webhook／每日報表／GPU 租約）', () => {
  test('admin manages webhook subscriptions: create (secret once), test, deliveries, rotate and delete', async ({ page, api }) => {
    await gotoRoute(page, 'settings');
    await page.getByRole('tab', { name: 'Webhooks 訂閱' }).click();

    const panel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Webhook 訂閱管理（GET/POST /webhooks；admin）' }),
    });
    await expect(panel).toBeVisible();
    await expect(panel).toContainText('wh_e2e_1');
    await expect(panel).toContainText('交付通知');
    await expect(panel).toContainText('whsec_…abcd');
    await expect(panel).toContainText('episode.delivered');
    await expect(panel).toContainText('legacy configured=false');

    await panel.getByRole('button', { name: '＋ 新增訂閱' }).click();
    await panel.getByLabel('name（必填）').fill('E2E Webhook');
    await panel
      .getByLabel('url（必填；loopback／私網或 allowlist）')
      .fill('http://127.0.0.1:9922/hook');
    await panel.getByLabel('report.daily').check();
    await panel.getByLabel('description（選填）').fill('e2e hook');
    await panel.getByRole('button', { name: '建立訂閱（POST）' }).click();

    await expect(page.getByText(/已建立 webhook E2E Webhook（wh_e2e_2）/)).toBeVisible();
    const secretBox = panel.locator('.result-box', { hasText: 'secret 只顯示一次' });
    await expect(secretBox).toContainText('whsec_e2e_secret_2');
    await expect(panel.locator('tr', { hasText: 'wh_e2e_2' })).toContainText('whsec_…et_2');

    const create = api.requests.find((r) => r.method === 'POST' && r.path === '/webhooks');
    expect(create).toBeTruthy();
    expect(create!.headers.authorization).toBe('Bearer tela_e2e_admin_token');
    expect(create!.body).toEqual({
      name: 'E2E Webhook',
      url: 'http://127.0.0.1:9922/hook',
      events: ['episode.delivered', 'report.daily'],
      description: 'e2e hook',
      enabled: true,
    });
    expect(
      await page.evaluate(() =>
        Object.values(window.localStorage).some((value) => String(value).includes('whsec_e2e_secret_2')),
      ),
    ).toBe(false);

    await secretBox.getByRole('button', { name: '關閉（不再顯示）' }).click();
    await expect(panel).not.toContainText('whsec_e2e_secret_2');
    await expect(page.locator('body')).not.toContainText('whsec_e2e_secret_2');

    const originalRow = panel.locator('tr', { hasText: 'wh_e2e_1' });
    await originalRow.getByRole('button', { name: '測試送出' }).click();
    await expect(page.getByText(/測試送出 wh_e2e_1：status delivered；delivered=true/)).toBeVisible();
    await expect(panel.locator('.result-box', { hasText: '測試送出結果' })).toContainText('delivered');
    expect(
      api.requests.some((r) => r.method === 'POST' && r.path === '/webhooks/wh_e2e_1/test'),
    ).toBe(true);

    await originalRow.getByRole('button', { name: '投遞紀錄' }).click();
    const deliveriesPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '投遞紀錄（GET /webhooks/wh_e2e_1/deliveries）' }),
    });
    await expect(deliveriesPanel).toContainText('whd_e2e_test_');
    await expect(deliveriesPanel).toContainText('webhook.test');
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/webhooks/wh_e2e_1/deliveries' &&
          r.query.limit === '50',
      ),
    ).toBe(true);

    const newRow = panel.locator('tr', { hasText: 'wh_e2e_2' });
    await newRow.getByRole('button', { name: '編輯' }).click();
    await expect(panel).toContainText('編輯 webhook wh_e2e_2（PATCH /webhooks/{id}）');
    await panel.getByLabel('name（必填）').fill('E2E Webhook v2');
    await panel.getByLabel('rotate_secret（輪換，只回傳一次）').check();
    await panel.getByRole('button', { name: '儲存變更（PATCH）' }).click();
    await expect(page.getByText(/已更新 webhook E2E Webhook v2（wh_e2e_2）/)).toBeVisible();
    const rotatedSecretBox = panel.locator('.result-box', { hasText: 'secret 只顯示一次' });
    await expect(rotatedSecretBox).toContainText('whsec_e2e_secret_');
    await expect(rotatedSecretBox).not.toContainText('whsec_e2e_secret_2');
    const patch = api.requests.find(
      (r) => r.method === 'PATCH' && r.path === '/webhooks/wh_e2e_2',
    );
    expect(patch).toBeTruthy();
    expect(patch!.body).toMatchObject({
      name: 'E2E Webhook v2',
      url: 'http://127.0.0.1:9922/hook',
      events: ['episode.delivered', 'report.daily'],
      description: 'e2e hook',
      enabled: true,
      rotate_secret: true,
    });
    await panel.locator('.result-box', { hasText: 'secret 只顯示一次' }).getByRole('button', {
      name: '關閉（不再顯示）',
    }).click();
    await expect(panel.locator('tr', { hasText: 'wh_e2e_2' })).toContainText('E2E Webhook v2');

    await panel.locator('tr', { hasText: 'wh_e2e_2' }).getByRole('button', { name: '刪除' }).click();
    await panel.locator('tr', { hasText: 'wh_e2e_2' }).getByRole('button', { name: '確認刪除' }).click();
    await expect(page.getByText(/已刪除 webhook 訂閱 E2E Webhook v2（wh_e2e_2）/)).toBeVisible();
    expect(
      api.requests.some((r) => r.method === 'DELETE' && r.path === '/webhooks/wh_e2e_2'),
    ).toBe(true);
    await expect(panel.locator('tr', { hasText: 'wh_e2e_2' })).toHaveCount(0);
  });

  test('daily report shows snapshot/redaction, supports day/refresh queries and admin generate+push', async ({ page, api }) => {
    await gotoRoute(page, 'settings');
    await page.getByRole('tab', { name: '每日報表' }).click();

    const reportPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '每日營運報表（GET /system/reports/daily、POST /system/reports:daily）' }),
    });
    await expect(reportPanel).toBeVisible();
    await expect(statTile(page, '報表日 2026-12-19')).toContainText('revision 0');
    const reportBody = page.locator('section.panel', { has: page.locator('h2.panel-title', { hasText: '報表 dr_20261219' }) });
    await expect(reportBody).toContainText('stored=false');
    await expect(reportBody).toContainText('cached=false');
    await expect(reportBody).toContainText('snapshot（live 快照欄位）');
    await expect(reportBody).toContainText('captured_at');
    await expect(reportBody).toContainText('is_current_day');
    await expect(reportBody).toContainText('redaction（推送版 payload 脫敏）');
    await expect(reportBody).toContainText('redacted_and_truncated');
    await expect(reportBody).toContainText('basename_or_removed');
    await expect(reportBody).toContainText('tela.webhook.daily_report.v1');
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/system/reports/daily'),
    ).toBe(true);

    await reportPanel.getByLabel('day（YYYY-MM-DD，UTC；留空 today）').fill('2026-12-18');
    await reportPanel.getByRole('button', { name: '查詢報表' }).click();
    await expect(statTile(page, '報表日 2026-12-18')).toContainText('revision 0');
    const pastBody = page.locator('section.panel', { has: page.locator('h2.panel-title', { hasText: '報表 dr_20261218' }) });
    await expect(pastBody).toContainText('is_current_day');
    await expect(pastBody).toContainText('false');
    await expect(pastBody).toContainText('過去日期（is_current_day=false）');
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/system/reports/daily' &&
          r.query.day === '2026-12-18',
      ),
    ).toBe(true);

    await reportPanel.getByLabel('day（YYYY-MM-DD，UTC；留空 today）').fill('2026-12-19');
    await reportPanel.getByRole('button', { name: '產生並推送報表（POST /system/reports:daily）' }).click();
    await expect(
      page.getByText(/已產生每日報表 2026-12-19（revision 1，stored=true，trigger api）（未推送）/),
    ).toBeVisible();
    const generatedBody = page.locator('section.panel', { has: page.locator('h2.panel-title', { hasText: '報表 dr_20261219' }) });
    await expect(generatedBody).toContainText('stored=true');
    await expect(generatedBody).toContainText('revision 1');
    await expect(generatedBody).not.toContainText('webhook receipt');
    const generateNoPush = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/system/reports:daily',
    );
    expect(generateNoPush).toBeTruthy();
    expect(generateNoPush!.body).toEqual({ day: '2026-12-19', push: false });

    await reportPanel.getByRole('checkbox', { name: /push=true/ }).check();
    await reportPanel.getByRole('button', { name: '產生並推送報表（POST /system/reports:daily）' }).click();
    await expect(
      page.getByText(/已產生每日報表 2026-12-19（revision 2，stored=true，trigger api），並已推送 report.daily webhook/),
    ).toBeVisible();
    await expect(generatedBody).toContainText('revision 2');
    await expect(generatedBody).toContainText('webhook receipt');
    await expect(generatedBody).toContainText('report.daily');
    await expect(generatedBody).toContainText('delivered=true');
    const generatePush = api.requests.filter(
      (r) => r.method === 'POST' && r.path === '/system/reports:daily',
    );
    expect(generatePush).toHaveLength(2);
    expect(generatePush[1].body).toEqual({ day: '2026-12-19', push: true });

    await reportPanel.getByRole('checkbox', { name: 'refresh=true（跳過快取）' }).check();
    await reportPanel.getByLabel('day（YYYY-MM-DD，UTC；留空 today）').fill('2026-12-19');
    await reportPanel.getByRole('button', { name: '查詢報表' }).click();
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/system/reports/daily' &&
          r.query.day === '2026-12-19' &&
          r.query.refresh === 'true',
      ),
    ).toBe(true);

    await reportPanel.getByLabel('day（YYYY-MM-DD，UTC；留空 today）').fill('bad-day');
    await reportPanel.getByRole('button', { name: '查詢報表' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '讀取每日報表失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 422');
    await expect(errorBlock).toContainText('invalid_day');
  });

  test('non-admin hides webhook management, report generate and GPU lease acquire, and never calls admin endpoints', async ({ page, api }) => {
    api.principal = {
      agent: 'reader',
      scopes: ['read'],
      admin: false,
      series_restricted: false,
    };
    await gotoRoute(page, 'settings');

    await page.getByRole('tab', { name: 'Webhooks 訂閱' }).click();
    await expect(page.getByText(/目前 token 不是 admin：隱藏 Webhook 訂閱管理/)).toBeVisible();
    await expect(page.getByRole('button', { name: '＋ 新增訂閱' })).toHaveCount(0);

    await page.getByRole('tab', { name: '每日報表' }).click();
    await expect(page.getByText(/目前 token 不是 admin：隱藏 POST \/system\/reports:daily/)).toBeVisible();
    await expect(page.getByRole('button', { name: /產生並推送報表/ })).toHaveCount(0);
    await expect(page.locator('section.panel', { has: page.locator('h2.panel-title', { hasText: '報表 dr_20261219' }) })).toContainText('snapshot');

    await page.getByRole('tab', { name: /路徑與磁碟/ }).click();
    const leasePanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'GPU 租約管理' }),
    });
    await expect(leasePanel).toContainText('目前 token 無 produce／train／admin scope');
    await expect(leasePanel.getByRole('button', { name: '＋ 申請租約' })).toHaveCount(0);
    await expect(leasePanel.getByRole('button', { name: '釋放' })).toHaveCount(0);

    expect(api.requests.some((r) => r.path.startsWith('/webhooks'))).toBe(false);
    expect(
      api.requests.some(
        (r) =>
          r.method === 'POST' &&
          (r.path === '/system/reports:daily' ||
            r.path === '/webhooks' ||
            r.path === '/gpu/leases'),
      ),
    ).toBe(false);
  });

  test('admin acquires and releases GPU leases with owner/admin scope rules', async ({ page, api }) => {
    await gotoRoute(page, 'settings');
    const leasePanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'GPU 租約管理' }),
    });
    await expect(leasePanel).toContainText('gl_e2e_1');
    await expect(leasePanel).toContainText('e2e-admin');
    await expect(leasePanel.getByRole('button', { name: '釋放' })).toBeVisible();

    await leasePanel.getByRole('button', { name: '＋ 申請租約' }).click();
    await leasePanel.getByLabel('target（必填）').fill('EP07-99');
    await leasePanel.getByLabel('vram_mb（必填）').fill('8192');
    await leasePanel.getByLabel('ttl_sec（1–3600）').fill('120');
    await leasePanel.getByRole('button', { name: '申請 GPU 租約（POST /gpu/leases）' }).click();

    await expect(page.getByText(/已申請 GPU 租約 gl_e2e_2/)).toBeVisible();
    const acquire = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/gpu/leases',
    );
    expect(acquire).toBeTruthy();
    expect(acquire!.body).toEqual({
      job_type: 'render',
      target: 'EP07-99',
      vram_mb: 8192,
      mode: 'shared',
      preemptible: true,
      ttl_sec: 120,
    });
    const newRow = leasePanel.locator('tr', { hasText: 'gl_e2e_2' });
    await expect(newRow).toContainText('EP07-99');
    await expect(newRow).toContainText('8192 MB');

    await newRow.getByRole('button', { name: '釋放' }).click();
    await newRow.getByRole('button', { name: '確認釋放' }).click();
    await expect(page.getByText(/已釋放 GPU 租約 gl_e2e_2/)).toBeVisible();
    expect(
      api.requests.some((r) => r.method === 'DELETE' && r.path === '/gpu/leases/gl_e2e_2'),
    ).toBe(true);
    await expect(leasePanel.locator('tr', { hasText: 'gl_e2e_2' })).toContainText('已釋放');
  });

  test('producer only sees release for own HTTP lease and cannot choose exclusive mode', async ({ page, api }) => {
    api.principal = {
      agent: 'producer',
      scopes: ['read', 'produce'],
      admin: false,
      series_restricted: false,
    };
    api.leases.leases = [
      {
        id: 'gl_e2e_own',
        job_type: 'render',
        target: 'EP07-01',
        vram_mb: 14336,
        mode: 'shared',
        preemptible: true,
        origin: 'http',
        owner: 'producer',
        state: 'active',
        expired: false,
        lease_expires_at: 1790000600,
        heartbeat_at: 1790000000,
        created_at: 1790000000,
        lease_token_present: true,
      },
      {
        id: 'gl_e2e_other',
        job_type: 'render',
        target: 'EP07-02',
        vram_mb: 8192,
        mode: 'shared',
        preemptible: true,
        origin: 'http',
        owner: 'other-agent',
        state: 'active',
        expired: false,
        lease_expires_at: 1790000600,
        heartbeat_at: 1790000000,
        created_at: 1790000000,
        lease_token_present: true,
      },
    ];
    api.leases.counts = { active: 2, expired: 0, released: 0, other: 0 };
    api.leases.active_count = 2;
    api.leases.total = 2;
    api.leases.count = 2;

    await gotoRoute(page, 'settings');
    const leasePanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'GPU 租約管理' }),
    });
    const ownRow = leasePanel.locator('tr', { hasText: 'gl_e2e_own' });
    const otherRow = leasePanel.locator('tr', { hasText: 'gl_e2e_other' });
    await expect(ownRow.getByRole('button', { name: '釋放' })).toBeVisible();
    await expect(otherRow.getByRole('button', { name: '釋放' })).toHaveCount(0);
    await expect(otherRow).toContainText('非 owner／admin');

    await leasePanel.getByRole('button', { name: '＋ 申請租約' }).click();
    const exclusiveOption = leasePanel.locator('option[value="exclusive"]');
    await expect(exclusiveOption).toHaveJSProperty('disabled', true);
    await leasePanel.getByRole('button', { name: '收合表單' }).click();

    await ownRow.getByRole('button', { name: '釋放' }).click();
    await ownRow.getByRole('button', { name: '確認釋放' }).click();
    await expect(page.getByText(/已釋放 GPU 租約 gl_e2e_own/)).toBeVisible();
  });
});
