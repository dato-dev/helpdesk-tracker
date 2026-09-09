"""Publish/subscribe событий на настоящем Valkey.

Транспорт выбран так, чтобы событие, порождённое одной репликой, доходило до
клиентов другой. Проверить это на подменённом клиенте нельзя: pub/sub — как раз
то место, где имитация расходится с сервером.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any

import pytest

from app.services import events

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from valkey.asyncio import Valkey

pytestmark = pytest.mark.integration

# Опрос нарезается короткими интервалами, чтобы тест не ждал секундами.
IDLE = 0.2


async def _collect(
    valkey: Valkey, count: int, deadline_seconds: float = 5.0
) -> list[dict[str, Any]]:
    """Собрать заданное число событий, пропуская паузы ожидания."""
    received: list[dict[str, Any]] = []

    async def reader() -> None:
        async for event in events.subscribe(valkey, idle_seconds=IDLE):
            if event is None:
                continue
            received.append(event)
            if len(received) >= count:
                return

    await asyncio.wait_for(reader(), timeout=deadline_seconds)
    return received


async def test_published_event_reaches_subscriber(pg_valkey: Valkey) -> None:
    """Опубликованное событие доходит до подписчика."""
    payload = events.build(
        events.TICKET_CREATED,
        ticket_id=1,
        requester_id=uuid.uuid4(),
        actor_id=uuid.uuid4(),
    )

    task = asyncio.create_task(_collect(pg_valkey, count=1))
    # Подписка оформляется асинхронно; publish до неё событие потеряет.
    await asyncio.sleep(0.3)
    await events.publish(pg_valkey, payload)

    received = await task
    assert received[0]["type"] == events.TICKET_CREATED
    assert received[0]["ticket_id"] == 1


async def test_subscriber_yields_none_while_idle(pg_valkey: Valkey) -> None:
    """В простое поток отдаёт паузу — вызывающий использует её для keepalive.

    Без этого долгоживущее соединение SSE молчало бы, и прокси разорвал бы его
    по таймауту бездействия.
    """
    # aclose() есть у асинхронного генератора, но не объявлен в AsyncIterator.
    stream: AsyncGenerator[dict[str, Any] | None] = events.subscribe(pg_valkey, idle_seconds=IDLE)
    try:
        assert await asyncio.wait_for(anext(stream), timeout=3.0) is None
    finally:
        await stream.aclose()


async def test_malformed_message_does_not_break_stream(pg_valkey: Valkey) -> None:
    """Мусор в канале не роняет подписку.

    В канал может написать кто угодно с доступом к Valkey; поток обязан
    пережить это и продолжить работу.
    """
    valid = events.build(
        events.TICKET_COMMENT_ADDED,
        ticket_id=7,
        requester_id=uuid.uuid4(),
        actor_id=uuid.uuid4(),
    )

    task = asyncio.create_task(_collect(pg_valkey, count=1))
    await asyncio.sleep(0.3)
    await pg_valkey.publish(events.CHANNEL, "{это не json")
    await events.publish(pg_valkey, valid)

    received = await task
    assert received[0]["ticket_id"] == 7


async def test_publish_survives_unavailable_valkey(pg_valkey: Valkey) -> None:
    """Недоступность Valkey не роняет операцию, ради которой событие публикуется.

    Комментарий уже сохранён в базе; живое обновление — удобство, а не условие
    успеха запроса.
    """
    await pg_valkey.aclose()
    payload = events.build(
        events.TICKET_CREATED,
        ticket_id=2,
        requester_id=uuid.uuid4(),
        actor_id=uuid.uuid4(),
    )
    # Исключение не должно выйти наружу.
    await events.publish(pg_valkey, payload)
