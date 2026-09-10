"""Доступ к привязкам учётных записей к внешним собеседникам."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.db.models import ChannelLink

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.domain.channels import ChannelKind


async def get_link(db: AsyncSession, channel: ChannelKind, external_id: str) -> ChannelLink | None:
    """Найти привязку по идентификатору собеседника вместе с учётной записью.

    Учётная запись подгружается сразу: связь без неё бесполезна, а обращение к
    ``lazy="raise"`` стало бы ошибкой.
    """
    rows = await db.execute(
        select(ChannelLink)
        .where(ChannelLink.channel == channel, ChannelLink.external_id == external_id)
        .options(selectinload(ChannelLink.user))
    )
    return rows.scalars().first()


async def list_for_user(db: AsyncSession, user_id: UUID) -> list[ChannelLink]:
    """Вернуть привязки пользователя."""
    rows = await db.execute(
        select(ChannelLink).where(ChannelLink.user_id == user_id).order_by(ChannelLink.created_at)
    )
    return list(rows.scalars().all())


async def links_for_users(
    db: AsyncSession, channel: ChannelKind, user_ids: list[UUID]
) -> list[ChannelLink]:
    """Вернуть привязки указанных пользователей в одном канале.

    Нужна доставке уведомлений: адресатов у события несколько, и запрашивать
    привязку по одному значило бы столько же обращений к базе.
    """
    if not user_ids:
        return []
    rows = await db.execute(
        select(ChannelLink).where(ChannelLink.channel == channel, ChannelLink.user_id.in_(user_ids))
    )
    return list(rows.scalars().all())
