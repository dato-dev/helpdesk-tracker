"""Заявки, их переписка и журнал изменений.

Роутер тонкий: разбирает запрос, вызывает сервис, возвращает схему. Бизнес-
правила живут в ``app.services.tickets``, чистые правила предметной области — в
``app.domain.tickets`` (ARCH-01).
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status

from app.core.deps import CurrentUserDep, DbDep, PaginationDep, StaffDep, ValkeyDep
from app.schemas.common import Page
from app.schemas.tickets import (
    CommentCreate,
    CommentOut,
    HistoryOut,
    TicketAssign,
    TicketCreate,
    TicketOut,
    TicketStatusChange,
    TicketUpdate,
)
from app.services import tickets as service

router = APIRouter()


@router.get(
    "/",
    response_model=Page[TicketOut],
    operation_id="listTickets",
    summary="Список доступных заявок",
)
async def list_tickets(
    db: DbDep,
    user: CurrentUserDep,
    page: PaginationDep,
    q: Annotated[str | None, Query(description="Поиск по теме и описанию")] = None,
    priority_id: Annotated[int | None, Query(description="Фильтр по приоритету")] = None,
    status_id: Annotated[int | None, Query(description="Фильтр по статусу")] = None,
    assignee_id: Annotated[UUID | None, Query(description="Фильтр по исполнителю")] = None,
    team_id: Annotated[int | None, Query(description="Очередь команды")] = None,
) -> Page[TicketOut]:
    """Вернуть страницу заявок, доступных текущему пользователю.

    Роль ``user`` видит только свои заявки: фильтры сужают эту выборку, но
    расширить её не могут.
    """
    items, total = await service.search(
        db,
        user,
        query=q,
        priority_id=priority_id,
        status_id=status_id,
        assignee_id=assignee_id,
        team_id=team_id,
        limit=page.limit,
        offset=page.offset,
    )
    return Page[TicketOut](
        items=[TicketOut.model_validate(item) for item in items],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/",
    response_model=TicketOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createTicket",
    summary="Создать заявку",
)
async def create_ticket(
    payload: TicketCreate, db: DbDep, valkey: ValkeyDep, user: CurrentUserDep
) -> TicketOut:
    """Создать заявку от имени текущего пользователя."""
    return TicketOut.model_validate(await service.create(db, valkey, payload, user))


@router.get(
    "/{ticket_id}",
    response_model=TicketOut,
    operation_id="getTicket",
    summary="Заявка по идентификатору",
)
async def get_ticket(ticket_id: int, db: DbDep, user: CurrentUserDep) -> TicketOut:
    """Вернуть заявку, если она доступна пользователю."""
    return TicketOut.model_validate(await service.get_visible(db, ticket_id, user))


@router.patch(
    "/{ticket_id}",
    response_model=TicketOut,
    operation_id="updateTicket",
    summary="Изменить поля заявки",
)
async def update_ticket(
    ticket_id: int, payload: TicketUpdate, db: DbDep, valkey: ValkeyDep, user: CurrentUserDep
) -> TicketOut:
    """Обновить переданные поля заявки.

    PATCH, а не PUT: схема допускает частичное обновление, а PUT по семантике
    заменяет представление целиком.

    Каждое изменённое поле попадает в журнал заявки отдельной записью с общим
    идентификатором пакета правок (DATA-08).
    """
    return TicketOut.model_validate(await service.update(db, valkey, ticket_id, payload, user))


@router.patch(
    "/{ticket_id}/assign",
    response_model=TicketOut,
    operation_id="assignTicket",
    summary="Назначить исполнителя",
)
async def assign_ticket(
    ticket_id: int, payload: TicketAssign, db: DbDep, valkey: ValkeyDep, user: StaffDep
) -> TicketOut:
    """Назначить или снять исполнителя заявки.

    Доступно только сотрудникам поддержки: заявитель не должен распоряжаться
    очередью. Исполнителем может стать лишь активный сотрудник с ролью ``agent``
    или ``admin``.
    """
    return TicketOut.model_validate(await service.assign(db, valkey, ticket_id, payload, user))


@router.delete(
    "/{ticket_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteTicket",
    summary="Удалить заявку",
)
async def delete_ticket(ticket_id: int, db: DbDep, user: StaffDep) -> None:
    """Удалить заявку. Доступно только сотрудникам поддержки."""
    await service.delete(db, ticket_id, user)


@router.patch(
    "/{ticket_id}/status",
    response_model=TicketOut,
    operation_id="changeTicketStatus",
    summary="Сменить статус заявки",
)
async def change_status(
    ticket_id: int, payload: TicketStatusChange, db: DbDep, valkey: ValkeyDep, user: StaffDep
) -> TicketOut:
    """Сменить статус с проверкой допустимости перехода."""
    return TicketOut.model_validate(
        await service.change_status(db, valkey, ticket_id, payload, user)
    )


@router.get(
    "/{ticket_id}/comments",
    response_model=list[CommentOut],
    operation_id="listTicketComments",
    summary="Переписка по заявке",
)
async def list_comments(ticket_id: int, db: DbDep, user: CurrentUserDep) -> list[CommentOut]:
    """Вернуть комментарии заявки с учётом видимости внутренних заметок."""
    comments = await service.list_comments(db, ticket_id, user)
    return [CommentOut.model_validate(item) for item in comments]


@router.post(
    "/{ticket_id}/comments",
    response_model=CommentOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="addTicketComment",
    summary="Добавить комментарий",
)
async def add_comment(
    ticket_id: int, payload: CommentCreate, db: DbDep, valkey: ValkeyDep, user: CurrentUserDep
) -> CommentOut:
    """Добавить комментарий от имени текущего пользователя."""
    comment = await service.add_comment(
        db, valkey, ticket_id, payload.body, is_internal=payload.is_internal, user=user
    )
    return CommentOut.model_validate(comment)


@router.get(
    "/{ticket_id}/history",
    response_model=list[HistoryOut],
    operation_id="listTicketHistory",
    summary="Журнал изменений заявки",
)
async def list_history(ticket_id: int, db: DbDep, user: CurrentUserDep) -> list[HistoryOut]:
    """Вернуть журнал изменений доступной пользователю заявки."""
    entries = await service.list_history(db, ticket_id, user)
    return [HistoryOut.model_validate(item) for item in entries]
