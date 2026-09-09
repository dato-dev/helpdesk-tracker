import type { Page } from '@playwright/test';

/** Учётные данные тестового стенда. Создаются сценарием регистрации. */
export const PASSWORD = 'сквозной-тестовый-пароль';

/**
 * Уникальный адрес: прогоны идут по одной и той же базе.
 *
 * Домен обычный, а не `.test`: pydantic проверяет адрес через `email-validator`,
 * а тот отвергает служебные зоны (`test`, `local`, `invalid`, `example`) — на
 * такой адрес регистрация не пройдёт, и упадёт не проверяемый сценарий, а
 * подготовка к нему.
 */
export function uniqueEmail(prefix: string): string {
  return `${prefix}-${Date.now().toString(36)}@e2e.example.com`;
}

export async function register(page: Page, email: string, fullName: string): Promise<void> {
  await page.goto('/register');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Имя и фамилия').fill(fullName);
  await page.getByLabel('Пароль').fill(PASSWORD);
  await page.getByRole('button', { name: 'Зарегистрироваться' }).click();
  await page.waitForURL('**/login');
}

export async function login(page: Page, email: string): Promise<void> {
  await page.goto('/login');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Пароль').fill(PASSWORD);
  await page.getByRole('button', { name: 'Войти' }).click();
  await page.waitForURL((url) => !url.pathname.startsWith('/login'));
}
