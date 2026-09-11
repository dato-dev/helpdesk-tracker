"""Журнал разобранных входящих писем."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from app.db.models import InboundEmail, Notification

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


async def seen(db: AsyncSession, message_id: str) -> bool:
    """Проверить, разбиралось ли письмо раньше.

    Почтовый сервер выдаёт письмо повторно, если разбор оборвался между
    обработкой и пометкой о прочтении. Без этой проверки ответ попадал бы в
    заявку дважды.
    """
    return await db.get(InboundEmail, message_id) is not None


async def record(
    db: AsyncSession,
    *,
    message_id: str,
    sender: str | None,
    ticket_id: int | None = None,
    comment_id: int | None = None,
    skipped_reason: str | None = None,
) -> None:
    """Записать письмо в журнал.

    Записываются и пропущенные: иначе автоответ, приходящий каждый час, каждый
    раз разбирался бы заново, а разбираться в нём нечему.
    """
    db.add(
        InboundEmail(
            message_id=message_id[:512],
            sender=(sender or "")[:255] or None,
            ticket_id=ticket_id,
            comment_id=comment_id,
            skipped_reason=skipped_reason,
        )
    )
    await db.commit()


async def ticket_for_notifications(db: AsyncSession, notification_ids: list[int]) -> int | None:
    """Найти заявку по номерам наших исходящих уведомлений.

    Связь ответа с заявкой идёт через ``Message-ID``, который мы проставили в
    уведомлении, а не через тему письма: тему пользователи правят, переводят, а
    клиенты дописывают «Re:» на своём языке.
    """
    if not notification_ids:
        return None
    rows = await db.execute(
        select(Notification.ticket_id)
        .where(Notification.id.in_(notification_ids), Notification.ticket_id.isnot(None))
        .order_by(Notification.id.desc())
    )
    return rows.scalars().first()
