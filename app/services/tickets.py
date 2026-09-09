"""Бизнес-правила работы с заявками.

Слой не знает об HTTP: он поднимает доменные исключения, которые
``app.core.errors`` превращает в ответы.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from app.core import metrics
from app.core.clock import utcnow
from app.core.errors import NotFoundError, PermissionDeniedError, RuleViolationError
from app.db.models import Comment, Ticket, TicketHistory
from app.domain.tickets import (
    SLA_PAUSED_STATUSES,
    TicketStatusCode,
    allowed_transitions,
    can_transition,
    compute_sla_deadlines,
    is_overdue,
)
from app.repositories import reference as reference_repo
from app.repositories import tickets as tickets_repo
from app.services import events

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.core.deps import CurrentUser
    from app.schemas.tickets import TicketCreate, TicketStatusChange, TicketUpdate


def _scope_for(user: CurrentUser) -> UUID | None:
    """Вернуть ограничение выборки по заявителю.

    Сотрудники поддержки работают со всеми заявками, остальные — только со
    своими.
    """
    return None if user.is_staff else user.id


async def get_visible(db: AsyncSession, ticket_id: int, user: CurrentUser) -> Ticket:
    """Найти заявку с проверкой права её видеть."""
    ticket = await tickets_repo.get(db, ticket_id)
    if ticket is None or (not user.is_staff and ticket.requester_id != user.id):
        raise NotFoundError("Заявка не найдена")
    return ticket


async def search(
    db: AsyncSession,
    user: CurrentUser,
    *,
    query: str | None,
    priority_id: int | None,
    status_id: int | None,
    limit: int,
    offset: int,
) -> tuple[list[Ticket], int]:
    """Вернуть страницу доступных пользователю заявок."""
    return await tickets_repo.search(
        db,
        requester_id=_scope_for(user),
        query=query,
        priority_id=priority_id,
        status_id=status_id,
        limit=limit,
        offset=offset,
    )


async def create(
    db: AsyncSession, valkey: Valkey, payload: TicketCreate, user: CurrentUser
) -> Ticket:
    """Создать заявку от имени текущего пользователя и рассчитать сроки SLA."""
    if await reference_repo.get_priority(db, payload.priority_id) is None:
        raise RuleViolationError("Указан несуществующий приоритет")

    if payload.category_id is not None and (
        await reference_repo.get_category(db, payload.category_id) is None
    ):
        raise RuleViolationError("Указана несуществующая категория")

    status_new = await reference_repo.get_status_by_code(db, TicketStatusCode.NEW)
    if status_new is None:
        raise RuleViolationError("Справочник статусов не заполнен")

    now = utcnow()
    ticket = Ticket(
        subject=payload.subject,
        body=payload.body,
        requester_id=user.id,
        status_id=status_new.id,
        priority_id=payload.priority_id,
        category_id=payload.category_id,
        sla_policy_id=payload.sla_policy_id,
        created_at=now,
        updated_at=now,
    )

    if payload.sla_policy_id is not None:
        policy = await reference_repo.get_sla(db, payload.sla_policy_id)
        if policy is None:
            raise RuleViolationError("Указана несуществующая политика SLA")
        deadlines = compute_sla_deadlines(now, policy.first_response_mins, policy.resolution_mins)
        ticket.first_response_due_at = deadlines.first_response_due_at
        ticket.due_at = deadlines.resolution_due_at

    created = await tickets_repo.add(db, ticket)
    metrics.tickets_created_total.labels(priority=str(payload.priority_id)).inc()
    logger.info(
        "Создана заявка #{ticket_id}",
        ticket_id=created.id,
        priority_id=payload.priority_id,
        sla_policy_id=payload.sla_policy_id,
    )
    await events.publish(
        valkey,
        events.build(
            events.TICKET_CREATED,
            ticket_id=created.id,
            requester_id=created.requester_id,
            actor_id=user.id,
        ),
    )
    return created


async def update(
    db: AsyncSession, ticket_id: int, payload: TicketUpdate, user: CurrentUser
) -> Ticket:
    """Обновить поля заявки.

    ``exclude_unset``: не присланное поле остаётся прежним, а не обнуляется.
    Схема обновления не содержит ни заявителя, ни статуса, поэтому переписать
    их этим вызовом нельзя (SEC-11).
    """
    ticket = await get_visible(db, ticket_id, user)
    changes = payload.model_dump(exclude_unset=True)

    if "priority_id" in changes and (
        await reference_repo.get_priority(db, changes["priority_id"]) is None
    ):
        raise RuleViolationError("Указан несуществующий приоритет")

    for field, value in changes.items():
        setattr(ticket, field, value)
    ticket.updated_at = utcnow()
    return await tickets_repo.save(db, ticket)


async def change_status(
    db: AsyncSession,
    valkey: Valkey,
    ticket_id: int,
    payload: TicketStatusChange,
    user: CurrentUser,
) -> Ticket:
    """Сменить статус заявки с проверкой допустимости перехода.

    Раньше принимался любой ``status_id``: заявка попадала из «Новой» сразу в
    «Решена», минуя работу, или возвращалась из «Закрыта» в «Новая».
    """
    ticket = await get_visible(db, ticket_id, user)

    target = await reference_repo.get_status(db, payload.status_id)
    if target is None:
        raise RuleViolationError("Указан несуществующий статус")

    current = await reference_repo.get_status(db, ticket.status_id)
    if current is None:
        raise RuleViolationError("Текущий статус заявки отсутствует в справочнике")

    if current.id == target.id:
        return ticket

    try:
        current_code = TicketStatusCode(current.code)
        target_code = TicketStatusCode(target.code)
    except ValueError as exc:
        raise RuleViolationError(f"Статус '{exc.args[0]}' не описан в модели переходов") from exc

    if not can_transition(current_code, target_code):
        allowed = ", ".join(sorted(allowed_transitions(current_code)))
        raise RuleViolationError(
            f"Переход '{current_code}' → '{target_code}' недопустим. Разрешены: {allowed}"
        )

    # Просрочка фиксируется в момент перехода: это единственная точка, где
    # заявка гарантированно перечитана и сроки актуальны. Полноценный контроль
    # фоном — задача M10 вместе с воркером эскалации.
    if target_code not in SLA_PAUSED_STATUSES:
        now = utcnow()
        if is_overdue(now, ticket.first_response_due_at):
            metrics.sla_breaches_total.labels(kind="first_response").inc()
        if is_overdue(now, ticket.due_at):
            metrics.sla_breaches_total.labels(kind="resolution").inc()

    metrics.ticket_status_transitions_total.labels(
        from_status=current.code, to_status=target.code
    ).inc()
    logger.info(
        "Заявка #{ticket_id}: {old} -> {new}",
        ticket_id=ticket_id,
        old=current.code,
        new=target.code,
    )

    previous = ticket.status_id
    ticket.status_id = target.id
    ticket.updated_at = utcnow()
    db.add(
        TicketHistory(
            ticket_id=ticket_id,
            actor_id=user.id,
            field="status_id",
            old_value=str(previous),
            new_value=str(target.id),
            created_at=utcnow(),
        )
    )
    saved = await tickets_repo.save(db, ticket)
    await events.publish(
        valkey,
        events.build(
            events.TICKET_STATUS_CHANGED,
            ticket_id=ticket_id,
            requester_id=saved.requester_id,
            actor_id=user.id,
            status_id=target.id,
        ),
    )
    return saved


async def delete(db: AsyncSession, ticket_id: int, user: CurrentUser) -> None:
    """Удалить заявку."""
    ticket = await get_visible(db, ticket_id, user)
    await tickets_repo.remove(db, ticket)


async def list_comments(db: AsyncSession, ticket_id: int, user: CurrentUser) -> list[Comment]:
    """Вернуть переписку по заявке с учётом видимости внутренних заметок."""
    await get_visible(db, ticket_id, user)
    return await tickets_repo.list_comments(db, ticket_id, include_internal=user.is_staff)


async def add_comment(
    db: AsyncSession,
    valkey: Valkey,
    ticket_id: int,
    body: str,
    *,
    is_internal: bool,
    user: CurrentUser,
) -> Comment:
    """Добавить комментарий от имени текущего пользователя."""
    ticket = await get_visible(db, ticket_id, user)

    # Заявитель не может создать внутреннюю заметку: он бы записал сообщение,
    # которое затем сам же не увидит, а сотрудники приняли бы его за служебное.
    if is_internal and not user.is_staff:
        raise PermissionDeniedError("Внутренние комментарии доступны только сотрудникам")

    comment = Comment(
        ticket_id=ticket_id,
        author_id=user.id,
        body=body,
        is_internal=is_internal,
        created_at=utcnow(),
    )
    db.add(comment)
    db.add(
        TicketHistory(
            ticket_id=ticket_id,
            actor_id=user.id,
            field="comment",
            old_value=None,
            new_value="added",
            created_at=utcnow(),
        )
    )
    await db.commit()
    await db.refresh(comment)
    await events.publish(
        valkey,
        events.build(
            events.TICKET_COMMENT_ADDED,
            ticket_id=ticket_id,
            requester_id=ticket.requester_id,
            actor_id=user.id,
            is_internal=is_internal,
            comment_id=comment.id,
        ),
    )
    return comment


async def delete_comment(db: AsyncSession, comment_id: int, user: CurrentUser) -> None:
    """Удалить свой комментарий. Администратор может удалить любой."""
    comment = await tickets_repo.get_comment(db, comment_id)
    if comment is None:
        raise NotFoundError("Комментарий не найден")
    if comment.author_id != user.id and not user.is_admin:
        raise PermissionDeniedError("Можно удалять только свои комментарии")
    await db.delete(comment)
    await db.commit()


async def list_history(db: AsyncSession, ticket_id: int, user: CurrentUser) -> list[TicketHistory]:
    """Вернуть журнал изменений доступной пользователю заявки."""
    await get_visible(db, ticket_id, user)
    return await tickets_repo.list_history(db, ticket_id)
