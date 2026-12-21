import { expect, gotoRoute, statTile, test } from './test';

test.describe('配音與聲音（Live）', () => {
  test('loads voice cards, consent states, approvals stats and filters', async ({ page, api }) => {
    await gotoRoute(page, 'voice');

    await expect(page.locator('h1.page-title')).toContainText('配音與聲音（Live）');
    await expect(page.getByLabel('集數')).toHaveValue('EP07');
    await expect(statTile(page, '聲音卡').locator('.stat-value')).toHaveText('3');
    await expect(statTile(page, '聲音卡')).toContainText('dubbing 同意有效 1／3');
    await expect(statTile(page, '待審批').locator('.stat-value')).toHaveText('1');
    await expect(statTile(page, '對白策略').locator('.stat-value')).toHaveText('原生優先');
    await expect(statTile(page, '交付 gate').locator('.stat-value')).toHaveText('阻擋 1');
    await expect(statTile(page, '交付 gate')).toContainText('checked 2 · allowed 1');

    await expect(page.locator('.voice-card', { hasText: 'Ollie 聲音卡' })).toContainText('有效');
    await expect(page.locator('.voice-card', { hasText: 'Pinch 聲音卡（缺同意）' })).toContainText('需更新同意');
    await expect(page.locator('.voice-card', { hasText: 'Stella 聲音卡（已撤銷）' })).toContainText(
      'revoked（同意已撤銷）',
    );
    await expect(page.locator('.voice-card', { hasText: 'Stella 聲音卡（已撤銷）' })).toContainText(
      'dubbing 同意',
    );
    await expect(page.locator('.voice-card', { hasText: 'Pinch 聲音卡（缺同意）' })).toContainText(
      'voice_consent_missing',
    );

    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/voices'),
    ).toBe(true);
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/approvals'),
    ).toBe(true);
    expect(
      api.requests.some(
        (r) =>
          r.method === 'GET' &&
          r.path === '/audio/delivery-gate' &&
          r.query.episode_id === 'EP07' &&
          r.query.informative === 'true',
      ),
    ).toBe(true);

    const cardsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '角色聲音卡（GET /voices）' }),
    });
    await cardsPanel.getByLabel('status').selectOption('active');
    await expect(page.locator('.voice-card', { hasText: 'Ollie 聲音卡' })).toBeVisible();
    await expect(page.locator('.voice-card', { hasText: 'Pinch 聲音卡（缺同意）' })).toHaveCount(0);
    expect(
      api.requests.some(
        (r) => r.method === 'GET' && r.path === '/voices' && r.query.status === 'active',
      ),
    ).toBe(true);

    await cardsPanel.getByLabel('status').selectOption('');
    await expect(page.locator('.voice-card')).toHaveCount(3);
    await cardsPanel.getByRole('button', { name: '重新整理' }).click();
    await expect(page.locator('.voice-card')).toHaveCount(3);
  });

  test('loads voice detail, creates a voice card, patches it and updates consent metadata', async ({ page, api }) => {
    await gotoRoute(page, 'voice');
    const cardsPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '角色聲音卡（GET /voices）' }),
    });
    const ollieCard = page.locator('.voice-card', { hasText: 'Ollie 聲音卡' });

    await ollieCard.getByRole('button', { name: '詳細（GET）' }).click();
    await expect(page.locator('.result-box', { hasText: 'GET /voices/voice_1' })).toBeVisible();
    expect(
      api.requests.some((r) => r.method === 'GET' && r.path === '/voices/voice_1'),
    ).toBe(true);

    await cardsPanel.getByRole('button', { name: '＋ 新建聲音卡' }).click();
    await cardsPanel.getByLabel('name（必填）').fill('QA 聲音卡');
    await cardsPanel.getByLabel('role（角色）').fill('qa');
    await cardsPanel.getByLabel('consent_hash（設定後需 scope＋到期日）').fill('consent_hash_qa_123456');
    await cardsPanel.getByLabel('expires_at（consent_hash 設定時必填）').fill('2027-12-31');
    await cardsPanel.getByRole('button', { name: '建立聲音卡（POST /voices）' }).click();

    await expect(page.getByText('已建立聲音卡 voice_new_4（QA 聲音卡）')).toBeVisible();
    const create = api.requests.find((r) => r.method === 'POST' && r.path === '/voices');
    expect(create).toBeTruthy();
    expect(create!.headers['idempotency-key']).toBeTruthy();
    expect(create!.headers.authorization).toBe('Bearer tela_e2e_admin_token');
    expect(create!.body).toMatchObject({
      name: 'QA 聲音卡',
      role: 'qa',
      language: 'en',
      consent_hash: 'consent_hash_qa_123456',
      consent_scope: ['dubbing', 'clone'],
      expires_at: '2027-12-31',
      provider: null,
      metadata: {},
    });

    await cardsPanel.getByRole('button', { name: '收合表單' }).click();
    await page
      .locator('.voice-card', { hasText: 'Ollie 聲音卡' })
      .getByRole('button', { name: '編輯聲音卡' })
      .click();

    const editPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '編輯聲音卡 voice_1' }),
    }).last();
    await expect(editPanel).toBeVisible();
    await editPanel.getByLabel('role').fill('lead');
    await editPanel.getByLabel('tags（逗號分隔）').fill('lead, ollie');
    await editPanel.getByRole('button', { name: '儲存（expected_version 1）' }).click();

    await expect(page.getByText(/已更新聲音卡 voice_1：Ollie 聲音卡（v2/)).toBeVisible();
    const patch = api.requests.find(
      (r) => r.method === 'PATCH' && r.path === '/voices/voice_1',
    );
    expect(patch).toBeTruthy();
    expect(patch!.headers['idempotency-key']).toBeTruthy();
    expect(patch!.body).toMatchObject({
      name: 'Ollie 聲音卡',
      role: 'lead',
      language: 'en',
      tags: ['lead', 'ollie'],
      expected_version: 1,
    });

    await page
      .locator('.voice-card', { hasText: 'Ollie 聲音卡' })
      .getByRole('button', { name: '更新同意' })
      .click();
    const consentPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '更新同意 metadata voice_1' }),
    }).last();
    await expect(consentPanel).toBeVisible();
    await consentPanel.getByLabel('consent_hash（必填；8–256 字元）').fill('consent_hash_new_abcd');
    await consentPanel.getByLabel('purpose（選填）').fill('dubbing season 2');
    await consentPanel.getByLabel('attachment.filename').fill('consent_ollie_signed.pdf');
    await consentPanel.getByRole('button', { name: /更新同意（expected_version 2）/ }).click();

    await expect(page.getByText(/已更新聲音同意 metadata：consent vc_e2e_voice_1/)).toBeVisible();
    await expect(consentPanel.locator('.result-box')).toContainText('同意已更新');
    await expect(consentPanel.locator('.result-box')).toContainText('dubbing season 2');
    await expect(consentPanel.locator('.result-box')).toContainText('voice.consent_updated');
    const consent = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/voices/voice_1/consent',
    );
    expect(consent).toBeTruthy();
    expect(consent!.headers['idempotency-key']).toBeTruthy();
    expect(consent!.body).toMatchObject({
      consent_hash: 'consent_hash_new_abcd',
      consent_scope: ['dubbing', 'clone'],
      purpose: 'dubbing season 2',
      expires_at: '2027-12-31',
      expected_version: 2,
      attachment: expect.objectContaining({ filename: 'consent_ollie_signed.pdf' }),
    });
  });

  test('runs voice design and shows designed state without consent', async ({ page, api }) => {
    await gotoRoute(page, 'voice');
    const designPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '聲音設計（POST /voices:design）' }),
    });
    await designPanel.getByLabel('name（必填）').fill('Pinch 聲音設計');
    await designPanel.getByLabel('description（必填）').fill('活潑、快速、帶點頑皮的兒童英語配角');
    await designPanel.getByRole('button', { name: '聲音設計（POST /voices:design）' }).click();

    await expect(page.getByText(/已建立聲音設計 voice_design_4（designed/)).toBeVisible();
    await expect(designPanel.locator('.result-box')).toContainText('status designed');
    await expect(designPanel.locator('.result-box')).toContainText('fake adapter：fake-voice-design');
    const design = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/voices:design',
    );
    expect(design).toBeTruthy();
    expect(design!.headers['idempotency-key']).toBeTruthy();
    expect(design!.body).toMatchObject({
      name: 'Pinch 聲音設計',
      description: '活潑、快速、帶點頑皮的兒童英語配角',
      language: 'en',
    });
  });

  test('clones a voice into approval, approves/rejects approvals and revokes consent with cascade', async ({ page, api }) => {
    await gotoRoute(page, 'voice');
    const ollieCard = page.locator('.voice-card', { hasText: 'Ollie 聲音卡' });

    await ollieCard.getByRole('button', { name: '克隆（需審批）' }).click();

    await expect(
      page.getByText('已建立克隆審批 apr_clone_3（pending_approval；需 admin 於審批佇列 approve 後才會執行克隆）'),
    ).toBeVisible();
    const clone = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/voices/voice_1/clone',
    );
    expect(clone).toBeTruthy();
    expect(clone!.headers['idempotency-key']).toBeTruthy();

    // Cloning switches to the approvals tab and reloads the queue.
    await expect(page.getByRole('tab', { name: /審批佇列/ })).toHaveAttribute('aria-selected', 'true');
    await expect(page.locator('tr', { hasText: 'apr_clone_3' })).toBeVisible();
    await expect(page.locator('tr', { hasText: 'apr_pending_1' })).toBeVisible();
    await expect(page.locator('tr', { hasText: 'apr_done_1' })).toBeVisible();

    await page.getByLabel('決定原因（approve／reject 共用；選填）').fill('reviewed by e2e');
    await page.locator('tr', { hasText: 'apr_pending_1' }).getByRole('button', { name: 'approve', exact: true }).click();
    await expect(page.getByText(/審批 apr_pending_1 已 approved/)).toBeVisible();
    const approve = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/approvals/apr_pending_1/approve',
    );
    expect(approve).toBeTruthy();
    expect(approve!.headers['idempotency-key']).toBeTruthy();
    expect(approve!.body).toEqual({ reason: 'reviewed by e2e' });

    await page.locator('tr', { hasText: 'apr_done_1' }).getByRole('button', { name: '重新決定（409）' }).click();
    const errorBlock = page.locator('.live-error', { hasText: '操作失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 409');
    await expect(errorBlock).toContainText('already_decided');

    const createPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '建立審批（POST /approvals）' }),
    });
    await createPanel.getByLabel('target（voice／job／skill／dataset id）').fill('skill_e2e_evaluated');
    await createPanel.getByLabel('payload（JSON 物件）').fill('{"note":"e2e"}');
    await createPanel.getByRole('button', { name: '建立審批（POST /approvals）' }).click();
    await expect(page.getByText('已建立審批 apr_new_1（voice_clone → skill_e2e_evaluated；pending）')).toBeVisible();
    const createdApproval = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/approvals',
    );
    expect(createdApproval).toBeTruthy();
    expect(createdApproval!.headers['idempotency-key']).toBeTruthy();
    expect(createdApproval!.body).toEqual({
      type: 'voice_clone',
      target: 'skill_e2e_evaluated',
      payload: { note: 'e2e' },
    });

    await page.getByRole('tab', { name: /聲音卡與同意/ }).click();
    await page.getByLabel(/撤銷原因/).fill('角色合約到期');
    await page
      .locator('.voice-card', { hasText: 'Ollie 聲音卡' })
      .getByRole('button', { name: '撤銷同意（級聯）' })
      .click();

    await expect(page.getByText(/已撤銷 voice_1 同意：dubbing_jobs 1、audio_assets 1、rejected_approvals 1/)).toBeVisible();
    const revoke = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/voices/voice_1/revoke',
    );
    expect(revoke).toBeTruthy();
    expect(revoke!.headers['idempotency-key']).toBeTruthy();
    expect(revoke!.body).toEqual({ reason: '角色合約到期' });
    await expect(page.locator('.result-box', { hasText: '已撤銷 voice_1' })).toContainText(
      'dubbing_jobs 1',
    );
    await expect(page.locator('.voice-card', { hasText: 'Ollie 聲音卡' })).toContainText('revoked');
  });

  test('starts dubbing via both routes, queries/cancels jobs, evaluates strategy and shows lipsync 501', async ({ page, api }) => {
    await gotoRoute(page, 'voice');
    await page.getByRole('tab', { name: /配音工單與對白策略/ }).click();
    await expect(page.locator('h2.panel-title', { hasText: '配音工單（POST /dubbing/jobs、POST /episodes/{ep}/dub）' })).toBeVisible();

    await page.getByLabel('voice_profile').selectOption('voice_1');
    await page.getByRole('button', { name: '建立配音工單（POST /dubbing/jobs）' }).click();

    await expect(page.getByText(/配音工單 dub_e2e_2：succeeded/)).toBeVisible();
    const dubbing = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/dubbing/jobs',
    );
    expect(dubbing).toBeTruthy();
    expect(dubbing!.headers['idempotency-key']).toBeTruthy();
    expect(dubbing!.body).toMatchObject({
      episode_id: 'EP07',
      script_version: 1,
      target_language: 'en',
      voice_map: { ollie: 'voice_1' },
      lip_sync: false,
    });
    expect(dubbing!.body.lines).toEqual([
      expect.objectContaining({ speaker: 'ollie', start_sec: 0.5, end_sec: 2.5, text: 'What color is it?' }),
      expect.objectContaining({ speaker: 'pinch', start_sec: 2.8, end_sec: 4.8, text: "It's yellow!" }),
    ]);
    const jobBox = page.locator('.result-box', { hasText: 'dub_e2e_2' }).first();
    await expect(jobBox).toContainText('fake adapter：fake-qwen3-tts');
    await expect(jobBox).toContainText('output asset dub_e2e_asset');
    await expect(jobBox).toContainText('What color is it?');

    await page.getByRole('button', { name: '用集數路徑（POST /episodes/{ep}/dub）' }).click();
    await expect(page.getByText(/配音工單 dub_e2e_3：succeeded/)).toBeVisible();
    const dubEpisode = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/episodes/EP07/dub',
    );
    expect(dubEpisode).toBeTruthy();
    expect(dubEpisode!.headers['idempotency-key']).toBeTruthy();
    expect(dubEpisode!.body).toMatchObject({
      script_version: 1,
      target_language: 'en',
      voice_map: { ollie: 'voice_1' },
    });
    expect(dubEpisode!.body.episode_id).toBeUndefined();

    const queryPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '查詢與取消配音工單' }),
    });
    await queryPanel.getByLabel('dubbing job id').fill('dub_e2e_running');
    await queryPanel.getByRole('button', { name: '查詢工單' }).click();
    await expect(page.getByText('已載入配音工單 dub_e2e_running（running）')).toBeVisible();

    await queryPanel.getByRole('button', { name: '取消工單' }).click();
    await expect(page.getByText('已取消配音工單 dub_e2e_running（status cancelled）')).toBeVisible();
    const cancel = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/dubbing/jobs/dub_e2e_running/cancel',
    );
    expect(cancel).toBeTruthy();
    expect(cancel!.headers['idempotency-key']).toBeTruthy();
    expect(cancel!.body).toMatchObject({ expected_version: 1, reason: '取消（live UI）' });

    const strategyPanel = page.locator('section.panel', {
      has: page.locator('h2.panel-title', { hasText: '對白策略（POST /audio/dialogue-strategy）' }),
    });
    await strategyPanel.getByLabel('retries（0..100）').fill('2');
    await strategyPanel.getByLabel(/whisper_issues/).check();
    await strategyPanel.getByRole('button', { name: '評估對白策略' }).click();

    await expect(page.getByText('對白策略：replace_with_tts_or_external_dub')).toBeVisible();
    await expect(strategyPanel.locator('.result-box')).toContainText('should_replace=true');
    await expect(strategyPanel.locator('.result-box')).toContainText('--audio generate');
    const strategy = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/audio/dialogue-strategy',
    );
    expect(strategy).toBeTruthy();
    expect(strategy!.body).toMatchObject({
      episode_id: 'EP07',
      audio_policy: null,
      retries: 2,
      whisper_issues: ['dialogue_check_failed'],
    });

    await page.getByRole('button', { name: '呼叫 POST /audio/lipsync（預期 501）' }).click();
    const lipsyncError = page.locator('.live-error', { hasText: '操作失敗' });
    await expect(lipsyncError).toBeVisible();
    await expect(lipsyncError).toContainText('HTTP 501');
    await expect(lipsyncError).toContainText('lipsync_planned');
    expect(
      api.requests.some((r) => r.method === 'POST' && r.path === '/audio/lipsync'),
    ).toBe(true);
  });

  test('shows voice list error and recovers on retry', async ({ page, api }) => {
    api.failUntilCleared('GET', '/voices', 500, {
      code: 'internal_error',
      message: 'voice store unavailable',
    });

    await gotoRoute(page, 'voice');
    const errorBlock = page.locator('.live-error', { hasText: '讀取聲音卡失敗' });
    await expect(errorBlock).toBeVisible();
    await expect(errorBlock).toContainText('HTTP 500');
    await expect(errorBlock).toContainText('voice store unavailable');

    api.clearFailures();
    await errorBlock.getByRole('button', { name: '重新整理' }).click();
    await expect(page.locator('.voice-card', { hasText: 'Ollie 聲音卡' })).toBeVisible();
    await expect(errorBlock).toHaveCount(0);
  });
});
