"""Подписки внешних систем на события заявок.

Раздел целиком закрыт ролью администратора: подписка — это канал, по которому
данные заявок уходят наружу, и заводить его вправе не всякий сотрудник.
"""

from __future__ import annotations

from fastapi import APIRouter, status

from app.core.deps import AdminDep, DbDep, PaginationDep
from app.domain.events import SUBSCRIBABLE_EVENTS, TicketEvent
from app.repositories import webhooks as repo
from app.schemas.common import Page
from app.schemas.webhooks import (
    WebhookCreated,
    WebhookIn,
    WebhookOut,
    WebhookSecret,
    WebhookUpdate,
)
from app.services import webhooks as service

router = APIRouter()


@router.get(
    "/events",
    response_model=list[TicketEvent],
    operation_id="listWebhookEvents",
    summary="События, доступные для подписки",
)
async def list_events(_: AdminDep) -> list[TicketEvent]:
    """Вернуть перечень событий, на которые можно подписаться.

    Справочник отдаётся API, а не зашивается в интерфейс: иначе новое событие
    появлялось бы в системе, но не в списке, который видит администратор.
    """
    return sorted(SUBSCRIBABLE_EVENTS)


@router.get(
    "/", response_model=Page[WebhookOut], operation_id="listWebhooks", summary="Список подписок"
)
async def list_webhooks(db: DbDep, page: PaginationDep, _: AdminDep) -> Page[WebhookOut]:
    """Вернуть страницу подписок. Секреты не возвращаются."""
    items, total = await repo.paginate(db, limit=page.limit, offset=page.offset)
    return Page[WebhookOut](
        items=[WebhookOut.of(item) for item in items],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/",
    response_model=WebhookCreated,
    status_code=status.HTTP_201_CREATED,
    operation_id="createWebhook",
    summary="Создать подписку",
)
async def create_webhook(payload: WebhookIn, db: DbDep, _: AdminDep) -> WebhookCreated:
    """Создать подписку и получить секрет подписи.

    Секрет показывается единственный раз — сохраните его на стороне получателя
    сразу. Забытый секрет не восстанавливается, а заменяется ротацией.
    """
    endpoint, secret = await service.create(db, payload)
    return WebhookCreated(**WebhookOut.of(endpoint).model_dump(), secret=secret)


@router.get(
    "/{endpoint_id}",
    response_model=WebhookOut,
    operation_id="getWebhook",
    summary="Подписка по идентификатору",
)
async def get_webhook(endpoint_id: int, db: DbDep, _: AdminDep) -> WebhookOut:
    """Вернуть подписку."""
    return WebhookOut.of(await service.get_or_404(db, endpoint_id))


@router.patch(
    "/{endpoint_id}",
    response_model=WebhookOut,
    operation_id="updateWebhook",
    summary="Изменить подписку",
)
async def update_webhook(
    endpoint_id: int, payload: WebhookUpdate, db: DbDep, _: AdminDep
) -> WebhookOut:
    """Изменить подписку. Переданный список событий заменяет прежний целиком."""
    return WebhookOut.of(await service.update(db, endpoint_id, payload))


@router.post(
    "/{endpoint_id}/secret",
    response_model=WebhookSecret,
    operation_id="rotateWebhookSecret",
    summary="Сменить секрет подписи",
)
async def rotate_secret(endpoint_id: int, db: DbDep, _: AdminDep) -> WebhookSecret:
    """Сгенерировать новый секрет подписи.

    Смена мгновенная: следующее же уведомление уйдёт с новой подписью, поэтому
    получателя нужно предупредить заранее.
    """
    return WebhookSecret(secret=await service.rotate_secret(db, endpoint_id))


@router.delete(
    "/{endpoint_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteWebhook",
    summary="Удалить подписку",
)
async def delete_webhook(endpoint_id: int, db: DbDep, _: AdminDep) -> None:
    """Удалить подписку вместе со всеми её событиями."""
    await service.delete(db, endpoint_id)
