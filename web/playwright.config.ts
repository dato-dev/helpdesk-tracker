import { defineConfig, devices } from '@playwright/test';

/**
 * Сквозные сценарии.
 *
 * Идут против живого стека: фронтенд собран, бэкенд, PostgreSQL и Valkey
 * подняты через `docker compose up -d`. Моков здесь нет намеренно — смысл
 * уровня e2e в том, чтобы поймать расхождение между клиентом и сервером,
 * которого не видят ни модульные тесты, ни тесты с MSW.
 */

const BASE_URL = process.env.E2E_BASE_URL ?? 'http://localhost:5173';

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: process.env.CI ? [['github'], ['html', { open: 'never' }]] : [['list']],
  timeout: 30_000,
  use: {
    baseURL: BASE_URL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    locale: 'ru-RU',
  },
  // Один воркер и последовательный прогон: сценарии делят браузерный контекст
  // (см. `e2e/fixtures.ts`), потому что refresh-токен одноразовый и его цепочку
  // нельзя разрывать между тестами.
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: process.env.E2E_BASE_URL
    ? undefined
    : {
        command: 'pnpm dev',
        url: BASE_URL,
        reuseExistingServer: !process.env.CI,
        timeout: 60_000,
      },
});
