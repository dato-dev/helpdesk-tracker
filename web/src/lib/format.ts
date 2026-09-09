/** Форматирование дат и величин с учётом выбранного языка. */

import { i18next } from '@/lib/i18n';

const MINUTES_IN_HOUR = 60;
const MINUTES_IN_DAY = 1440;

function locale(): string {
  return i18next.language.startsWith('en') ? 'en-GB' : 'ru-RU';
}

/**
 * Дата и время в местном поясе пользователя.
 *
 * Бэкенд отдаёт время в UTC с явным смещением, поэтому пересчёт делает сам
 * браузер: до M4 таймстемпы были naive, и клиенту приходилось гадать о поясе
 * (DATA-04).
 */
export function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return '—';
  }
  return new Intl.DateTimeFormat(locale(), {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(new Date(value));
}

export function formatDate(value: string | null | undefined): string {
  if (!value) {
    return '—';
  }
  return new Intl.DateTimeFormat(locale(), { dateStyle: 'medium' }).format(new Date(value));
}

/** «5 минут назад», «через 2 часа» — для сроков SLA и ленты событий. */
export function formatRelative(value: string | null | undefined): string {
  if (!value) {
    return '—';
  }
  const deltaMs = new Date(value).getTime() - Date.now();
  const deltaMinutes = Math.round(deltaMs / 60_000);
  const formatter = new Intl.RelativeTimeFormat(locale(), { numeric: 'auto' });

  if (Math.abs(deltaMinutes) < MINUTES_IN_HOUR) {
    return formatter.format(deltaMinutes, 'minute');
  }
  if (Math.abs(deltaMinutes) < MINUTES_IN_DAY) {
    return formatter.format(Math.round(deltaMinutes / MINUTES_IN_HOUR), 'hour');
  }
  return formatter.format(Math.round(deltaMinutes / MINUTES_IN_DAY), 'day');
}

/** Срок нарушен: та же проверка, что и в `app/domain/tickets.py::is_overdue`. */
export function isOverdue(dueAt: string | null | undefined): boolean {
  if (!dueAt) {
    return false;
  }
  return new Date(dueAt).getTime() < Date.now();
}

/** Инициалы для аватара: имя может быть из одного слова. */
export function initials(fullName: string): string {
  const parts = fullName.trim().split(/\s+/).filter(Boolean);
  const first = parts[0]?.[0] ?? '?';
  const second = parts[1]?.[0] ?? '';
  return (first + second).toUpperCase();
}
