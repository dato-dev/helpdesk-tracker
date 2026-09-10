"""Очередь уведомлений поверх Valkey (ARCH-06).

**Разделение ролей.** Строка в таблице ``notifications`` — источник истины о
доставке; список в Valkey — сигнал воркеру «есть работа». Обратное распределение
(очередь как единственное хранилище) означало бы, что перезапуск Valkey без
сохранения теряет неотправленные уведомления безвозвратно, а отчитаться, что
именно потеряно, невозможно.

Отсюда следует и модель гарантий: **at-least-once**. Уведомление может быть
отправлено дважды — например, если процесс умер после успешного вызова SMTP, но
до фиксации статуса. Обратная гарантия (at-most-once) означала бы, что часть
уведомлений не уходит вовсе, а для оповещения о нарушенном сроке это хуже, чем
дубль.

**Структуры данных.**

``ready``   список идентификаторов, готовых к отправке (RPUSH/LPOP — FIFO);
``delayed`` множество с оценкой: идентификатор → время следующей попытки;
``dead``    список недоставленных, ограниченный по длине, — для быстрого
            просмотра без запроса к базе.

Захват уведомления в работу выполняется не здесь, а в базе — одним UPDATE с
условием на текущий статус. Поэтому извлечение из списка не обязано быть
атомарным вместе с началом обработки: два воркера, вынувшие один и тот же
идентификатор, всё равно разойдутся на UPDATE, и отправит его ровно один.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from valkey.exceptions import ValkeyError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Iterable

    from valkey.asyncio import Valkey

KEY_READY = "hd:notify:ready"
KEY_DELAYED = "hd:notify:delayed"
KEY_DEAD = "hd:notify:dead"

# Сколько идентификаторов хранить в списке недоставленных. Список нужен для
# беглого взгляда «что не ушло»; полная выборка живёт в базе и не ограничена.
DEAD_LETTER_KEEP = 1000

# Ошибки транспорта. Ловим их точечно: перехват Exception скрыл бы, например,
# опечатку в имени ключа, и очередь молча перестала бы работать.
TRANSPORT_ERRORS = (ValkeyError, OSError)


def _awaited[T](result: Awaitable[T] | T) -> Awaitable[T]:
    """Сузить результат вызова клиента до awaitable.

    valkey-py объявляет один и тот же метод пригодным и для синхронного, и для
    асинхронного клиента, поэтому его возвращаемый тип — объединение значения и
    корутины. Асинхронный клиент всегда возвращает корутину, и сужение
    выполняется здесь один раз, а не пятью ``cast`` по месту вызова.
    """
    return cast("Awaitable[T]", result)


def _as_ids(raw: object) -> list[int]:
    """Превратить ответ Valkey в список идентификаторов.

    Нечисловое значение пропускается, а не роняет проход: в очередь мог попасть
    мусор от постороннего клиента, и один такой элемент не должен
    останавливать доставку всех остальных.
    """
    if not isinstance(raw, list):
        return []
    ids: list[int] = []
    for item in raw:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return ids


async def push_ready(valkey: Valkey, ids: Iterable[int]) -> int:
    """Поставить уведомления в конец очереди готовых."""
    values = [str(value) for value in ids]
    if not values:
        return 0
    await _awaited(valkey.rpush(KEY_READY, *values))
    return len(values)


async def pop_ready(valkey: Valkey, count: int) -> list[int]:
    """Забрать до ``count`` идентификаторов из головы очереди."""
    return _as_ids(await _awaited(valkey.lpop(KEY_READY, count)))


async def schedule(valkey: Valkey, notification_id: int, ready_at: float) -> None:
    """Отложить уведомление до указанного момента (unix-время)."""
    await valkey.zadd(KEY_DELAYED, {str(notification_id): ready_at})


async def promote_due(valkey: Valkey, now: float, limit: int) -> list[int]:
    """Перенести наступившие отложенные уведомления в очередь готовых.

    Право на перенос даёт успешный ``ZREM``: он возвращает 1 тому, кто удалил
    элемент, и 0 всем остальным. Так реплики воркера не дублируют повтор, даже
    если выбрали один и тот же элемент.
    """
    candidates = _as_ids(await valkey.zrangebyscore(KEY_DELAYED, "-inf", now, start=0, num=limit))
    promoted = [value for value in candidates if await valkey.zrem(KEY_DELAYED, str(value))]
    await push_ready(valkey, promoted)
    return promoted


async def mark_dead(valkey: Valkey, notification_id: int) -> None:
    """Записать уведомление в список недоставленных."""
    await _awaited(valkey.lpush(KEY_DEAD, str(notification_id)))
    await _awaited(valkey.ltrim(KEY_DEAD, 0, DEAD_LETTER_KEEP - 1))


async def dead_letters(valkey: Valkey, limit: int = 100) -> list[int]:
    """Вернуть последние недоставленные уведомления."""
    return _as_ids(await _awaited(valkey.lrange(KEY_DEAD, 0, limit - 1)))


async def depth(valkey: Valkey) -> tuple[int, int]:
    """Вернуть длину очереди готовых и число отложенных."""
    ready = int(await _awaited(valkey.llen(KEY_READY)))
    delayed = int(await _awaited(valkey.zcard(KEY_DELAYED)))
    return ready, delayed
