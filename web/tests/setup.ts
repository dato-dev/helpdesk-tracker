import '@testing-library/jest-dom/vitest';

import { transferableAbortController } from 'node:util';

import { cleanup } from '@testing-library/react';
import { afterAll, afterEach, beforeAll } from 'vitest';

import { i18next } from '@/lib/i18n';
import { ru } from '@/lib/i18n/ru';

import { server } from './msw/server';

/**
 * Общая подготовка тестов.
 *
 * Сеть замокана MSW на уровне запросов, а не подменой `fetch` в модулях: так
 * проверяется настоящий путь запроса вместе с заголовками и обработкой ответа.
 */

/*
 * jsdom подставляет собственные AbortController и AbortSignal, а `fetch` в
 * Node приходит из undici и принимает только свои: TanStack Query передаёт
 * сигнал отмены, и запрос падает с «Expected signal to be an instance of
 * AbortSignal». Различие существует только в тестовой среде — в браузере класс
 * один, — поэтому лечится оно здесь, а не в коде приложения.
 *
 * `transferableAbortController` — единственная точка, через которую до
 * реализации Node можно дотянуться из уже подменённого окружения.
 */
const nodeController = transferableAbortController();
Object.defineProperties(globalThis, {
  AbortController: { value: nodeController.constructor, writable: true, configurable: true },
  AbortSignal: { value: nodeController.signal.constructor, writable: true, configurable: true },
});
/*
 * jsdom не реализует часть браузерного API, на которое опирается Radix: без
 * `hasPointerCapture` выпадающий список не открывается, без `scrollIntoView` —
 * падает при выборе пункта. Заглушки нужны только среде: в браузере оба метода
 * есть, и подменять в коде приложения нечего.
 */
Object.defineProperties(Element.prototype, {
  hasPointerCapture: { value: () => false, writable: true, configurable: true },
  setPointerCapture: { value: () => undefined, writable: true, configurable: true },
  releasePointerCapture: { value: () => undefined, writable: true, configurable: true },
  scrollIntoView: { value: () => undefined, writable: true, configurable: true },
});

beforeAll(async () => {
  server.listen({ onUnhandledRequest: 'error' });

  // i18next инициализируется без определения языка по браузеру: тест не должен
  // менять поведение вместе с настройками машины, на которой он запущен.
  await i18next.init({
    lng: 'ru',
    fallbackLng: 'ru',
    resources: { ru: { translation: ru } },
    interpolation: { escapeValue: false },
  });
});

afterEach(() => {
  cleanup();
  server.resetHandlers();
});

afterAll(() => {
  server.close();
});
