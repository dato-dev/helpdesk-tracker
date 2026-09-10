"""События заявок для живого обновления интерфейса (SSE).

Транспорт — publish/subscribe Valkey, а не память процесса: реплик бэкенда
несколько, и событие, порождённое одной, должно дойти до клиентов, которых
обслуживает другая.

Доставка гарантий не даёт: подписчик, отключённый в момент публикации, событие
не получит. Это осознанно — событие не является источником истины, а лишь
поводом перечитать данные, поэтому его потеря приводит к устаревшему экрану до
следующего обновления, а не к расхождению состояния.

Там, где потеря недопустима — письмо о нарушенном сроке, webhook во внешнюю
систему, — работает очередь с подтверждением и повторами
(``app.services.queue``). Это разные механизмы с разными гарантиями, и одно
событие штатно уходит в оба.
"""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any

from valkey.exceptions import ValkeyError

from app.core.clock import utcnow
from app.domain.events import TicketEvent

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from uuid import UUID

    from valkey.asyncio import Valkey

    from app.core.deps import CurrentUser

# Один канал на все события заявок: их поток невелик, а фильтрация всё равно
# нужна поимённо для каждого подписчика — по ролям и владению заявкой.
CHANNEL = "events:tickets"

# Имена событий живут в доменном слое: на них подписываются и поток SSE, и
# внешние системы через webhook, поэтому набор обязан быть один.
TICKET_CREATED = TicketEvent.CREATED
TICKET_UPDATED = TicketEvent.UPDATED
TICKET_STATUS_CHANGED = TicketEvent.STATUS_CHANGED
TICKET_ASSIGNED = TicketEvent.ASSIGNED
TICKET_COMMENT_ADDED = TicketEvent.COMMENT_ADDED
TICKET_SLA_BREACHED = TicketEvent.SLA_BREACHED

# Недоступность Valkey не должна ронять операцию, ради которой событие
# публикуется: комментарий уже сохранён, а живое обновление — удобство.
_TRANSPORT_ERRORS = (ValkeyError, OSError)


def build(
    event_type: TicketEvent,
    *,
    ticket_id: int,
    requester_id: UUID,
    actor_id: UUID | None,
    is_internal: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    """Собрать событие.

    ``requester_id`` и ``is_internal`` попадают в событие не для отображения, а
    для фильтрации на стороне подписчика: без них нельзя решить, кому событие
    показывать.

    ``actor_id`` допускает ``None``: у эскалации по нарушенному сроку автора нет,
    её выполняет система.
    """
    return {
        "type": str(event_type),
        "ticket_id": ticket_id,
        "requester_id": str(requester_id),
        "actor_id": str(actor_id) if actor_id is not None else None,
        "is_internal": is_internal,
        "at": utcnow().isoformat(),
        **extra,
    }


async def publish(valkey: Valkey, event: dict[str, Any]) -> None:
    """Опубликовать событие всем подписчикам."""
    with contextlib.suppress(*_TRANSPORT_ERRORS):
        await valkey.publish(CHANNEL, json.dumps(event, ensure_ascii=False))


def is_visible(event: dict[str, Any], user: CurrentUser) -> bool:
    """Проверить, вправе ли пользователь получить событие.

    Повторяет правила видимости самих заявок (``services.tickets.get_visible``)
    и внутренних заметок: иначе поток событий стал бы обходным каналом, по
    которому заявитель узнаёт о чужих заявках и о служебной переписке.
    """
    if event.get("is_internal") and not user.is_staff:
        return False
    if user.is_staff:
        return True
    return event.get("requester_id") == str(user.id)


async def subscribe(
    valkey: Valkey, *, idle_seconds: float
) -> AsyncGenerator[dict[str, Any] | None]:
    """Выдавать события канала; ``None`` — если за ``idle_seconds`` ничего не пришло.

    Пауза выдаётся наружу намеренно: вызывающий использует её как момент для
    отправки keepalive, а не заводит для этого отдельный таймер. Это не таймаут
    операции — ожидание не прерывается, а лишь нарезается на интервалы.
    """
    pubsub = valkey.pubsub()
    await pubsub.subscribe(CHANNEL)
    try:
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=idle_seconds)
            if message is None:
                yield None
                continue
            with contextlib.suppress(json.JSONDecodeError, TypeError):
                yield json.loads(message["data"])
    finally:
        # Соединение подписки должно вернуться в пул даже при обрыве клиента,
        # иначе каждая закрытая вкладка оставляет по занятому соединению.
        with contextlib.suppress(*_TRANSPORT_ERRORS):
            await pubsub.unsubscribe(CHANNEL)
        # PubSub.aclose в valkey-py не аннотирован — отсюда точечное исключение.
        await pubsub.aclose()  # type: ignore[no-untyped-call]
