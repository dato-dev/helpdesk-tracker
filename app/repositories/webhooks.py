"""Доступ к данным подписок внешних систем на события заявок."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.db.models import WebhookEndpoint, WebhookSubscription

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.domain.events import TicketEvent


async def get(db: AsyncSession, endpoint_id: int) -> WebhookEndpoint | None:
    """Найти подписку по идентификатору вместе с перечнем событий."""
    rows = await db.execute(
        select(WebhookEndpoint)
        .where(WebhookEndpoint.id == endpoint_id)
        .options(selectinload(WebhookEndpoint.subscriptions))
    )
    return rows.scalars().first()


async def get_by_name(db: AsyncSession, name: str) -> WebhookEndpoint | None:
    """Найти подписку по имени."""
    rows = await db.execute(select(WebhookEndpoint).where(WebhookEndpoint.name == name))
    return rows.scalars().first()


async def paginate(
    db: AsyncSession, *, limit: int, offset: int
) -> tuple[list[WebhookEndpoint], int]:
    """Вернуть страницу подписок и их общее число."""
    total = await db.scalar(select(func.count()).select_from(WebhookEndpoint))
    rows = await db.execute(
        select(WebhookEndpoint)
        .options(selectinload(WebhookEndpoint.subscriptions))
        .order_by(WebhookEndpoint.name)
        .offset(offset)
        .limit(limit)
    )
    return list(rows.scalars().all()), int(total or 0)


async def active_for_event(db: AsyncSession, event: TicketEvent) -> list[WebhookEndpoint]:
    """Вернуть активные подписки, ожидающие это событие.

    Отбор выполняется запросом, а не фильтрацией в приложении: подписок может
    быть сколько угодно, а событий — по нескольку на каждое действие
    пользователя.
    """
    rows = await db.execute(
        select(WebhookEndpoint)
        .join(WebhookSubscription, WebhookSubscription.endpoint_id == WebhookEndpoint.id)
        .where(WebhookSubscription.event == event, WebhookEndpoint.is_active.is_(True))
        .order_by(WebhookEndpoint.id)
    )
    return list(rows.scalars().all())
