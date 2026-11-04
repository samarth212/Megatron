import { defineConfig } from '@playwright/test';
export default defineConfig({
  testDir: './e2e',
  timeout: 45000,
  workers: 1,
  use: { baseURL: 'http://127.0.0.1:9089', headless: true, trace: 'retain-on-failure' },
  webServer: {
    command: 'python3 ../tests/dashboard_server.py',
    url: 'http://127.0.0.1:9089/health',
    reuseExistingServer: false,
    timeout: 20000,
  },
});
