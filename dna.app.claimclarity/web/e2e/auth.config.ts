import { defineConfig } from '@playwright/test';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');

/** Real cookie/Entra auth and Vite proxy, entirely synthetic; no recordings, snapshots, AWS or models. */
export default defineConfig({
  testDir: '.',
  testMatch: 'auth.spec.ts',
  workers: 1,
  timeout: 30000,
  reporter: 'list',
  use: { baseURL: 'http://127.0.0.1:5242', trace: 'off', screenshot: 'off', video: 'off' },
  webServer: [
    {
      command: '.venv/bin/python -m uvicorn api.tests.auth_fixture:app --host 127.0.0.1 --port 8142 --no-access-log',
      cwd: repo,
      url: 'http://127.0.0.1:8142/api/health',
      reuseExistingServer: false,
    },
    {
      command: 'npm run dev -- --port 5242 --strictPort',
      cwd: path.join(repo, 'web'),
      env: { CLAIMCLARITY_API_URL: 'http://127.0.0.1:8142', VITE_ANALYST_BASE: '/', VITE_AUTH: 'cookie',
        VITE_SIGN_IN_URL: '/sign-in', VITE_SIGN_IN_START_URL: '/api/auth/sign-in' },
      url: 'http://127.0.0.1:5242',
      reuseExistingServer: false,
    },
  ],
});
