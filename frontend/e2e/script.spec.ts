import { expect, gotoRoute, statTile, test } from './test';

test.describe('劇本與分鏡（Live）', () => {
  test('loads storyboard beats for the selected episode', async ({ page }) => {
    await gotoRoute(page, 'script');

    await expect(page.locator('h1.page-title')).toContainText('劇本與分鏡（Live）');
    await expect(page.locator('h2.panel-title', { hasText: '分鏡表 · EP07（v4）' })).toBeVisible();

    const content = page.locator('.content');
    await expect(content).toContainText('EP07-01');
    await expect(content).toContainText('Ollie 指著黃色貝殼，鏡頭緩慢推近');
    await expect(content).toContainText('What color is it?');
    await expect(content).toContainText('說話者：ollie');
    await expect(content).toContainText("It's yellow!");
    await expect(content).toContainText('是黃色的！');

    await expect(statTile(page, '劇本版本').locator('.stat-value')).toHaveText('v4');
    await expect(statTile(page, '目標句').locator('.stat-value')).toHaveText('2');
    await expect(statTile(page, '規則校驗').locator('.stat-value')).toHaveText('通過');
  });

  test('validates script, shows problems and saves edited JSON with expected_version', async ({ page, api }) => {
    await gotoRoute(page, 'script');

    await page.getByRole('tab', { name: '劇本編輯／生成' }).click();
    const editor = page.getByLabel('劇本 JSON 編輯器');
    await expect(editor).toHaveValue(/What color is it\?/);

    await page.getByRole('button', { name: '校驗（script:validate）' }).click();
    await expect(page.getByText('校驗完成：1 錯誤／0 警告')).toBeVisible();

    await page.getByRole('tab', { name: /規則校驗/ }).click();
    await expect(page.locator('h2.panel-title', { hasText: '規則校驗結果' })).toBeVisible();
    await expect(page.locator('.content')).toContainText('禁用詞「鏡子」');
    await expect(page.locator('.content')).toContainText('banned_term');
    await expect(page.locator('.content')).toContainText('segments[0].beats[0].action_camera_zh');

    const validateRequest = api.requests.find(
      (r) => r.method === 'POST' && r.path === '/episodes/EP07/script:validate',
    );
    expect(validateRequest).toBeTruthy();
    expect(validateRequest!.body.script.target_sentences).toEqual(['What color is it?', "It's yellow!"]);

    await page.getByRole('tab', { name: '劇本編輯／生成' }).click();
    const current = await editor.inputValue();
    await editor.fill(current.replace('What color is it?', 'What color is this?'));

    await page.getByRole('button', { name: '儲存草稿（PUT）' }).click();
    await expect(page.getByText('已儲存劇本 v5（source=manual）')).toBeVisible();
    await expect(statTile(page, '劇本版本').locator('.stat-value')).toHaveText('v5');
    await expect(page.locator('.content')).toContainText('expected_version=5');

    const put = api.requests.find((r) => r.method === 'PUT' && r.path === '/episodes/EP07/script');
    expect(put).toBeTruthy();
    expect(put!.body.expected_version).toBe(4);
    expect(put!.body.source).toBe('manual');
    expect(put!.body.script.target_sentences).toEqual(['What color is this?', "It's yellow!"]);
    expect(put!.headers['idempotency-key']).toBeTruthy();
  });

  test('shows version history and calls script/diff for the latest two versions', async ({ page, api }) => {
    await gotoRoute(page, 'script');

    await page.getByRole('tab', { name: /版本與 diff/ }).click();
    await expect(page.locator('.content')).toContainText('v4');
    await expect(page.locator('.content')).toContainText('v3');
    await expect(page.locator('.content')).toContainText('fixture-generator');

    await page.getByRole('button', { name: '比較最近兩個版本（diff）' }).click();

    await expect(page.locator('h2.panel-title', { hasText: 'v3 → v4 diff（GET /script/diff）' })).toBeVisible();
    await expect(page.locator('.content')).toContainText('segments[0].beats[1].dialogue_en');
    await expect(page.locator('.content')).toContainText('It is yellow!');
    await expect(page.locator('.content')).toContainText("It's yellow!");

    const diffRequest = api.requests.find(
      (r) => r.method === 'GET' && r.path === '/episodes/EP07/script/diff',
    );
    expect(diffRequest).toBeTruthy();
    expect(diffRequest!.query).toMatchObject({ from_version: '3', to_version: '4' });
  });
});
