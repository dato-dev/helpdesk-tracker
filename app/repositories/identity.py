"""Доступ к данным внешних источников личности и связей с ними."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.db.models import ExternalIdentity, IdentityProvider
from app.domain.identity import ProviderKind

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


async def get_provider(db: AsyncSession, provider_id: int) -> IdentityProvider | None:
    """Найти провайдера по идентификатору."""
    return await db.get(IdentityProvider, provider_id)


async def get_provider_by_code(db: AsyncSession, code: str) -> IdentityProvider | None:
    """Найти провайдера по коду из адреса."""
    rows = await db.execute(select(IdentityProvider).where(IdentityProvider.code == code))
    return rows.scalars().first()


async def list_active(db: AsyncSession, kind: ProviderKind | None = None) -> list[IdentityProvider]:
    """Вернуть включённых провайдеров.

    Используется экраном входа: список кнопок «войти через ...». Отключённый
    провайдер не показывается и не принимает вход — этого достаточно, чтобы
    прекратить его использование, не удаляя настройки.
    """
    statement = select(IdentityProvider).where(IdentityProvider.is_active.is_(True))
    if kind is not None:
        statement = statement.where(IdentityProvider.kind == kind)
    rows = await db.execute(statement.order_by(IdentityProvider.name))
    return list(rows.scalars().all())


async def paginate(
    db: AsyncSession, *, limit: int, offset: int
) -> tuple[list[IdentityProvider], int]:
    """Вернуть страницу провайдеров и их общее число."""
    total = await db.scalar(select(func.count()).select_from(IdentityProvider))
    rows = await db.execute(
        select(IdentityProvider)
        # Настройки каталога подгружаются сразу: связь объявлена с
        # lazy="raise", и сборка ответа иначе падала бы на первом же LDAP.
        .options(selectinload(IdentityProvider.directory))
        .order_by(IdentityProvider.name)
        .offset(offset)
        .limit(limit)
    )
    return list(rows.scalars().all()), int(total or 0)


async def get_identity(db: AsyncSession, provider_id: int, subject: str) -> ExternalIdentity | None:
    """Найти связь по личности в каталоге вместе с учётной записью.

    Учётная запись подгружается сразу: связь без неё бесполезна, а связь
    объявлена с ``lazy="raise"``, и отложенное обращение стало бы ошибкой.
    """
    rows = await db.execute(
        select(ExternalIdentity)
        .where(ExternalIdentity.provider_id == provider_id, ExternalIdentity.subject == subject)
        .options(selectinload(ExternalIdentity.user))
    )
    return rows.scalars().first()


async def list_ldap(db: AsyncSession) -> list[IdentityProvider]:
    """Вернуть включённые каталоги вместе с настройками подключения.

    Настройки подгружаются сразу: связь объявлена с ``lazy="raise"``, а без них
    провайдер типа ``ldap`` бесполезен.
    """
    rows = await db.execute(
        select(IdentityProvider)
        .where(
            IdentityProvider.is_active.is_(True),
            IdentityProvider.kind == ProviderKind.LDAP,
        )
        .options(selectinload(IdentityProvider.directory))
        .order_by(IdentityProvider.id)
    )
    return [item for item in rows.scalars().all() if item.directory is not None]


async def get_with_directory(db: AsyncSession, provider_id: int) -> IdentityProvider | None:
    """Найти провайдера вместе с настройками каталога."""
    rows = await db.execute(
        select(IdentityProvider)
        .where(IdentityProvider.id == provider_id)
        .options(selectinload(IdentityProvider.directory))
    )
    return rows.scalars().first()


async def list_identities_for_provider(
    db: AsyncSession, provider_id: int
) -> list[ExternalIdentity]:
    """Вернуть все связи провайдера вместе с учётными записями.

    Нужна синхронизации: чтобы понять, кто исчез из каталога, надо знать, кто
    был связан с ним раньше.
    """
    rows = await db.execute(
        select(ExternalIdentity)
        .where(ExternalIdentity.provider_id == provider_id)
        .options(selectinload(ExternalIdentity.user))
    )
    return list(rows.scalars().all())


async def list_for_user(db: AsyncSession, user_id: UUID) -> list[ExternalIdentity]:
    """Вернуть связи учётной записи с внешними каталогами."""
    rows = await db.execute(
        select(ExternalIdentity)
        .where(ExternalIdentity.user_id == user_id)
        .options(selectinload(ExternalIdentity.provider))
        .order_by(ExternalIdentity.created_at)
    )
    return list(rows.scalars().all())


async def count_for_provider(db: AsyncSession, provider_id: int) -> int:
    """Сколько учётных записей связано с провайдером.

    Нужно перед удалением: администратор должен понимать, скольким людям он
    закрывает вход.
    """
    total = await db.scalar(
        select(func.count())
        .select_from(ExternalIdentity)
        .where(ExternalIdentity.provider_id == provider_id)
    )
    return int(total or 0)
