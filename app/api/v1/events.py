"""Поток событий заявок (Server-Sent Events).

SSE, а не WebSocket: поток односторонний — сервер сообщает клиенту, что данные
изменились. WebSocket добавил бы к этому обратный канал, который не нужен, и
собственный протокол поверх HTTP, который пришлось бы отдельно проводить через
прокси и балансировщики.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.core.config import settings
from app.core.deps import StreamUserDep, ValkeyDep
from app.services import events

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from valkey.asyncio import Valkey

    from app.core.deps import CurrentUser

router = APIRouter()


async def _stream(valkey: Valkey, user: CurrentUser) -> AsyncIterator[str]:
    """Сформировать поток кадров SSE для конкретного пользователя."""
    # Первый кадр отправляется сразу: пока в ответе нет ни байта, часть прокси
    # держит его в буфере и клиент не видит установленного соединения.
    yield ": connected\n\n"

    async for event in events.subscribe(valkey, idle_seconds=settings.SSE_KEEPALIVE_SECONDS):
        if event is None:
            # Комментарий SSE: клиент его игнорирует, но соединение перестаёт
            # выглядеть простаивающим для прокси.
            yield ": keepalive\n\n"
            continue
        if not events.is_visible(event, user):
            continue
        payload = json.dumps(event, ensure_ascii=False)
        yield f"event: {event['type']}\ndata: {payload}\n\n"


@router.get(
    "/stream",
    operation_id="streamEvents",
    summary="Поток событий заявок",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}, "description": "Поток событий"}},
)
async def stream(user: StreamUserDep, valkey: ValkeyDep) -> StreamingResponse:
    """Открыть поток событий, доступных текущему пользователю.

    Фильтрация выполняется на сервере: заявитель получает события только по
    своим заявкам и никогда — по внутренним заметкам. Отдавать всё подряд и
    отсеивать на клиенте нельзя, это тот же самый доступ к чужим данным.
    """
    return StreamingResponse(
        _stream(valkey, user),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            # nginx буферизует ответы по умолчанию, и поток доходил бы до
            # клиента пачками по мере заполнения буфера.
            "X-Accel-Buffering": "no",
        },
    )
