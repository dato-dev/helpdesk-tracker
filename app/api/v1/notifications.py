"""Очередь исходящих уведомлений.

Сейчас эндпоинты только ставят записи в очередь и показывают её. Воркер,
который эту очередь разбирает и отправляет письма и вебхуки, появляется в M10
(ARCH-06).
"""

from __future__ import annotations

from fastapi import APIRouter, status

from app.core.deps import DbDep, PaginationDep, StaffDep
from app.db.models import Notification
from app.repositories import reference as repo
from app.schemas.common import Page
from app.schemas.reference import NotificationIn, NotificationOut

router = APIRouter()


@router.get(
    "/",
    response_model=Page[NotificationOut],
    operation_id="listNotifications",
    summary="Очередь уведомлений",
)
async def list_notifications(
    db: DbDep, page: PaginationDep, _: StaffDep, status_filter: str | None = None
) -> Page[NotificationOut]:
    """Вернуть страницу уведомлений.

    Раньше выдача была ограничена жёстко зашитым ``limit(200)`` без возможности
    посмотреть остальное (ARCH-08).
    """
    items, total = await repo.paginate_notifications(
        db, status=status_filter, limit=page.limit, offset=page.offset
    )
    return Page[NotificationOut](
        items=[NotificationOut.model_validate(item) for item in items],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/",
    response_model=NotificationOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="queueNotification",
    summary="Поставить уведомление в очередь",
)
async def queue_notification(payload: NotificationIn, db: DbDep, _: StaffDep) -> NotificationOut:
    """Поставить уведомление в очередь на отправку."""
    created = await repo.persist(
        db,
        Notification(
            ticket_id=payload.ticket_id,
            channel=payload.channel,
            payload=payload.payload,
            status="queued",
        ),
    )
    return NotificationOut.model_validate(created)
