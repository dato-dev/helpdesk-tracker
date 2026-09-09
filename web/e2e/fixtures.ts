import { test as base, type Page } from '@playwright/test';

import { login, register, uniqueEmail } from './helpers';

/**
 * Общая сессия на весь прогон.
 *
 * Простой путь — сохранить состояние браузера через `storageState` и раздать
 * его каждому сценарию — здесь не работает, и это не недостаток тестов, а
 * следствие правильного поведения сервера. Refresh-токен одноразовый: первый же
 * сценарий его обменяет, а второй предъявит из файла тот же самый экземпляр.
 * Сервер видит повторное использование и закрывает сессию целиком, считая токен
 * украденным (SEC-07). Тесты бы посыпались, и виноват был бы не код.
 *
 * Поэтому браузерный контекст создаётся один раз на воркер: цепочка ротации
 * остаётся непрерывной. Заодно вход выполняется однажды, что важно и само по
 * себе — защита от перебора ограничивает число попыток с одного адреса (SEC-06).
 */
// Первый параметр — фикстуры уровня теста; здесь их нет, вся подготовка живёт
// на уровне воркера, поэтому передаётся пустой набор.
export const test = base.extend<Record<string, unknown>, { authedPage: Page }>({
  authedPage: [
    async ({ browser }, use) => {
      const context = await browser.newContext();
      const page = await context.newPage();

      const email = uniqueEmail('e2e');
      await register(page, email, 'Сквозной Заявитель');
      await login(page, email);

      await use(page);
      await context.close();
    },
    { scope: 'worker' },
  ],
});

export { expect } from '@playwright/test';
