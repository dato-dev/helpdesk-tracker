"""Воркер синхронизации с каталогами LDAP.

Вход — событие редкое: сотрудник, уволенный в понедельник, без этого прохода
сохранял бы доступ до своей следующей попытки войти, то есть неограниченно
долго. Проход сводит состав учётных записей и ролей с содержимым каталога.

Расписание и ничего больше: сама сверка живёт в ``services.ldap`` и вызывается
теми же функциями, что и из админ-панели.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.repositories import identity as repo
from app.services import ldap as service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


async def sync_all(db: AsyncSession) -> int:
    """Обойти включённые каталоги. Возвращает число обработанных записей.

    Недоступность одного каталога не мешает остальным: у каждого своя сеть,
    свой контроллер и своя доступность.
    """
    processed = 0
    for provider in await repo.list_ldap(db):
        directory = provider.directory
        if directory is None or not directory.sync_enabled:
            continue
        report = await service.sync_directory(db, provider)
        processed += report.seen
    return processed
