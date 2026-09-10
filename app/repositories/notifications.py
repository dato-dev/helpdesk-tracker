"""Доступ к очереди уведомлений.

Здесь живёт захват уведомления в работу — единственное место, где решается, кто
из воркеров его отправит. Захват выполняется одним UPDATE с условием на текущий
статус: это операция сравнения-и-замены, и выигрывает ровно один процесс,
сколько бы реплик ни вынуло из Valkey один и тот же идентификатор.

Альтернатива — ``SELECT ... FOR UPDATE`` — потребовала бы держать транзакцию
открытой всё время отправки, то есть десяток секунд ожидания SMTP-сервера на
каждое письмо.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import func, or_, select, update

from app.core.clock import utcnow
from app.db.models import Notification
from app.domain.notifications import CLAIMABLE_STATUSES, NotificationStatus

if TYPE_CHECKING:
    from datetime import datetime, timedelta

    from sqlalchemy import CursorResult
    from sqlalchemy.ext.asyncio import AsyncSession


async def add(db: AsyncSession, notification: Notification) -> Notification:
    """Сохранить уведомление в очереди."""
    db.add(notification)
    await db.commit()
    await db.refresh(notification)
    return notification


async def add_many(db: AsyncSession, notifications: list[Notification]) -> list[Notification]:
    """Сохранить пачку уведомлений одной транзакцией.

    Одно событие порождает письмо заявителю и по webhook на каждую подписку.
    Отдельные коммиты означали бы, что часть уведомлений уже видна воркеру,
    когда остальные ещё не записаны.
    """
    if not notifications:
        return []
    db.add_all(notifications)
    await db.commit()
    for notification in notifications:
        await db.refresh(notification)
    return notifications


async def get(db: AsyncSession, notification_id: int) -> Notification | None:
    """Найти уведомление по идентификатору."""
    return await db.get(Notification, notification_id)


async def claim(db: AsyncSession, notification_id: int) -> Notification | None:
    """Забрать уведомление в работу.

    ``None`` означает «занято или уже обработано»: другой воркер опередил, либо
    уведомление доставлено. Это штатный исход, а не ошибка — идентификатор мог
    попасть в очередь дважды после восстановления.
    """
    now = utcnow()
    # execute объявлен возвращающим Result: число затронутых строк есть только у
    # CursorResult, который приходит на DML.
    result = cast(
        "CursorResult[Any]",
        await db.execute(
            update(Notification)
            .where(
                Notification.id == notification_id,
                Notification.status.in_(CLAIMABLE_STATUSES),
            )
            .values(
                status=NotificationStatus.SENDING,
                attempts=Notification.attempts + 1,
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
    return await db.get(Notification, notification_id, populate_existing=True)


async def mark_sent(db: AsyncSession, notification: Notification) -> None:
    """Отметить уведомление доставленным."""
    notification.status = NotificationStatus.SENT
    notification.error = None
    notification.next_attempt_at = None
    notification.updated_at = utcnow()
    await db.commit()


async def mark_retry(
    db: AsyncSession, notification: Notification, *, next_attempt_at: datetime, error: str
) -> None:
    """Отложить уведомление до следующей попытки."""
    notification.status = NotificationStatus.ERROR
    notification.error = error
    notification.next_attempt_at = next_attempt_at
    notification.updated_at = utcnow()
    await db.commit()


async def mark_dead(db: AsyncSession, notification: Notification, *, error: str) -> None:
    """Признать уведомление недоставляемым.

    Запись остаётся в базе: недоставленное уведомление важнее доставленного, и
    удалять его — значит скрывать факт, что получатель ничего не узнал.
    """
    notification.status = NotificationStatus.DEAD
    notification.error = error
    notification.next_attempt_at = None
    notification.updated_at = utcnow()
    await db.commit()


async def reclaim_stuck(db: AsyncSession, *, claim_timeout: timedelta) -> list[int]:
    """Вернуть в очередь уведомления, зависшие в состоянии отправки.

    Процесс, взявший уведомление в работу, мог умереть между захватом и
    фиксацией результата. Без этого прохода такое уведомление осталось бы в
    ``sending`` навсегда: захват его больше не выберет.
    """
    now = utcnow()
    cutoff = now - claim_timeout
    rows = await db.execute(
        select(Notification.id).where(
            Notification.status == NotificationStatus.SENDING,
            Notification.updated_at < cutoff,
        )
    )
    stuck = list(rows.scalars().all())
    if not stuck:
        return []

    await db.execute(
        update(Notification)
        .where(Notification.id.in_(stuck))
        .values(status=NotificationStatus.QUEUED, updated_at=now)
    )
    await db.commit()
    return stuck


async def pending_ids(db: AsyncSession, *, stale_after: timedelta, limit: int) -> list[int]:
    """Найти уведомления, которые ждут отправки, но не значатся в очереди.

    Между записью в базу и постановкой в Valkey нет общей транзакции: Valkey мог
    быть недоступен ровно в этот момент, и уведомление осталось бы лежать
    навсегда. Проход подбирает такие «осиротевшие» записи.

    Отбираются только достаточно старые — иначе выбирались бы и те, что были
    поставлены в очередь секунду назад и ждут своей очереди штатно.
    """
    now = utcnow()
    rows = await db.execute(
        select(Notification.id)
        .where(
            Notification.status.in_(CLAIMABLE_STATUSES),
            Notification.updated_at < now - stale_after,
            or_(Notification.next_attempt_at.is_(None), Notification.next_attempt_at <= now),
        )
        .order_by(Notification.created_at)
        .limit(limit)
    )
    return list(rows.scalars().all())


async def count_by_status(db: AsyncSession, status: NotificationStatus) -> int:
    """Сколько уведомлений находится в указанном состоянии."""
    total = await db.scalar(
        select(func.count()).select_from(Notification).where(Notification.status == status)
    )
    return int(total or 0)
