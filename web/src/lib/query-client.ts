/**
 * Единая модель серверного состояния (FE-03).
 *
 * До M7 каждая страница сама вызывала `apiFetch`, кэша не было, повторов не
 * было, а состояния загрузки и ошибки обрабатывались по-разному или не
 * обрабатывались вовсе. Здесь эти решения приняты один раз для всего
 * приложения.
 */

import { QueryClient } from '@tanstack/react-query';

import { isApiError } from '@/lib/http';

const STALE_TIME_MS = 30_000;
const REFERENCE_STALE_TIME_MS = 10 * 60 * 1000;
const MAX_RETRIES = 2;

/** Коды, при которых повтор запроса бессмыслен: ответ не изменится. */
const TERMINAL_STATUSES = new Set([400, 401, 403, 404, 409, 422]);

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: STALE_TIME_MS,
        // Повторять имеет смысл сетевые сбои и 5xx. Повтор 403 только умножает
        // нагрузку и задерживает показ ошибки пользователю.
        retry: (failureCount, error) => {
          if (isApiError(error) && TERMINAL_STATUSES.has(error.status)) {
            return false;
          }
          return failureCount < MAX_RETRIES;
        },
        refetchOnWindowFocus: true,
      },
      mutations: {
        // Мутация не повторяется автоматически: повтор «создать заявку» после
        // таймаута завёл бы вторую.
        retry: false,
      },
    },
  });
}

/** Время жизни справочников: они меняются несопоставимо реже заявок. */
export const referenceQueryOptions = {
  staleTime: REFERENCE_STALE_TIME_MS,
  gcTime: REFERENCE_STALE_TIME_MS,
} as const;
