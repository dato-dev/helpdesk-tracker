/**
 * Живое обновление экранов по потоку событий (SSE).
 *
 * Событие не несёт данных заявки — только повод перечитать их. Так интерфейс не
 * может разойтись с сервером: он не собирает состояние из событий, а помечает
 * кэш устаревшим и позволяет TanStack Query дозагрузить актуальное.
 */

import { useQueryClient } from '@tanstack/react-query';
import { useEffect } from 'react';

import {
  getGetTicketQueryKey,
  getListTicketCommentsQueryKey,
  getListTicketHistoryQueryKey,
} from '@/api/generated';
import { subscribeToEvents, type TicketEvent } from '@/lib/sse';

/** Ключ списка заявок без учёта фильтров: инвалидируются все его варианты. */
const TICKET_LIST_KEY = ['/api/v1/tickets/'] as const;

/**
 * Подписаться на поток событий и инвалидировать затронутые запросы.
 *
 * Вызывается один раз в оболочке приложения: одно соединение на вкладку, а не
 * по одному на экран.
 */
export function useLiveUpdates(enabled: boolean): void {
  const queryClient = useQueryClient();

  useEffect(() => {
    if (!enabled) {
      return;
    }

    const handle = (event: TicketEvent) => {
      void queryClient.invalidateQueries({ queryKey: TICKET_LIST_KEY });
      void queryClient.invalidateQueries({ queryKey: getGetTicketQueryKey(event.ticket_id) });

      if (event.type === 'ticket.comment_added') {
        void queryClient.invalidateQueries({
          queryKey: getListTicketCommentsQueryKey(event.ticket_id),
        });
      }
      void queryClient.invalidateQueries({
        queryKey: getListTicketHistoryQueryKey(event.ticket_id),
      });
    };

    return subscribeToEvents(handle);
  }, [enabled, queryClient]);
}
