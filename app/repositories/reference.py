"""Доступ к справочникам и очереди уведомлений."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from app.db.models import Category, Notification, Priority, SLAPolicy, TicketStatus
from app.domain.notifications import NotificationStatus

if TYPE_CHECKING:
    from collections.abc import Collection

    from sqlalchemy.ext.asyncio import AsyncSession


async def get_status(db: AsyncSession, status_id: int) -> TicketStatus | None:
    """Найти статус по идентификатору."""
    return await db.get(TicketStatus, status_id)


async def get_status_by_code(db: AsyncSession, code: str) -> TicketStatus | None:
    """Найти статус по коду."""
    rows = await db.execute(select(TicketStatus).where(TicketStatus.code == code))
    return rows.scalars().first()


async def list_statuses(db: AsyncSession) -> list[TicketStatus]:
    """Вернуть все статусы. Справочник мал и не требует пагинации."""
    rows = await db.execute(select(TicketStatus).order_by(TicketStatus.id))
    return list(rows.scalars().all())


async def status_ids_for_codes(db: AsyncSession, codes: Collection[str]) -> list[int]:
    """Перевести коды статусов в идентификаторы.

    Правила предметной области оперируют кодами (``closed``), а колонка заявки
    хранит идентификатор, и он зависит от порядка строк справочника на
    конкретном стенде. Перевод выполняется здесь, а не зашивается константой.
    """
    rows = await db.execute(select(TicketStatus.id).where(TicketStatus.code.in_(codes)))
    return list(rows.scalars().all())


async def get_priority(db: AsyncSession, priority_id: int) -> Priority | None:
    """Найти приоритет по идентификатору."""
    return await db.get(Priority, priority_id)


async def list_priorities(db: AsyncSession) -> list[Priority]:
    """Вернуть все приоритеты."""
    rows = await db.execute(select(Priority).order_by(Priority.weight))
    return list(rows.scalars().all())


async def get_category(db: AsyncSession, category_id: int) -> Category | None:
    """Найти категорию по идентификатору."""
    return await db.get(Category, category_id)


async def get_category_by_name(db: AsyncSession, name: str) -> Category | None:
    """Найти категорию по имени."""
    rows = await db.execute(select(Category).where(Category.name == name))
    return rows.scalars().first()


async def list_categories(db: AsyncSession) -> list[Category]:
    """Вернуть все категории."""
    rows = await db.execute(select(Category).order_by(Category.name))
    return list(rows.scalars().all())


async def get_sla(db: AsyncSession, sla_id: int) -> SLAPolicy | None:
    """Найти политику SLA по идентификатору."""
    return await db.get(SLAPolicy, sla_id)


async def get_sla_by_name(db: AsyncSession, name: str) -> SLAPolicy | None:
    """Найти политику SLA по имени."""
    rows = await db.execute(select(SLAPolicy).where(SLAPolicy.name == name))
    return rows.scalars().first()


async def list_sla(db: AsyncSession) -> list[SLAPolicy]:
    """Вернуть все политики SLA."""
    rows = await db.execute(select(SLAPolicy).order_by(SLAPolicy.name))
    return list(rows.scalars().all())


async def count_queued_notifications(db: AsyncSession) -> int:
    """Сколько уведомлений ждёт отправки.

    Растущая очередь означает, что воркер не справляется или упал; по одним
    метрикам HTTP это не видно — приём заявок продолжает работать.
    """
    total = await db.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.status == NotificationStatus.QUEUED)
    )
    return int(total or 0)


async def paginate_notifications(
    db: AsyncSession, *, status: str | None, limit: int, offset: int
) -> tuple[list[Notification], int]:
    """Вернуть страницу уведомлений и общее число подходящих записей."""
    statement = select(Notification)
    if status:
        statement = statement.where(Notification.status == status)
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await db.execute(
        statement.order_by(Notification.created_at.desc(), Notification.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return list(rows.scalars().all()), int(total or 0)


async def persist(db: AsyncSession, entity: Any) -> Any:
    """Сохранить объект справочника и вернуть его обновлённым."""
    db.add(entity)
    await db.commit()
    await db.refresh(entity)
    return entity


async def commit(db: AsyncSession, entity: Any) -> Any:
    """Зафиксировать изменения объекта."""
    await db.commit()
    await db.refresh(entity)
    return entity


async def delete(db: AsyncSession, entity: Any) -> None:
    """Удалить объект."""
    await db.delete(entity)
    await db.commit()
