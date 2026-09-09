import type { Dictionary } from '@/lib/i18n/ru';

/**
 * Типизация ключей перевода. Благодаря ей `t('tickets.subjekt')` — ошибка
 * компиляции, а не пустая строка в интерфейсе.
 */
declare module 'i18next' {
  interface CustomTypeOptions {
    defaultNS: 'translation';
    resources: { translation: Dictionary };
  }
}
