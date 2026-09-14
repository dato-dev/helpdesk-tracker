"""Постановка уведомлений в очередь (ARCH-06).

Одно событие заявки порождает несколько уведомлений: письмо заявителю, письмо
исполнителю, по одному webhook на каждую подписанную внешнюю систему. Собирает
их это место — единственное, поэтому добавление канала не требует править
каждый сценарий в ``services.tickets``.

Отправка здесь не происходит. Сервис лишь фиксирует намерение в базе и сообщает
о нём воркеру: HTTP-запрос пользователя не должен ждать ни SMTP-сервера, ни
чужого API, ни тем более их таймаутов.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.core.clock import utcnow
from app.core.config import settings
from app.db.models import Notification
from app.domain.channels import ChannelKind
from app.domain.mail import REPLY_MARKER
from app.domain.notifications import NotificationChannel
from app.domain.webhooks import WebhookFormat
from app.repositories import channels as channels_repo
from app.repositories import notifications as notifications_repo
from app.repositories import webhooks as webhooks_repo
from app.services import queue

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import Ticket
    from app.domain.events import TicketEvent

# Заголовки писем по типу события. Тема письма — первое, что видит человек, и
# «Уведомление системы» в ней не сообщает ничего.
_SUBJECTS: dict[str, str] = {
    "ticket.created": "Заявка #{ticket_id} принята",
    "ticket.updated": "Заявка #{ticket_id} изменена",
    "ticket.status_changed": "Заявка #{ticket_id}: изменён статус",
    "ticket.assigned": "Заявка #{ticket_id}: назначен исполнитель",
    "ticket.comment_added": "Заявка #{ticket_id}: новый комментарий",
    "ticket.sla_breached": "Заявка #{ticket_id}: нарушен срок",
}


@dataclass(frozen=True, slots=True)
class EventContext:
    """Событие, о котором нужно уведомить.

    Собирается вызывающим из уже загруженной заявки. Связи ORM сюда не
    передаются намеренно: они объявлены с ``lazy="raise"``, и обращение к ним из
    другого слоя привело бы к отказу на сериализации.
    """

    event: TicketEvent
    ticket_id: int
    ticket_subject: str
    actor_id: UUID | None = None
    # Адреса, которым уходит письмо. Дубликаты и пустые значения отсеиваются при
    # сборке: заявитель, назначивший заявку сам себе, не должен получить два
    # одинаковых письма.
    recipients: tuple[str, ...] = ()
    # Те же адресаты, но идентификаторами: по ним находятся привязанные чаты.
    # Адрес для этого не годится — в Telegram его никто не сообщает (M13).
    recipient_ids: tuple[UUID, ...] = ()
    # Дополнительные поля тела webhook: новый статус, исполнитель, вид
    # нарушенного срока.
    data: dict[str, Any] = field(default_factory=dict)


def ticket_url(ticket_id: int) -> str:
    """Собрать внешнюю ссылку на заявку."""
    return f"{settings.public_base_url}/tickets/{ticket_id}"


def collect_recipient_ids(ticket: Ticket, *, exclude: UUID | None) -> tuple[UUID, ...]:
    """Определить, кого уведомлять, в виде идентификаторов.

    Нужны каналам, которые не знают адреса почты: чат в Telegram привязан к
    учётной записи, а не к ящику.
    """
    found: list[UUID] = []
    for user in (ticket.requester, ticket.assignee):
        if user is None or user.id == exclude or not user.is_active:
            continue
        if user.id not in found:
            found.append(user.id)
    return tuple(found)


def collect_recipients(ticket: Ticket, *, exclude: UUID | None) -> tuple[str, ...]:
    """Определить, кому отправлять письмо о событии заявки.

    Автор действия исключается: человек, только что нажавший кнопку, не нуждается
    в письме о том, что он её нажал, — а такое письмо приучает не читать все
    остальные.

    Заявка должна быть загружена вместе со связями (``repositories.tickets``
    делает это через ``selectinload``); иначе ``lazy="raise"`` отвергнет доступ.
    """
    addresses: list[str] = []
    for user in (ticket.requester, ticket.assignee):
        if user is None or user.id == exclude or not user.is_active:
            continue
        if user.email not in addresses:
            addresses.append(user.email)
    return tuple(addresses)


def _email_body(context: EventContext) -> str:
    """Составить текст письма."""
    lines = [
        f"Заявка #{context.ticket_id}: {context.ticket_subject}",
        "",
        f"Событие: {context.event}",
    ]
    lines.extend(f"{key}: {value}" for key, value in sorted(context.data.items()))
    lines.extend(["", f"Открыть заявку: {ticket_url(context.ticket_id)}"])
    # Разделитель, по которому при ответе отрезается цитата. Он наш, а не
    # почтового клиента, поэтому не зависит ни от языка, ни от версии — и
    # остаётся самым надёжным признаком (M13).
    lines.extend(["", REPLY_MARKER])
    return "\n".join(lines)


def _chat_body(context: EventContext, subject: str) -> str:
    """Составить сообщение для мессенджера.

    Короче письма: в чате длинное сообщение сворачивается, и человек видит
    первую строку. Поэтому в ней — суть, а подробности остаются в заявке.
    """
    lines = [f"{subject}: {context.ticket_subject}"]
    lines.extend(f"{key}: {value}" for key, value in sorted(context.data.items()) if value)
    lines.append(ticket_url(context.ticket_id))
    return "\n".join(lines)


def _webhook_body(context: EventContext) -> str:
    """Сериализовать тело webhook.

    ``sort_keys`` и фиксированные разделители: тело подписывается как строка, и
    получатель, пересчитывающий подпись по своему представлению JSON, обязан
    получить ту же последовательность байт. Хранится готовая строка, а не
    объект, — повторная сериализация перед отправкой могла бы её изменить.
    """
    document = {
        "event": str(context.event),
        "at": utcnow().isoformat(),
        "ticket": {
            "id": context.ticket_id,
            "subject": context.ticket_subject,
            "url": ticket_url(context.ticket_id),
        },
        "actor_id": str(context.actor_id) if context.actor_id else None,
        "data": context.data,
    }
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


async def build(db: AsyncSession, context: EventContext) -> list[Notification]:
    """Собрать уведомления, порождённые событием."""
    subject_template = _SUBJECTS.get(str(context.event), "Заявка #{ticket_id}")
    subject = subject_template.format(ticket_id=context.ticket_id)

    items = [
        Notification(
            ticket_id=context.ticket_id,
            channel=NotificationChannel.EMAIL,
            event_type=context.event,
            recipient=address,
            payload=json.dumps(
                {"subject": subject, "body": _email_body(context)}, ensure_ascii=False
            ),
        )
        for address in context.recipients
    ]

    body = _webhook_body(context)
    chat_text = _chat_body(context, subject)

    for endpoint in await webhooks_repo.active_for_event(db, context.event):
        # Формат подписки решает и канал доставки, и вид тела: у Mattermost он
        # задан им самим, и подписи там нет — секретом служит сам адрес.
        mattermost = endpoint.format is WebhookFormat.MATTERMOST
        items.append(
            Notification(
                ticket_id=context.ticket_id,
                channel=(
                    NotificationChannel.MATTERMOST if mattermost else NotificationChannel.WEBHOOK
                ),
                event_type=context.event,
                recipient=endpoint.url,
                webhook_endpoint_id=endpoint.id,
                payload=chat_text if mattermost else body,
            )
        )

    items.extend(
        Notification(
            ticket_id=context.ticket_id,
            channel=NotificationChannel.TELEGRAM,
            event_type=context.event,
            # Получатель здесь — идентификатор чата: адреса почты Telegram не
            # сообщает, и связь идёт через привязку учётной записи.
            recipient=link.external_id,
            payload=chat_text,
        )
        for link in await channels_repo.links_for_users(
            db, ChannelKind.TELEGRAM, list(context.recipient_ids)
        )
    )
    return items


async def publish(db: AsyncSession, valkey: Valkey, context: EventContext) -> list[Notification]:
    """Записать уведомления в очередь и разбудить воркера.

    Порядок обязателен: сначала база, затем Valkey. При обратном порядке воркер
    успел бы получить идентификатор строки, которой ещё нет.

    Недоступность Valkey не отменяет уже записанные уведомления и не роняет
    операцию пользователя: строки остаются в состоянии ``queued``, и следующий
    проход воркера подберёт их как осиротевшие.
    """
    items = await notifications_repo.add_many(db, await build(db, context))
    if not items:
        return []

    with contextlib.suppress(*queue.TRANSPORT_ERRORS):
        await queue.NOTIFICATIONS.push_ready(valkey, [item.id for item in items])

    logger.info(
        "Событие {event} по заявке #{ticket_id}: поставлено уведомлений — {count}",
        event=str(context.event),
        ticket_id=context.ticket_id,
        count=len(items),
    )
    return items
