"""Воркер приёма почты (M13).

Расписание и разбор отказов; сама логика превращения письма в заявку живёт в
``services.inbox``.

Письмо помечается прочитанным только после разбора и только если разбор
завершился. Оборвавшийся проход оставит его непрочитанным, сервер выдаст его
снова, а от второй заявки защитит журнал разобранных писем.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from app.core.config import settings
from app.integrations.imap import ImapClient, ImapError
from app.services import inbox as service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

# Исходы, при которых письмо разобрано и возвращаться к нему незачем.
_HANDLED = frozenset(
    {
        service.Outcome.TICKET,
        service.Outcome.COMMENT,
        service.Outcome.DUPLICATE,
        service.Outcome.AUTOMATIC,
        service.Outcome.NO_SENDER,
        service.Outcome.UNVERIFIED,
        service.Outcome.UNKNOWN_SENDER,
    }
)


async def fetch_once(db: AsyncSession, valkey: Valkey) -> service.InboxReport:
    """Выполнить один проход по ящику."""
    if not settings.inbox_enabled:
        return service.InboxReport()

    client = ImapClient(settings)
    try:
        messages = await client.fetch(settings.INBOX_BATCH_SIZE)
    except ImapError as exc:
        # Недоступность ящика не должна ронять воркер: остальные циклы —
        # доставка уведомлений и контроль сроков — к почте отношения не имеют.
        logger.warning("Ящик недоступен: {reason}", reason=exc)
        return service.InboxReport(failed=1)

    tickets = comments = skipped = failed = 0
    handled: list[str] = []

    for message in messages:
        try:
            outcome = await service.process(db, valkey, message)
        except Exception:
            # Одно испорченное письмо не должно останавливать разбор остальных.
            # Прочитанным оно не помечается: разберём при следующем проходе,
            # когда причина, возможно, устранится.
            logger.exception("Письмо не разобрано")
            await db.rollback()
            failed += 1
            continue

        if outcome is service.Outcome.TICKET:
            tickets += 1
        elif outcome is service.Outcome.COMMENT:
            comments += 1
        else:
            skipped += 1

        if outcome in _HANDLED:
            handled.append(message.uid)

    await client.mark_seen(handled)
    if messages:
        logger.info(
            "Ящик разобран: заявок {tickets}, комментариев {comments}, пропущено {skipped}",
            tickets=tickets,
            comments=comments,
            skipped=skipped,
        )
    return service.InboxReport(tickets=tickets, comments=comments, skipped=skipped, failed=failed)
