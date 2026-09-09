/**
 * Локализация интерфейса (ru/en).
 *
 * Русский — исходный словарь, английский типизирован по нему: забытый после
 * добавления ключ ловится проверкой типов, а не всплывает в интерфейсе сырым
 * идентификатором.
 */

import i18next from 'i18next';
import LanguageDetector from 'i18next-browser-languagedetector';
import { initReactI18next } from 'react-i18next';

import { en } from '@/lib/i18n/en';
import { ru } from '@/lib/i18n/ru';

export const SUPPORTED_LANGUAGES = ['ru', 'en'] as const;
export type Language = (typeof SUPPORTED_LANGUAGES)[number];

export const LANGUAGE_STORAGE_KEY = 'helpdesk.language';

export async function initI18n(): Promise<void> {
  await i18next
    .use(LanguageDetector)
    .use(initReactI18next)
    .init({
      resources: {
        ru: { translation: ru },
        en: { translation: en },
      },
      fallbackLng: 'ru',
      supportedLngs: SUPPORTED_LANGUAGES,
      // Namespace'ы не заводятся: словарь один, ключи вложены точками.
      interpolation: {
        // React экранирует подстановки сам, повторное экранирование превратило
        // бы кавычки в мнемоники прямо в тексте.
        escapeValue: false,
      },
      detection: {
        order: ['localStorage', 'navigator'],
        lookupLocalStorage: LANGUAGE_STORAGE_KEY,
        caches: ['localStorage'],
      },
    });
}

export { i18next };
