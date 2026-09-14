"""Доступ к данным связей с трекерами задач (M12)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.core.clock import utcnow
from app.db.models import TicketLink, TrackerConnection, TrackerEvent, TrackerOperation
from app.domain.trackers import CLAIMABLE_OPERATION_STATUSES, LinkState, OperationStatus

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.domain.trackers import LinkKind, OperationKind

# Сколько операций забирать за один проход воркера.
CLAIM_BATCH = 20


# --- Соединения -------------------------------------------------------------- #


def _with_settings() -> tuple[Any, ...]:
    """Догрузить параметры аутентификации вместе с соединением.

    Связь объявлена ``lazy="raise"``: без явной загрузки обращение к ней из
    воркера упало бы не «трекер не настроен», а нечитаемой ошибкой ORM — и уже
    внутри обработки операции.
    """
    return (
        selectinload(TrackerConnection.github),
        selectinload(TrackerConnection.gitlab),
        selectinload(TrackerConnection.jira),
    )


async def get_connection(db: AsyncSession, connection_id: int) -> TrackerConnection | None:
    """Найти соединение по идентификатору."""
    rows = await db.execute(
        select(TrackerConnection)
        .where(TrackerConnection.id == connection_id)
        .options(*_with_settings())
    )
    return rows.scalars().one_or_none()


async def connection_by_code(db: AsyncSession, code: str) -> TrackerConnection | None:
    """Найти соединение по коду из адреса вебхука."""
    rows = await db.execute(
        select(TrackerConnection).where(TrackerConnection.code == code).options(*_with_settings())
    )
    return rows.scalars().one_or_none()


async def list_connections(db: AsyncSession) -> list[TrackerConnection]:
    """Перечислить соединения в порядке создания."""
    rows = await db.execute(
        select(TrackerConnection).order_by(TrackerConnection.id).options(*_with_settings())
    )
    return list(rows.scalars().all())


# --- Связи ------------------------------------------------------------------- #


async def get_link(db: AsyncSession, link_id: int) -> TicketLink | None:
    """Найти связь по идентификатору."""
    return await db.get(TicketLink, link_id)


async def links_for_ticket(db: AsyncSession, ticket_id: int) -> list[TicketLink]:
    """Все связи заявки в порядке создания."""
    rows = await db.execute(
        select(TicketLink).where(TicketLink.ticket_id == ticket_id).order_by(TicketLink.id)
    )
    return list(rows.scalars().all())


async def link_by_external(
    db: AsyncSession, connection_id: int, external_id: str
) -> TicketLink | None:
    """Найти связь по идентификатору задачи у трекера.

    Точка входа для вебхука: он называет задачу, а не заявку.
    """
    rows = await db.execute(
        select(TicketLink).where(
            TicketLink.connection_id == connection_id,
            TicketLink.external_id == external_id,
        )
    )
    return rows.scalars().one_or_none()


async def pending_link(db: AsyncSession, ticket_id: int, connection_id: int) -> TicketLink | None:
    """Найти незавершённую связь заявки с этим соединением.

    Защищает от второй кнопки «завести задачу», нажатой, пока первая ещё в
    очереди: без проверки в трекере появилось бы две задачи об одном.
    """
    rows = await db.execute(
        select(TicketLink).where(
            TicketLink.ticket_id == ticket_id,
            TicketLink.connection_id == connection_id,
            TicketLink.state == LinkState.PENDING,
        )
    )
    return rows.scalars().first()


async def create_link(
    db: AsyncSession,
    *,
    ticket_id: int,
    connection_id: int,
    kind: LinkKind,
    created_by: UUID | None,
    external_id: str | None = None,
    url: str | None = None,
    title: str | None = None,
    state: LinkState = LinkState.PENDING,
) -> TicketLink:
    """Завести связь.

    Строка создаётся до обращения к трекеру и служит якорем идемпотентности:
    операция ссылается на неё, и повтор узнаёт уже созданную задачу.
    """
    link = TicketLink(
        ticket_id=ticket_id,
        connection_id=connection_id,
        kind=kind,
        created_by=created_by,
        external_id=external_id,
        url=url,
        title=title,
        state=state,
    )
    db.add(link)
    await db.flush()
    return link


async def attach_issue(
    db: AsyncSession,
    link: TicketLink,
    *,
    external_id: str,
    url: str,
    title: str,
    state: LinkState,
) -> None:
    """Записать в связь созданную или найденную задачу."""
    link.external_id = external_id
    link.url = url
    link.title = title[:255]
    link.state = state
    link.last_synced_at = utcnow()
    await db.commit()


async def update_state(db: AsyncSession, link: TicketLink, state: LinkState) -> None:
    """Обновить известное нам состояние задачи."""
    link.state = state
    link.last_synced_at = utcnow()
    await db.commit()


# --- Операции ---------------------------------------------------------------- #


async def enqueue(
    db: AsyncSession, *, link_id: int, kind: OperationKind, payload: str
) -> TrackerOperation:
    """Поставить операцию в очередь."""
    operation = TrackerOperation(link_id=link_id, kind=kind, payload=payload)
    db.add(operation)
    await db.flush()
    return operation


async def claim(db: AsyncSession, operation_id: int) -> TrackerOperation | None:
    """Забрать операцию в работу.

    ``None`` означает «занято или уже выполнено»: другой воркер опередил, либо
    операция завершена. Это штатный исход, а не ошибка — идентификатор мог
    попасть в очередь дважды после восстановления.
    """
    now = utcnow()
    result = cast(
        "CursorResult[Any]",
        await db.execute(
            update(TrackerOperation)
            .where(
                TrackerOperation.id == operation_id,
                TrackerOperation.status.in_(CLAIMABLE_OPERATION_STATUSES),
            )
            .values(
                status=OperationStatus.RUNNING,
                attempts=TrackerOperation.attempts + 1,
                updated_at=now,
            )
        ),
    )
    if result.rowcount != 1:
        await db.rollback()
        return None

    await db.commit()
    # populate_existing: объект мог остаться в карте идентичности сессии с
    # прежним статусом, и без перечитывания воркер увидел бы «queued».
    return await db.get(TrackerOperation, operation_id, populate_existing=True)


async def finish(
    db: AsyncSession,
    operation: TrackerOperation,
    status: OperationStatus,
    *,
    error: str | None = None,
    next_attempt_at: datetime | None = None,
) -> None:
    """Записать исход попытки."""
    operation.status = status
    operation.error = error[:500] if error else None
    operation.next_attempt_at = next_attempt_at
    operation.updated_at = utcnow()
    await db.commit()


async def stale_running(db: AsyncSession, older_than: datetime) -> list[int]:
    """Найти операции, зависшие в работе.

    Воркер мог умереть между захватом и записью исхода. Без возврата такие
    операции остались бы в ``running`` навсегда.
    """
    rows = await db.execute(
        select(TrackerOperation.id).where(
            TrackerOperation.status == OperationStatus.RUNNING,
            TrackerOperation.updated_at < older_than,
        )
    )
    return list(rows.scalars().all())


async def reset_to_queued(db: AsyncSession, ids: list[int]) -> None:
    """Вернуть зависшие операции в очередь."""
    if not ids:
        return
    await db.execute(
        update(TrackerOperation)
        .where(TrackerOperation.id.in_(ids))
        .values(status=OperationStatus.QUEUED, updated_at=utcnow())
    )
    await db.commit()


# --- Журнал вебхуков ---------------------------------------------------------- #


async def record_event(
    db: AsyncSession,
    *,
    connection_id: int,
    delivery_id: str,
    event: str,
    skipped_reason: str | None,
) -> bool:
    """Записать разобранный вебхук.

    ``False`` означает «уже разбирали»: трекер повторяет доставку при любом
    сомнении в успехе. Опознаётся повтор нарушением уникальности, а не
    предварительным запросом: между проверкой и вставкой помещается вторая
    доставка.

    Вставка идёт в точке сохранения: откат всей сессии обесценил бы объекты,
    которые вызывающий держит в руках, и следующее же обращение к их полям
    ушло бы в базу за пределами асинхронного контекста.
    """
    try:
        async with db.begin_nested():
            db.add(
                TrackerEvent(
                    connection_id=connection_id,
                    delivery_id=delivery_id,
                    event=event[:64],
                    skipped_reason=skipped_reason,
                )
            )
            await db.flush()
    except IntegrityError:
        return False

    await db.commit()
    return True
