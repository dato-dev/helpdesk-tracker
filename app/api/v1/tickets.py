"""Заявки, их переписка и журнал изменений.

Роутер тонкий: разбирает запрос, вызывает сервис, возвращает схему. Бизнес-
правила живут в ``app.services.tickets``, чистые правила предметной области — в
``app.domain.tickets`` (ARCH-01).
"""

from __future__ import annotations

from fastapi import APIRouter, Query, status

from app.core.deps import CurrentUserDep, DbDep, PaginationDep, StaffDep, ValkeyDep
from app.schemas.common import Page
from app.schemas.tickets import (
    CommentCreate,
    CommentOut,
    HistoryOut,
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
    q: str | None = Query(None, description="Поиск по теме и описанию"),
    priority_id: int | None = None,
    status_id: int | None = None,
) -> Page[TicketOut]:
    """Вернуть страницу заявок, доступных текущему пользователю."""
    items, total = await service.search(
        db,
        user,
        query=q,
        priority_id=priority_id,
        status_id=status_id,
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
    ticket_id: int, payload: TicketUpdate, db: DbDep, user: CurrentUserDep
) -> TicketOut:
    """Обновить переданные поля заявки.

    PATCH, а не PUT: схема допускает частичное обновление, а PUT по семантике
    заменяет представление целиком.
    """
    return TicketOut.model_validate(await service.update(db, ticket_id, payload, user))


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
