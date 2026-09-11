"""Приём заявок по электронной почте (M13).

Письмо на служебный адрес становится заявкой, ответ на уведомление —
комментарием к ней. Порядок проверок здесь важнее самого разбора: каждая
отсекает случай, в котором заявка не должна появиться.

1. **Повтор.** Почтовый сервер выдаёт письмо заново, если разбор оборвался
   между обработкой и пометкой о прочтении.
2. **Автомат.** Автоответчик на той стороне отвечает на наше уведомление; наш
   ответ вызовет следующий автоответ, и так до исчерпания квоты.
3. **Подлинность отправителя.** Адрес в ``From`` подделывается тривиально;
   вердикт SPF и DKIM проставляет принимающий MTA, у него для этого есть и
   адрес источника, и время.
4. **Связь с заявкой.** По ``Message-ID`` нашего уведомления, а не по теме:
   тему правят, переводят и дополняют префиксами.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from loguru import logger

from app.core import metrics
from app.core.config import settings
from app.core.errors import DomainError
from app.domain import mail
from app.domain.channels import TicketSource
from app.repositories import inbound as repo
from app.services import intake

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.integrations.imap import InboundMessage


class Outcome(StrEnum):
    """Что случилось с письмом."""

    TICKET = "ticket"
    COMMENT = "comment"
    DUPLICATE = "duplicate"
    AUTOMATIC = "automatic"
    NO_SENDER = "no_sender"
    UNVERIFIED = "unverified"
    UNKNOWN_SENDER = "unknown_sender"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class InboxReport:
    """Итог разбора пачки писем."""

    tickets: int = 0
    comments: int = 0
    skipped: int = 0
    failed: int = 0

    @property
    def handled(self) -> int:
        """Сколько писем разобрано без отказа."""
        return self.tickets + self.comments + self.skipped


async def process(db: AsyncSession, valkey: Valkey, message: InboundMessage) -> Outcome:
    """Разобрать одно письмо."""
    if await repo.seen(db, message.message_id):
        return Outcome.DUPLICATE

    if mail.is_automatic(message.headers):
        await repo.record(
            db,
            message_id=message.message_id,
            sender=message.sender,
            skipped_reason=Outcome.AUTOMATIC,
        )
        logger.info("Письмо пропущено: отправлено автоматом")
        return Outcome.AUTOMATIC

    sender = mail.sender_address(message.sender)
    if sender is None:
        await repo.record(
            db,
            message_id=message.message_id,
            sender=message.sender,
            skipped_reason=Outcome.NO_SENDER,
        )
        return Outcome.NO_SENDER

    if settings.INBOX_REQUIRE_AUTHENTICATED_SENDER:
        verdict = mail.authentication_passed(message.authentication_results)
        if verdict is not True:
            # None означает «заголовка нет», то есть перед ящиком не стоит MTA,
            # который бы проверял. При включённом требовании это равносильно
            # отказу: иначе настройка ничего не гарантировала бы.
            await repo.record(
                db,
                message_id=message.message_id,
                sender=sender,
                skipped_reason=Outcome.UNVERIFIED,
            )
            logger.warning("Письмо пропущено: отправитель не подтверждён")
            return Outcome.UNVERIFIED

    ticket_id = await repo.ticket_for_notifications(
        db, mail.extract_notification_ids(message.in_reply_to, message.references)
    )
    body = mail.strip_quoted(message.body)

    return (
        await _reply(db, valkey, message, sender, ticket_id, body)
        if ticket_id is not None
        else await _open(db, valkey, message, sender, body)
    )


async def _reply(
    db: AsyncSession,
    valkey: Valkey,
    message: InboundMessage,
    sender: str,
    ticket_id: int,
    body: str,
) -> Outcome:
    """Добавить ответ к существующей заявке."""
    author = await intake.ensure_user(db, sender, None, create=False)
    if author is None:
        # Ответ с адреса, которого мы не знаем: письмо переслали третьему лицу.
        # Заводить ему учётную запись и пускать в чужую переписку нельзя.
        await repo.record(
            db,
            message_id=message.message_id,
            sender=sender,
            skipped_reason=Outcome.UNKNOWN_SENDER,
        )
        logger.warning("Ответ на заявку #{ticket_id} пришёл с чужого адреса", ticket_id=ticket_id)
        return Outcome.UNKNOWN_SENDER

    try:
        # Правила видимости те же, что и в API: канал не должен становиться
        # обходным путём к чужой переписке.
        ticket = await intake.visible_ticket(db, ticket_id, author)
        comment = await intake.add_reply(
            db,
            valkey,
            ticket_id=ticket.id,
            author=author,
            body=body,
            source=TicketSource.EMAIL,
        )
    except DomainError as exc:
        await repo.record(
            db, message_id=message.message_id, sender=sender, skipped_reason=Outcome.UNKNOWN_SENDER
        )
        logger.warning("Ответ не принят: {reason}", reason=exc.detail)
        return Outcome.UNKNOWN_SENDER

    await repo.record(
        db,
        message_id=message.message_id,
        sender=sender,
        ticket_id=ticket.id,
        comment_id=comment.id,
    )
    logger.info("Письмо добавлено комментарием к заявке #{ticket_id}", ticket_id=ticket.id)
    return Outcome.COMMENT


async def _open(
    db: AsyncSession, valkey: Valkey, message: InboundMessage, sender: str, body: str
) -> Outcome:
    """Завести заявку по письму."""
    author = await intake.ensure_user(
        db, sender, None, create=settings.INBOX_CREATE_UNKNOWN_SENDERS
    )
    if author is None:
        await repo.record(
            db,
            message_id=message.message_id,
            sender=sender,
            skipped_reason=Outcome.UNKNOWN_SENDER,
        )
        logger.info("Письмо пропущено: отправитель неизвестен, заведение выключено")
        return Outcome.UNKNOWN_SENDER

    ticket = await intake.open_ticket(
        db,
        valkey,
        requester=author,
        subject=mail.normalize_subject(message.subject),
        body=body,
        source=TicketSource.EMAIL,
        priority_code=settings.INBOX_DEFAULT_PRIORITY,
    )
    await repo.record(db, message_id=message.message_id, sender=sender, ticket_id=ticket.id)
    metrics.tickets_from_channel_total.labels(source=str(TicketSource.EMAIL)).inc()
    logger.info("Письмо превращено в заявку #{ticket_id}", ticket_id=ticket.id)
    return Outcome.TICKET
