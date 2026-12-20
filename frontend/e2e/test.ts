import { test as base, expect, type Page } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { MockTelaApi } from './mock-api';

type Fixtures = {
  api: MockTelaApi;
};

interface FixtureRoute {
  method: string;
  path: string;
}

const fixtureRoutes = JSON.parse(
  readFileSync(new URL('./fixture-routes.json', import.meta.url), 'utf8'),
) as { routes: FixtureRoute[] };
const declaredRoutes = fixtureRoutes.routes;

function routeToRegex(path: string): RegExp {
  const relative = path.replace(/^\/api\/v1/, '');
  const pattern = relative
    .split('/')
    .map((segment) =>
      /^\{[^}]+\}$/.test(segment) ? '[^/]+' : segment.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'),
    )
    .join('/');
  return new RegExp(`^${pattern}$`);
}

const declaredMatchers = declaredRoutes.map((route) => ({
  method: route.method.toUpperCase(),
  raw: `${route.method.toUpperCase()} ${route.path}`,
  regex: routeToRegex(route.path),
}));

function isDeclaredRequest(method: string, path: string): boolean {
  return declaredMatchers.some((matcher) => matcher.method === method && matcher.regex.test(path));
}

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
      const undeclared = api.requests
        .filter((request) => !isDeclaredRequest(request.method, request.path))
        .map((request) => `${request.method} ${request.path}`);
      expect(
        undeclared,
        `requests missing from e2e/fixture-routes.json: ${undeclared.join(', ')}`,
      ).toEqual([]);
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
