import { defineConfig, devices } from '@playwright/test';

// Avoid 4173 (vite preview default) so a local preview server cannot be reused by mistake.
const PORT = 4319;
const SW_PORT = 4329;

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  workers: process.env.CI ? 2 : undefined,
  timeout: 30_000,
  expect: { timeout: 6_000 },
  reporter: [
    ['list'],
    ['html', { outputFolder: 'playwright-report', open: 'never' }],
  ],
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    headless: true,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
      testIgnore: '**/pwa-sw-prod.spec.ts',
    },
    {
      name: 'chromium-sw',
      use: { ...devices['Desktop Chrome'], baseURL: `http://127.0.0.1:${SW_PORT}` },
      testMatch: '**/pwa-sw-prod.spec.ts',
    },
  ],
  webServer: [
    {
      command: `npm run dev -- --port ${PORT} --strictPort`,
      url: `http://127.0.0.1:${PORT}`,
      timeout: 60_000,
      // Always start a fresh Vite dev server with the E2E fixtures modes/env.
      reuseExistingServer: false,
      env: { VITE_API_MODE: 'live' },
    },
    {
      command: 'node e2e/sw-prod-server.mjs',
      url: `http://127.0.0.1:${SW_PORT}/healthz`,
      timeout: 120_000,
      reuseExistingServer: false,
      env: { TELA_SW_PORT: String(SW_PORT) },
    },
  ],
});
