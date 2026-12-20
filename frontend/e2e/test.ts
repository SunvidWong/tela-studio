import { test as base, expect, type Page } from '@playwright/test';
import { MockTelaApi } from './mock-api';

type Fixtures = {
  api: MockTelaApi;
};

/**
 * Shared E2E test fixture: installs deterministic `/api/v1` route fixtures and
 * seeds localStorage (token + selected series/episode) before the app loads.
 */
export const test = base.extend<Fixtures>({
  api: [
    async ({ page }, use) => {
      const api = new MockTelaApi();
      await page.addInitScript(() => {
        try {
          window.localStorage.setItem('tela-api-token', 'tela_e2e_admin_token');
          window.localStorage.setItem('tela-selected-series', 'ollie');
          window.localStorage.setItem('tela-selected-episode', 'EP07');
        } catch {
          /* localStorage unavailable: pages still run, token/tests handle it */
        }
      });
      await api.install(page);
      await use(api);
      expect(api.unhandled, `unhandled /api/v1 requests: ${api.unhandled.join(', ')}`).toEqual([]);
    },
    { auto: true },
  ],
});

export { expect };

export async function gotoRoute(page: Page, route: string): Promise<void> {
  await page.goto(`/#/${route}`);
  await expect(page.locator('.shell')).toBeVisible();
}

/** Locate a StatTile by its label exactly (substring by default; pass a regexp to disambiguate). */
export function statTile(page: Page, label: string | RegExp) {
  return page.locator('.stat-tile').filter({ has: page.locator('.stat-label', { hasText: label }) });
}
