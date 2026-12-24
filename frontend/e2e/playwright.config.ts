import { defineConfig } from '@playwright/test';

// Runs against the isolated E2E stack (`make e2e`): frontend on :5174 (host) / :5173 (inside the
// compose network), APP_ENV=e2e with FakeLLM / FakeGarmin. Override with E2E_BASE_URL.
export default defineConfig({
  testDir: '.',
  testMatch: '*.spec.ts',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  workers: 1,
  fullyParallel: false,
  reporter: [['list']],
  use: {
    baseURL: process.env.E2E_BASE_URL ?? 'http://localhost:5174',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    viewport: { width: 390, height: 844 },
  },
  projects: [{ name: 'chromium', use: { browserName: 'chromium' } }],
});
