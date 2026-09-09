"""Асинхронный клиент Valkey.

Хранилище состояния аутентификации: активные сессии, отозванные токены,
счётчики попыток входа. Всё это должно переживать перезапуск процесса и быть
общим для всех реплик, поэтому в памяти приложения его держать нельзя.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, cast

from valkey.asyncio import Valkey

from app.core.config import settings

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


@lru_cache
def get_valkey() -> Valkey:
    """Вернуть общий клиент Valkey.

    ``decode_responses=True``: хранятся только идентификаторы и счётчики, работа
    со строками избавляет вызывающий код от ручного декодирования.
    """
    # from_url в valkey-py не типизирован и возвращает Any.
    return cast(
        "Valkey",
        Valkey.from_url(
            str(settings.VALKEY_URL),
            decode_responses=True,
            socket_timeout=3,
            socket_connect_timeout=3,
            health_check_interval=30,
        ),
    )


async def valkey_dependency() -> AsyncIterator[Valkey]:
    """Зависимость FastAPI, выдающая клиент Valkey.

    Существует ради подмены в тестах через ``dependency_overrides``.
    """
    yield get_valkey()
