import { expect, gotoRoute, statTile, test } from './test';

test.describe('訓練 Skill 工坊（Live）', () => {
  test('loads datasets, adds items, snapshots, loads manifest and creates a dataset', async ({ page, api }) => {
    await gotoRoute(page, 'training');

    await expect(page.locator('h1.page-title')).toContainText('訓練 Skill 工坊（Live）');
    await expect(statTile(page, '資料集').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '資料集')).toContainText('已凍結 1 · 草稿 1');
    await expect(statTile(page, '訓練 job').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '訓練 job')).toContainText('最近 trj_e2e_done：succeeded');
    await expect(statTile(page, 'Skill 版本').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, 'Skill 版本')).toContainText('promoted 1 · retired 0');
    await expect(statTile(page, '待審批').locator('.stat-value')).toHaveText('1');

    const datasetsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '訓練資料集（GET/POST /training/datasets）' }),
    });
    await expect(datasetsPanel).toContainText('ds_e2e_draft');
    await expect(datasetsPanel).toContainText('ds_e2e_frozen');
    await expect(datasetsPanel.locator('tr', { hasText: 'ds_e2e_frozen' })).toContainText('frozen');

    await datasetsPanel.locator('tr', { hasText: 'ds_e2e_draft' }).getByRole('button', { name: '檢視' }).click();

    const detailPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '資料集 ds_e2e_draft' }),
    });
    await expect(detailPanel).toBeVisible();
    await expect(detailPanel).toContainText('render:r_ep07_01');
    await expect(detailPanel).toContainText('review rv_pending_1');
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/training/datasets/ds_e2e_draft',
      ),
    ).toBe(true);

    await detailPanel.getByLabel('source_id').fill('r_ep07_02');
    await detailPanel.getByLabel('source_review_id（選填）').fill('rv_decided_1');
    await detailPanel.getByLabel('tags（逗號分隔）').fill('ollie, new');
    await detailPanel.getByLabel('caption（選填）').fill('3dsrx, Ollie on the beach');
    await detailPanel.getByRole('button', { name: '加入 item' }).click();

    await expect(page.getByText(/已加入 dataset item dsi_ds_e2e_draft_2（render:r_ep07_02；split train）/)).toBeVisible();
    const addItem = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/datasets/ds_e2e_draft/items',
    );
    expect(addItem).toBeTruthy();
    expect(addItem!.headers['idempotency-key']).toBeTruthy();
    expect(addItem!.body).toEqual({
      source_type: 'render',
      source_id: 'r_ep07_02',
      source_review_id: 'rv_decided_1',
      split: null,
      negative: false,
      caption: '3dsrx, Ollie on the beach',
      tags: ['ollie', 'new'],
      path: null,
    });
    await expect(detailPanel).toContainText('render:r_ep07_02');

    await detailPanel.getByRole('button', { name: '建立快照（expected_version v2）' }).click();
    await expect(page.getByText(/已建立不可變快照 ds_e2e_draft：manifest/)).toBeVisible();
    const snapshot = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/datasets/ds_e2e_draft/snapshot',
    );
    expect(snapshot).toBeTruthy();
    expect(snapshot!.headers['idempotency-key']).toBeTruthy();
    expect(snapshot!.body).toEqual({ expected_version: 2, note: null });
    await expect(detailPanel).toContainText('frozen');
    await expect(detailPanel.getByRole('button', { name: /建立快照/ })).toHaveCount(0);

    await detailPanel.getByRole('button', { name: '載入 manifest' }).click();
    await expect(page.getByText('已載入 manifest（dataset 需已 frozen）')).toBeVisible();
    await expect(detailPanel.locator('details', { hasText: 'manifest 內容（ds_e2e_draft）' })).toContainText(
      'manifest_hash',
    );
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/training/datasets/ds_e2e_draft/manifest',
      ),
    ).toBe(true);

    await datasetsPanel.getByRole('button', { name: '＋ 新資料集' }).click();
    await datasetsPanel.getByLabel('name（必填）').fill('E2E 新資料集');
    await datasetsPanel.getByLabel('description').fill('建立於 E2E');
    await datasetsPanel.getByRole('button', { name: '建立資料集（POST /training/datasets）' }).click();

    await expect(page.getByText('已建立資料集 ds_e2e_3（E2E 新資料集；kind style）')).toBeVisible();
    const createDataset = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/datasets',
    );
    expect(createDataset).toBeTruthy();
    expect(createDataset!.headers['idempotency-key']).toBeTruthy();
    expect(createDataset!.body).toEqual({
      name: 'E2E 新資料集',
      series_id: null,
      kind: 'style',
      description: '建立於 E2E',
      license: 'internal-approved',
    });
    const newDetailPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '資料集 ds_e2e_3' }),
    });
    await expect(newDetailPanel).toContainText('資料集尚無 items');

    await newDetailPanel.getByRole('button', { name: '建立快照（expected_version v1）' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '操作失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('dataset_empty');
    await expect(errorBlock).toContainText('資料集沒有 items');
  });

  test('inspects training job, loads checkpoints, evaluates, creates a job and retries a failed job', async ({ page, api }) => {
    await gotoRoute(page, 'training');
    await page.getByRole('tab', { name: /訓練 job／checkpoint／eval/ }).click();

    const jobsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '訓練 job 佇列（GET/POST /training/jobs）' }),
    });
    await expect(jobsPanel).toContainText('trj_e2e_done');
    await expect(jobsPanel).toContainText('trj_e2e_failed');
    await expect(jobsPanel.locator('tr', { hasText: 'trj_e2e_done' })).toContainText(
      'fake adapter：fake-trainer 0.1.0-fake',
    );
    await expect(jobsPanel.locator('tr', { hasText: 'trj_e2e_failed' })).toContainText('failed');

    await jobsPanel.locator('tr', { hasText: 'trj_e2e_done' }).getByRole('button', { name: '檢視' }).click();

    const jobPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '訓練 job trj_e2e_done' }),
    });
    await expect(jobPanel).toBeVisible();
    await expect(jobPanel).toContainText('result.simulated=true');
    await expect(jobPanel).toContainText('fake adapter：fake-trainer 0.1.0-fake');
    await expect(jobPanel).toContainText('env_lock／config／metrics／result／artifact JSON');
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/training/jobs/trj_e2e_done'),
    ).toBe(true);

    await jobPanel.getByRole('button', { name: '載入 checkpoints' }).click();
    await expect(jobPanel).toContainText('ckpt_trj_e2e_done_1');
    await expect(jobPanel.locator('tr', { hasText: 'ckpt_trj_e2e_done_1' })).toContainText('placeholder');
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/training/jobs/trj_e2e_done/checkpoints',
      ),
    ).toBe(true);

    const evalPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '留出集評估（POST /training/jobs/{id}/eval）' }),
    });
    await evalPanel.getByLabel('seed').fill('999');
    await evalPanel.getByRole('button', { name: '執行留出集評估' }).click();

    await expect(page.getByText(/留出集評估 pass：thresholds_met=true/)).toBeVisible();
    const evalBox = evalPanel.locator('.result-box');
    await expect(evalBox).toContainText('verdict pass');
    await expect(evalBox).toContainText('thresholds_met=true');
    await expect(evalBox).toContainText('samples 12');
    await expect(evalBox).toContainText('fake adapter：fake-independent-evaluator 0.1.0-fake');
    await expect(evalBox).toContainText('self_evaluated=false');
    await expect(evalBox).toContainText('A/B 盲審 required（未完成）');
    const evalReq = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/jobs/trj_e2e_done/eval',
    );
    expect(evalReq).toBeTruthy();
    expect(evalReq!.headers['idempotency-key']).toBeTruthy();
    expect(evalReq!.body).toMatchObject({
      eval_set: null,
      seed: 999,
      skill_id: null,
      baseline_metrics: null,
      reviewer: 'owner（盲審）',
      blind_review: true,
    });

    await jobsPanel.getByRole('button', { name: '＋ 建立訓練 job' }).click();
    await expect(jobsPanel.getByLabel('dataset_id（需 frozen）')).toHaveValue('ds_e2e_frozen');
    await jobsPanel.getByRole('button', { name: '建立訓練 job（POST /training/jobs）' }).click();

    await expect(page.getByText(/已建立訓練 job trj_e2e_3：succeeded/)).toBeVisible();
    const createJob = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/jobs',
    );
    expect(createJob).toBeTruthy();
    expect(createJob!.headers['idempotency-key']).toBeTruthy();
    expect(createJob!.body).toMatchObject({
      dataset_id: 'ds_e2e_frozen',
      skill_type: 'style',
      skill_name: 'skill-ollie-style',
      base_model: 'qwen-image-2.1',
      base_checkpoint: null,
      trainer_adapter: 'fake-trainer',
      priority: 0,
      gpu: { vram_mb: 80000, mode: 'exclusive', preemptible: false },
      approval_request_id: null,
      require_approval: false,
      auto_start: true,
    });
    expect(createJob!.body.config).toMatchObject({
      rank: 8,
      alpha: 16,
      steps: 20,
      lr: 0.0001,
      batch: 1,
      epochs: 1,
      seed: 12345,
    });

    await jobsPanel.locator('tr', { hasText: 'trj_e2e_failed' }).getByRole('button', { name: '檢視' }).click();
    const failedPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '訓練 job trj_e2e_failed' }),
    });
    await expect(failedPanel).toContainText('CUDA out of memory');
    await failedPanel.getByRole('button', { name: /重試（retry，從 checkpoint／config）/ }).click();

    await expect(page.getByText(/已重試訓練 job trj_e2e_failed（status succeeded；retry_count 1）/)).toBeVisible();
    const retry = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/jobs/trj_e2e_failed/retry',
    );
    expect(retry).toBeTruthy();
    expect(retry!.headers['idempotency-key']).toBeTruthy();
    expect(retry!.body).toEqual({ expected_version: 1, auto_start: true });
  });

  test('patches skill metadata, promotes, bakes, exports and retires a skill', async ({ page, api }) => {
    await gotoRoute(page, 'training');
    await page.getByRole('tab', { name: /Skill 版本與 promote/ }).click();

    const skillsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Skill 版本（GET/POST /training/skills）' }),
    });
    await expect(skillsPanel).toContainText('skill_e2e_evaluated');
    await expect(skillsPanel).toContainText('skill_e2e_promoted');
    await expect(skillsPanel.locator('tr', { hasText: 'skill_e2e_evaluated' })).toContainText('evaluated');
    await expect(skillsPanel.locator('tr', { hasText: 'skill_e2e_promoted' })).toContainText('promoted');

    await skillsPanel
      .locator('tr', { hasText: 'skill_e2e_evaluated' })
      .getByRole('button', { name: '檢視' })
      .click();
    const skillPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: /^Skill skill_e2e_evaluated/ }),
    }).first();
    await expect(skillPanel).toBeVisible();
    await expect(skillPanel).toContainText('trigger_word 3dsrx_ollie');
    await expect(skillPanel).toContainText('kind / base');
    await expect(skillPanel).toContainText('last_eval');
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/training/skills/skill_e2e_evaluated'),
    ).toBe(true);

    await skillPanel.getByRole('button', { name: '編輯 metadata' }).click();
    await skillPanel.getByLabel(/trigger_word（衝突回 409 trigger_word_conflict）/).fill('3dsrx_ollie_v2');
    await skillPanel.getByLabel('tags（逗號分隔，≤30 個、每個 ≤60 字元）').fill('style, e2e');
    await skillPanel.getByLabel('notes').fill('e2e metadata update');
    await skillPanel.getByRole('button', { name: '儲存 metadata（expected_version 1）' }).click();

    await expect(page.getByText(/已更新 Skill metadata skill-ollie-style v0.3.0（v2/)).toBeVisible();
    const patch = api.requests.find(
      (r) => r.method === 'PATCH' && r.path === '/training/skills/skill_e2e_evaluated',
    );
    expect(patch).toBeTruthy();
    expect(patch!.headers['idempotency-key']).toBeTruthy();
    expect(patch!.body).toMatchObject({
      trigger_word: '3dsrx_ollie_v2',
      recommended_strength: 0.8,
      tags: ['style', 'e2e'],
      notes: 'e2e metadata update',
      expected_version: 1,
    });
    await expect(skillPanel).toContainText('v2');

    await skillPanel.getByRole('button', { name: '編輯 metadata' }).click();
    await skillPanel.getByLabel(/trigger_word（衝突回 409 trigger_word_conflict）/).fill('3dsrx');
    await skillPanel.getByRole('button', { name: '儲存 metadata（expected_version 2）' }).click();
    const conflictError = page.locator('.live-error', { hasText: '操作失敗' });
    await expect(conflictError).toBeVisible();
    await expect(conflictError).toContainText('HTTP 409');
    await expect(conflictError).toContainText('trigger_word_conflict');

    await skillPanel.getByRole('button', { name: /^promote（POST/ }).click();
    await expect(
      page.getByText('已 promote skill-ollie-style v0.3.0（approval admin bypass；promoted_by e2e-admin）'),
    ).toBeVisible();
    const promote = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/skills/skill_e2e_evaluated/promote',
    );
    expect(promote).toBeTruthy();
    expect(promote!.headers['idempotency-key']).toBeTruthy();
    expect(promote!.body).toMatchObject({
      expected_version: 2,
      approval_request_id: null,
      reason: null,
    });
    await expect(skillPanel).toContainText('promoted');
    await expect(skillPanel.getByRole('button', { name: '已 promote' })).toBeDisabled();

    await skillPanel.getByLabel('quant').selectOption('int8');
    await skillPanel.getByLabel('base_checkpoint（選填）').fill('h3-int4-fast8');
    await skillPanel.getByRole('button', { name: /bake（quantize --lora）/ }).click();
    await expect(page.locator('.notice-bar', { hasText: '已烘焙 int8：' })).toBeVisible();
    const bake = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/skills/skill_e2e_evaluated/bake',
    );
    expect(bake).toBeTruthy();
    expect(bake!.headers['idempotency-key']).toBeTruthy();
    expect(bake!.body).toMatchObject({
      expected_version: 3,
      base_checkpoint: 'h3-int4-fast8',
      quant: 'int8',
    });
    await expect(skillPanel.locator('.result-box', { hasText: 'placeholder=true' })).toContainText(
      'tela quantize --lora',
    );

    await skillPanel
      .getByLabel('export approval_request_id（external_export／training_export）')
      .fill('apr_done_1');
    await skillPanel.getByRole('button', { name: /export 外部訓練包/ }).click();
    await expect(page.getByText(/已產生外匯出包 exp_e2e_skill_e2e_evaluated/)).toBeVisible();
    const exportReq = api.requests.find(
      (r) =>
        r.method === 'GET' &&
        r.path === '/training/skills/skill_e2e_evaluated/export' &&
        r.query.approval_request_id === 'apr_done_1',
    );
    expect(exportReq).toBeTruthy();
    await expect(skillPanel.locator('.result-box', { hasText: 'contains_secrets=false' })).toContainText(
      'approved=true',
    );

    await skillPanel.getByLabel('retire reason（選填）').fill('superseded by e2e');
    await skillPanel.getByRole('button', { name: 'retire', exact: true }).click();
    await expect(page.getByText('已退役 skill-ollie-style v0.3.0（舊版保留可回溯）')).toBeVisible();
    const retire = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/skills/skill_e2e_evaluated/retire',
    );
    expect(retire).toBeTruthy();
    expect(retire!.headers['idempotency-key']).toBeTruthy();
    expect(retire!.body).toMatchObject({
      expected_version: 3,
      reason: 'superseded by e2e',
    });
  });

  test('creates a skill and surfaces 409 trigger_word_conflict', async ({ page, api }) => {
    await gotoRoute(page, 'training');
    await page.getByRole('tab', { name: /Skill 版本與 promote/ }).click();
    const skillsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: 'Skill 版本（GET/POST /training/skills）' }),
    });

    await skillsPanel.getByRole('button', { name: '＋ 建立 Skill' }).click();
    await skillsPanel.getByLabel('name（必填）').fill('e2e-new-skill');
    await skillsPanel.getByLabel('semver（x.y.z）').fill('0.5.0');
    await skillsPanel.getByLabel('trigger_word（不可與既有衝突）').fill('3dsrx_e2e');
    await skillsPanel.getByRole('button', { name: '建立 Skill（POST /training/skills）' }).click();

    await expect(page.getByText('已建立 skill skill_e2e_3 e2e-new-skill v0.5.0（status evaluated）')).toBeVisible();
    const create = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/training/skills',
    );
    expect(create).toBeTruthy();
    expect(create!.headers['idempotency-key']).toBeTruthy();
    expect(create!.body).toMatchObject({
      name: 'e2e-new-skill',
      kind: 'lora',
      semver: '0.5.0',
      trigger_word: '3dsrx_e2e',
      recommended_strength: 0.8,
      status: 'evaluated',
      eval_id: null,
    });
    const detailPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: /^Skill skill_e2e_3/ }),
    }).first();
    await expect(detailPanel).toContainText('e2e-new-skill');
    await expect(detailPanel).toContainText('3dsrx_e2e');

    await skillsPanel.getByRole('button', { name: '＋ 建立 Skill' }).click();
    await skillsPanel.getByLabel('name（必填）').fill('conflict-skill');
    await skillsPanel.getByLabel('semver（x.y.z）').fill('0.6.0');
    await skillsPanel.getByLabel('trigger_word（不可與既有衝突）').fill('3dsrx');
    await skillsPanel.getByRole('button', { name: '建立 Skill（POST /training/skills）' }).click();

    const errorBlock = page.locator('.live-error', { hasText: '操作失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('trigger_word_conflict');
  });

  test('shows dataset load error and recovers on retry', async ({ page, api }) => {
    api.failUntilCleared('GET', '/training/datasets', 500, {
      code: 'internal_error',
      message: 'dataset store unavailable',
    });

    await gotoRoute(page, 'training');
    const errorBlock = page.locator('.live-error', { hasText: '讀取資料集失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 500');
    await expect(errorBlock).toContainText('dataset store unavailable');

    api.clearFailures();
    await errorBlock.getByRole('button', { name: '重新整理' }).click();
    await expect(page.locator('tr', { hasText: 'ds_e2e_draft' })).toBeVisible();
    await expect(errorBlock).toHaveCount(0);
  });
});
