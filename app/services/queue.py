"""Очередь отложенной работы поверх Valkey (ARCH-06, M12).

**Разделение ролей.** Строка в таблице — источник истины о работе; список в
Valkey — сигнал воркеру «есть работа». Обратное распределение (очередь как
единственное хранилище) означало бы, что перезапуск Valkey без сохранения
теряет невыполненное безвозвратно, а отчитаться, что именно потеряно,
невозможно.

Очередей две: доставка уведомлений (``NOTIFICATIONS``) и операции в трекерах
задач (``TRACKERS``). Отличаются они только именами ключей, поэтому ключи
вынесены в параметр, а не размножены вместе с кодом: приём с ``ZREM`` ниже
неочевиден, и второй его экземпляр рано или поздно разошёлся бы с первым.

Отсюда следует и модель гарантий: **at-least-once по попытке**. Уведомление
может быть отправлено дважды — например, если процесс умер после успешного
вызова SMTP, но до фиксации статуса. Обратная гарантия (at-most-once) означала
бы, что часть уведомлений не уходит вовсе, а для оповещения о нарушенном сроке
это хуже, чем дубль.

Для операций в трекерах дубль по *эффекту* недопустим — второй issue это не
безобидная копия письма, — и защищает от него не очередь, а якорь-связь в базе
(ADR-0012). Полагаться здесь на рассуждение про уведомления нельзя.

**Структуры данных.**

``ready``   список идентификаторов, готовых к отправке (RPUSH/LPOP — FIFO);
``delayed`` множество с оценкой: идентификатор → время следующей попытки;
``dead``    список недоставленных, ограниченный по длине, — для быстрого
            просмотра без запроса к базе.

Захват работы выполняется не здесь, а в базе — одним UPDATE с условием на
текущий статус. Поэтому извлечение из списка не обязано быть атомарным вместе с
началом обработки: два воркера, вынувшие один и тот же идентификатор, всё равно
разойдутся на UPDATE, и выполнит его ровно один.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from valkey.exceptions import ValkeyError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Iterable

    from valkey.asyncio import Valkey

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


@dataclass(frozen=True, slots=True)
class Queue:
    """Одна очередь: три ключа Valkey и операции над ними."""

    ready: str
    delayed: str
    dead: str

    async def push_ready(self, valkey: Valkey, ids: Iterable[int]) -> int:
        """Поставить работу в конец очереди готовых."""
        values = [str(value) for value in ids]
        if not values:
            return 0
        await _awaited(valkey.rpush(self.ready, *values))
        return len(values)

    async def pop_ready(self, valkey: Valkey, count: int) -> list[int]:
        """Забрать до ``count`` идентификаторов из головы очереди."""
        return _as_ids(await _awaited(valkey.lpop(self.ready, count)))

    async def schedule(self, valkey: Valkey, item_id: int, ready_at: float) -> None:
        """Отложить работу до указанного момента (unix-время)."""
        await valkey.zadd(self.delayed, {str(item_id): ready_at})

    async def promote_due(self, valkey: Valkey, now: float, limit: int) -> list[int]:
        """Перенести наступившее отложенное в очередь готовых.

        Право на перенос даёт успешный ``ZREM``: он возвращает 1 тому, кто
        удалил элемент, и 0 всем остальным. Так реплики воркера не дублируют
        повтор, даже если выбрали один и тот же элемент.
        """
        candidates = _as_ids(
            await valkey.zrangebyscore(self.delayed, "-inf", now, start=0, num=limit)
        )
        promoted = [value for value in candidates if await valkey.zrem(self.delayed, str(value))]
        await self.push_ready(valkey, promoted)
        return promoted

    async def mark_dead(self, valkey: Valkey, item_id: int) -> None:
        """Записать работу в список невыполненной."""
        await _awaited(valkey.lpush(self.dead, str(item_id)))
        await _awaited(valkey.ltrim(self.dead, 0, DEAD_LETTER_KEEP - 1))

    async def dead_letters(self, valkey: Valkey, limit: int = 100) -> list[int]:
        """Вернуть последнее невыполненное."""
        return _as_ids(await _awaited(valkey.lrange(self.dead, 0, limit - 1)))

    async def depth(self, valkey: Valkey) -> tuple[int, int]:
        """Вернуть длину очереди готовых и число отложенных."""
        ready = int(await _awaited(valkey.llen(self.ready)))
        delayed = int(await _awaited(valkey.zcard(self.delayed)))
        return ready, delayed


NOTIFICATIONS = Queue("hd:notify:ready", "hd:notify:delayed", "hd:notify:dead")
TRACKERS = Queue("hd:tracker:ready", "hd:tracker:delayed", "hd:tracker:dead")
