import { defineConfig, devices } from '@playwright/test'
import path from 'node:path'

/**
 * Eltmo end-to-end suite.
 *
 * Default: starts its own seeded server (sign-in on, DuckDB retail demo, an admin, a developer and a
 * viewer) on E2E_PORT (8765) with a throwaway data folder (e2e/.e2e-data).
 *
 * Against an existing deployment: set BASE_URL (and E2E_ADMIN_USER / E2E_ADMIN_PASSWORD, plus
 * optionally E2E_DEVELOPER_* / E2E_VIEWER_*). Nothing is started then, and the seeded demo
 * project is expected to exist (see docs/e2e-tests.md).
 */
const port = Number(process.env.E2E_PORT || 8765)
export const REMOTE = !!process.env.BASE_URL
const baseURL = process.env.BASE_URL || `http://127.0.0.1:${port}`

export default defineConfig({
  testDir: './tests',
  globalSetup: './support/global-setup.ts',
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
    viewport: { width: 1440, height: 900 },
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } },
    },
  ],
  webServer: REMOTE
    ? undefined
    : {
        command: `bash ${path.join(__dirname, 'scripts', 'serve.sh')}`,
        url: `${baseURL}/api/health`,
        timeout: 120_000,
        reuseExistingServer: !!process.env.E2E_REUSE_SERVER,
        stdout: 'pipe',
        stderr: 'pipe',
      },
})
