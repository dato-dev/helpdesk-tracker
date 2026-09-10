"""Доступ к данным заявок, комментариев и журнала изменений."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import selectinload

from app.core.clock import utcnow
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
    selectinload(Ticket.team),
)

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.domain.audit import AuditAction, FieldChange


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
    assignee_id: UUID | None = None,
    team_id: int | None = None,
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
    if assignee_id is not None:
        statement = statement.where(Ticket.assignee_id == assignee_id)
    if team_id is not None:
        statement = statement.where(Ticket.team_id == team_id)

    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await db.execute(
        statement.options(*_WITH_RELATIONS)
        .order_by(Ticket.created_at.desc(), Ticket.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return list(rows.scalars().all()), int(total or 0)


async def get_by_fingerprint(db: AsyncSession, fingerprint: str) -> Ticket | None:
    """Найти инцидент по отпечатку алерта.

    Ключ дедупликации: Alertmanager повторяет сообщение, пока алерт активен, и
    без поиска по отпечатку каждый повтор заводил бы новую заявку.
    """
    rows = await db.execute(
        select(Ticket).where(Ticket.alert_fingerprint == fingerprint).options(*_WITH_RELATIONS)
    )
    return rows.scalars().first()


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


async def list_pending_escalation(
    db: AsyncSession,
    *,
    now: datetime,
    excluded_status_ids: Collection[int],
    limit: int,
) -> Sequence[Ticket]:
    """Найти заявки с наступившим и ещё не зафиксированным нарушением срока.

    Отбор сделан условием запроса, а не перебором всех открытых заявок в
    приложении: воркер проходит по ним раз в минуту, и вычитывать ради этого всю
    таблицу — верный способ положить базу на объёме, при котором система как раз
    и становится нужна.

    Окончательное решение принимает ``domain.tickets.needs_escalation``: запрос
    отбирает кандидатов, а правило остаётся в одном месте и проверяется без базы.
    """
    first_response_due = and_(
        Ticket.first_response_due_at.isnot(None),
        Ticket.first_response_due_at < now,
        Ticket.first_response_breached_at.is_(None),
        Ticket.first_responded_at.is_(None),
    )
    resolution_due = and_(
        Ticket.due_at.isnot(None),
        Ticket.due_at < now,
        Ticket.resolution_breached_at.is_(None),
    )
    rows = await db.execute(
        select(Ticket)
        .where(
            Ticket.status_id.notin_(excluded_status_ids),
            or_(first_response_due, resolution_due),
        )
        .options(*_WITH_RELATIONS)
        .order_by(Ticket.due_at.asc().nulls_last(), Ticket.id.asc())
        .limit(limit)
    )
    return rows.scalars().all()


def build_history(
    ticket_id: int,
    *,
    actor_id: UUID | None,
    action: AuditAction,
    changes: list[FieldChange],
    changeset_id: uuid.UUID | None = None,
    at: datetime | None = None,
) -> list[TicketHistory]:
    """Превратить набор изменений в записи журнала.

    Все записи получают общий ``changeset_id``: по нему видно, что тема и
    приоритет изменились одним запросом, а не двумя подряд. Отметки времени для
    этого не годятся — они отличаются на микросекунды, и порядок между ними не
    гарантирован (DATA-08).

    ``actor_id=None`` означает «изменение внесла система»: так записываются
    эскалации по нарушенному сроку.
    """
    if not changes:
        return []
    batch = changeset_id or uuid.uuid4()
    moment = at or utcnow()
    return [
        TicketHistory(
            ticket_id=ticket_id,
            actor_id=actor_id,
            action=action,
            changeset_id=batch,
            field=change.field,
            old_value=change.old_value,
            new_value=change.new_value,
            created_at=moment,
        )
        for change in changes
    ]


async def record_history(db: AsyncSession, entries: list[TicketHistory]) -> None:
    """Добавить записи журнала в текущую транзакцию.

    Без коммита: журнал обязан фиксироваться той же транзакцией, что и само
    изменение. Отдельный коммит допускал бы состояние, в котором заявка изменена,
    а следа об этом нет, — ровно то, ради чего журнал и ведётся.
    """
    if entries:
        db.add_all(entries)
