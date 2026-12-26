import { defineConfig } from '@playwright/test'

const externalURL = process.env.DISPATCH_E2E_BASE_URL

export default defineConfig({
  testDir: './e2e',
  globalSetup: externalURL ? undefined : './e2e/setup.ts',
  workers: 1,
  timeout: 90_000,
  use: { baseURL: externalURL || 'http://127.0.0.1:5175', channel: 'chrome', viewport: { width: 1440, height: 1000 } },
  webServer: externalURL ? undefined : {
    command: 'npm run dev -- --port 5175',
    url: 'http://127.0.0.1:5175',
    env: { DISPATCH_API_URL: 'http://127.0.0.1:8020' },
    reuseExistingServer: false,
  },
})
