/**
 * Хранилище access-токена (SEC-09).
 *
 * Токен живёт в модульной переменной и нигде больше: ни `localStorage`, ни
 * `sessionStorage`, ни cookie, доступной скрипту. Прежний фронтенд держал оба
 * токена в `localStorage`, поэтому любой исполнившийся на странице скрипт
 * получал бессрочный доступ к учётной записи.
 *
 * Плата за это — потеря токена при перезагрузке страницы. Она и не нужна:
 * refresh-токен лежит в httpOnly-cookie, и приложение при старте молча
 * обменивает его на новый access-токен (`useSession`).
 */

type Listener = (token: string | null) => void;

let accessToken: string | null = null;
const listeners = new Set<Listener>();

/** Вернуть текущий access-токен. */
export function getAccessToken(): string | null {
  return accessToken;
}

/** Запомнить выданный access-токен и оповестить подписчиков. */
export function setAccessToken(token: string | null): void {
  accessToken = token;
  for (const listener of listeners) {
    listener(token);
  }
}

/** Забыть токен: выход из системы или неудачное обновление. */
export function clearAccessToken(): void {
  setAccessToken(null);
}

/**
 * Подписаться на смену токена.
 *
 * Нужна `useSyncExternalStore`: хранилище живёт вне React, а перерисовать
 * приложение при выходе из системы всё равно необходимо.
 */
export function subscribeToAccessToken(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
