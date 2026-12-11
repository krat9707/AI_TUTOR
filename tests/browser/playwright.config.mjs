import { fileURLToPath } from 'node:url';
import { defineConfig } from '@playwright/test';

const baseURL = 'http://127.0.0.1:5057';

export default defineConfig({
  testDir: '.',
  workers: 2,
  use: { baseURL, viewport: { width: 1440, height: 1000 }, serviceWorkers: 'block' },
  projects: [
    { name: 'chromium', use: { browserName: 'chromium' } },
    { name: 'firefox', use: { browserName: 'firefox' } },
    { name: 'webkit', use: { browserName: 'webkit' } },
  ],
  webServer: {
    command: 'poetry run python tests/browser/fixture_server.py',
    cwd: fileURLToPath(new URL('../../', import.meta.url)),
    url: `${baseURL}/health/ready`,
    reuseExistingServer: false,
    gracefulShutdown: { signal: 'SIGTERM', timeout: 5000 },
  },
});
