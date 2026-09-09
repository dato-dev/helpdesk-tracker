"""Доступ к данным заявок, комментариев и журнала изменений."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.db.models import Comment, Ticket, TicketHistory

# Связи объявлены с lazy="raise": случайная ленивая подгрузка в асинхронном
# коде падает с MissingGreenlet, поэтому загрузка обязана быть явной.
# selectinload делает один дополнительный запрос на связь независимо от числа
# строк — в отличие от ленивой загрузки, дающей N+1 (DATA-06).
_WITH_RELATIONS = (
    selectinload(Ticket.status),
    selectinload(Ticket.priority),
    selectinload(Ticket.category),
    selectinload(Ticket.sla_policy),
    selectinload(Ticket.requester),
    selectinload(Ticket.assignee),
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession


def _scoped(requester_id: UUID | None) -> Select[tuple[Ticket]]:
    """Базовый запрос с ограничением по заявителю.

    ``None`` означает «без ограничения» — так выбирают сотрудники поддержки.
    """
    statement = select(Ticket)
    if requester_id is not None:
        statement = statement.where(Ticket.requester_id == requester_id)
    return statement


async def get(db: AsyncSession, ticket_id: int) -> Ticket | None:
    """Найти заявку по идентификатору вместе со связанными объектами."""
    rows = await db.execute(select(Ticket).where(Ticket.id == ticket_id).options(*_WITH_RELATIONS))
    return rows.scalars().first()


async def search(
    db: AsyncSession,
    *,
    requester_id: UUID | None,
    query: str | None,
    priority_id: int | None,
    status_id: int | None,
    limit: int,
    offset: int,
) -> tuple[list[Ticket], int]:
    """Вернуть страницу заявок и общее число подходящих записей.

    Счётчик считается отдельным запросом по тем же условиям: без него клиент не
    может построить навигацию (ARCH-08).
    """
    statement = _scoped(requester_id)
    if query:
        pattern = f"%{query}%"
        statement = statement.where(Ticket.subject.ilike(pattern) | Ticket.body.ilike(pattern))
    if priority_id is not None:
        statement = statement.where(Ticket.priority_id == priority_id)
    if status_id is not None:
        statement = statement.where(Ticket.status_id == status_id)

    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await db.execute(
        statement.options(*_WITH_RELATIONS)
        .order_by(Ticket.created_at.desc(), Ticket.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return list(rows.scalars().all()), int(total or 0)


async def add(db: AsyncSession, ticket: Ticket) -> Ticket:
    """Сохранить новую заявку и вернуть её со связанными объектами."""
    db.add(ticket)
    await db.commit()
    return await _reload(db, ticket)


async def save(db: AsyncSession, ticket: Ticket) -> Ticket:
    """Зафиксировать изменения заявки."""
    await db.commit()
    return await _reload(db, ticket)


async def _reload(db: AsyncSession, ticket: Ticket) -> Ticket:
    """Перечитать заявку со связями после записи.

    ``refresh`` обновил бы только колонки: связи остались бы незагруженными, а
    lazy="raise" превратил бы обращение к ним в ошибку при сериализации.
    """
    await db.refresh(ticket)
    loaded = await get(db, ticket.id)
    if loaded is None:  # pragma: no cover — запись только что зафиксирована
        raise RuntimeError("Заявка исчезла сразу после сохранения")
    return loaded


async def remove(db: AsyncSession, ticket: Ticket) -> None:
    """Удалить заявку."""
    await db.delete(ticket)
    await db.commit()


async def list_comments(
    db: AsyncSession, ticket_id: int, *, include_internal: bool
) -> list[Comment]:
    """Вернуть комментарии заявки.

    Внутренние заметки исключаются для заявителя: раньше он получал их вместе с
    остальными (SEC-12).
    """
    statement = select(Comment).where(Comment.ticket_id == ticket_id)
    if not include_internal:
        statement = statement.where(Comment.is_internal.is_(False))
    rows = await db.execute(statement.order_by(Comment.created_at.asc(), Comment.id.asc()))
    return list(rows.scalars().all())


async def get_comment(db: AsyncSession, comment_id: int) -> Comment | None:
    """Найти комментарий по идентификатору."""
    return await db.get(Comment, comment_id)


async def list_history(db: AsyncSession, ticket_id: int) -> list[TicketHistory]:
    """Вернуть журнал изменений заявки."""
    rows = await db.execute(
        select(TicketHistory)
        .where(TicketHistory.ticket_id == ticket_id)
        .order_by(TicketHistory.created_at.asc(), TicketHistory.id.asc())
    )
    return list(rows.scalars().all())
