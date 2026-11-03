import { defineConfig, devices } from '@playwright/test';

/**
 * End-to-end checks (task 25.6: axe WCAG 2.1 A/AA scans, Req 14.4, 24.4, 28.1).
 * The SPA is built and served with `vite preview`; every `/api/**` call is mocked
 * in the spec with `page.route`, so no backend is needed.
 */
const PORT = 4173;
const BASE_URL = `http://localhost:${PORT}`;

export default defineConfig({
  testDir: 'e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: 'list',
  use: {
    baseURL: BASE_URL,
    trace: 'retain-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: `npm run build && npx vite preview --port ${PORT} --strictPort`,
    url: BASE_URL,
    reuseExistingServer: !process.env.CI,
    timeout: 180_000,
  },
});
