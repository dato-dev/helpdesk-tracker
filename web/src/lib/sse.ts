/**
 * Приём потока событий заявок (SSE).
 *
 * Штатный `EventSource` не годится: он не умеет отправлять заголовки, а
 * access-токен нужно передать именно заголовком. Класть его в query-параметр
 * нельзя — токен осел бы в логах прокси и в истории браузера. Поэтому поток
 * читается обычным `fetch` с `ReadableStream`; это стандартный API, отдельная
 * библиотека для него не нужна.
 */

import { apiPath } from '@/lib/api-paths';
import { API_BASE } from '@/lib/http';
import { getAccessToken } from '@/lib/auth-store';

const STREAM_URL = apiPath('/api/v1/events/stream');

/** Событие, приходящее из потока. Форма задана `app/services/events.py`. */
export interface TicketEvent {
  type: 'ticket.created' | 'ticket.status_changed' | 'ticket.comment_added';
  ticket_id: number;
  requester_id: string;
  actor_id: string;
  is_internal: boolean;
  at: string;
  status_id?: number;
  comment_id?: number;
}

const RECONNECT_BASE_MS = 1000;
const RECONNECT_MAX_MS = 30_000;
const FRAME_SEPARATOR = '\n\n';

function isTicketEvent(value: unknown): value is TicketEvent {
  return (
    typeof value === 'object' &&
    value !== null &&
    'type' in value &&
    typeof value.type === 'string' &&
    'ticket_id' in value
  );
}

/** Разобрать один кадр SSE. Комментарии (`: keepalive`) отбрасываются. */
function parseFrame(frame: string): TicketEvent | null {
  const data = frame
    .split('\n')
    .filter((line) => line.startsWith('data:'))
    .map((line) => line.slice('data:'.length).trim())
    .join('\n');

  if (!data) {
    return null;
  }

  try {
    const parsed: unknown = JSON.parse(data);
    return isTicketEvent(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

async function readStream(
  response: Response,
  onEvent: (event: TicketEvent) => void,
): Promise<void> {
  if (!response.body) {
    return;
  }

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = '';

  for (;;) {
    const { done, value } = await reader.read();
    if (done) {
      return;
    }

    buffer += value;
    // Кадр может прийти по частям, поэтому хвост без разделителя остаётся в
    // буфере до следующей порции данных.
    let separator = buffer.indexOf(FRAME_SEPARATOR);
    while (separator !== -1) {
      const frame = buffer.slice(0, separator);
      buffer = buffer.slice(separator + FRAME_SEPARATOR.length);
      const event = parseFrame(frame);
      if (event) {
        onEvent(event);
      }
      separator = buffer.indexOf(FRAME_SEPARATOR);
    }
  }
}

/**
 * Подписаться на поток событий. Возвращает функцию отписки.
 *
 * Соединение восстанавливается само с растущей паузой: сервер перезапускают,
 * сеть пропадает, а вкладка при этом должна продолжать получать обновления, не
 * заваливая бэкенд попытками.
 */
export function subscribeToEvents(onEvent: (event: TicketEvent) => void): () => void {
  const controller = new AbortController();
  let attempt = 0;

  const connect = async (): Promise<void> => {
    while (!controller.signal.aborted) {
      try {
        const token = getAccessToken();
        if (!token) {
          // Сессия ещё не открыта или уже закрыта: ждём и пробуем снова, а не
          // ходим на эндпоинт заведомо без токена.
          throw new Error('нет access-токена');
        }

        const response = await fetch(`${API_BASE}${STREAM_URL}`, {
          headers: { Authorization: `Bearer ${token}`, Accept: 'text/event-stream' },
          credentials: 'include',
          signal: controller.signal,
        });

        if (!response.ok) {
          throw new Error(`поток отвечает ${String(response.status)}`);
        }

        attempt = 0;
        await readStream(response, onEvent);
      } catch {
        if (controller.signal.aborted) {
          return;
        }
      }

      attempt += 1;
      const delay = Math.min(RECONNECT_BASE_MS * 2 ** (attempt - 1), RECONNECT_MAX_MS);
      await new Promise((resolve) => setTimeout(resolve, delay));
    }
  };

  void connect();

  return () => {
    controller.abort();
  };
}
