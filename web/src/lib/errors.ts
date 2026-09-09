/**
 * Человекочитаемое представление ошибки API.
 *
 * Бэкенд отвечает по RFC 9457, а на 422 добавляет расширение `errors` с
 * разбором по полям. Без него пользователь видит «Тело или параметры запроса не
 * прошли проверку» и не знает, что именно исправить: так и было при первом
 * прогоне регистрации, когда сервер отверг домен адреса.
 */

import { isApiError, type ValidationIssue } from '@/lib/http';

/**
 * Имя поля из пути ошибки.
 *
 * `loc` выглядит как `["body", "email"]`: первый сегмент — источник (тело,
 * query, путь), последний — само поле.
 */
function fieldName(issue: ValidationIssue): string | null {
  const last = issue.loc.at(-1);
  return typeof last === 'string' && last !== 'body' ? last : null;
}

/** Собрать текст ошибки: общий `detail` плюс разбор по полям, если он есть. */
export function formatApiError(error: unknown, fallback: string): string {
  if (!isApiError(error)) {
    return fallback;
  }

  if (error.fieldErrors.length === 0) {
    return error.message;
  }

  return error.fieldErrors
    .map((issue) => {
      const field = fieldName(issue);
      return field ? `${field}: ${issue.msg}` : issue.msg;
    })
    .join('; ');
}
