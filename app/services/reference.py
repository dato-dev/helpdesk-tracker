"""Справочники с кэшированием в Valkey (ARCH-06).

Категории, статусы, приоритеты и политики SLA читаются почти на каждом запросе и
меняются раз в месяц. Держать их в Valkey дешевле, чем ходить в PostgreSQL:
кэш общий для всех реплик, поэтому изменение, сделанное на одной, видно
остальным.

Инвалидация явная: любое изменение справочника удаляет его ключ. TTL оставлен
как страховка на случай, если удаление не дошло — тогда расхождение живёт не
дольше него, а не до перезапуска.
"""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel
from valkey.exceptions import ValkeyError

from app.repositories import reference as repo
from app.schemas.reference import CategoryOut, PriorityOut, SLAOut, StatusOut

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

# Ловим только ошибки самого Valkey. Ловля Exception скрыла бы, например,
# опечатку в имени поля схемы: чтение молча уходило бы в базу, а причина
# оставалась незаметной.
_CACHE_ERRORS = (ValkeyError, OSError, json.JSONDecodeError)

# Ключи короткие и с общим префиксом: так их легко разом сбросить и видно в
# мониторинге Valkey, что относится к кэшу справочников.
CACHE_TTL_SECONDS = 3600
_KEY_STATUSES = "ref:statuses"
_KEY_PRIORITIES = "ref:priorities"
_KEY_CATEGORIES = "ref:categories"
_KEY_SLA = "ref:sla"

ALL_KEYS = (_KEY_STATUSES, _KEY_PRIORITIES, _KEY_CATEGORIES, _KEY_SLA)


async def _cached_list[SchemaT: BaseModel](
    valkey: Valkey,
    key: str,
    schema: type[SchemaT],
    loader: Callable[[], Awaitable[list[Any]]],
) -> list[SchemaT]:
    """Прочитать список из кэша, при промахе — из базы.

    Недоступность Valkey не должна ронять чтение справочника: при любой ошибке
    работы с кэшем возвращаем данные из базы. Обратное поведение сделало бы кэш
    единой точкой отказа для всего API.
    """
    with contextlib.suppress(*_CACHE_ERRORS):
        raw = await valkey.get(key)
        if raw is not None:
            return [schema.model_validate(item) for item in json.loads(raw)]

    items = [schema.model_validate(item) for item in await loader()]
    # Промах или недоступный кэш — данные уже получены из базы, поэтому
    # неудачная запись в кэш ничего не меняет для ответа.
    with contextlib.suppress(*_CACHE_ERRORS):
        await valkey.set(
            key,
            json.dumps([item.model_dump(mode="json") for item in items]),
            ex=CACHE_TTL_SECONDS,
        )
    return items


async def list_statuses(db: AsyncSession, valkey: Valkey) -> list[StatusOut]:
    """Вернуть статусы заявок."""
    return await _cached_list(valkey, _KEY_STATUSES, StatusOut, lambda: repo.list_statuses(db))


async def list_priorities(db: AsyncSession, valkey: Valkey) -> list[PriorityOut]:
    """Вернуть приоритеты."""
    return await _cached_list(
        valkey, _KEY_PRIORITIES, PriorityOut, lambda: repo.list_priorities(db)
    )


async def list_categories(db: AsyncSession, valkey: Valkey) -> list[CategoryOut]:
    """Вернуть категории."""
    return await _cached_list(
        valkey, _KEY_CATEGORIES, CategoryOut, lambda: repo.list_categories(db)
    )


async def list_sla(db: AsyncSession, valkey: Valkey) -> list[SLAOut]:
    """Вернуть политики SLA."""
    return await _cached_list(valkey, _KEY_SLA, SLAOut, lambda: repo.list_sla(db))


async def invalidate(valkey: Valkey, *keys: str) -> None:
    """Сбросить кэш перечисленных справочников.

    Вызывается после любой записи. Ошибка сброса не должна отменять уже
    выполненное изменение, поэтому подавляется — расхождение проживёт не дольше
    TTL.
    """
    with contextlib.suppress(*_CACHE_ERRORS):
        await valkey.delete(*(keys or ALL_KEYS))


KEY_STATUSES = _KEY_STATUSES
KEY_PRIORITIES = _KEY_PRIORITIES
KEY_CATEGORIES = _KEY_CATEGORIES
KEY_SLA = _KEY_SLA
