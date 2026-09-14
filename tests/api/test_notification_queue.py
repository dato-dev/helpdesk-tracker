"""Постановка уведомлений в очередь по событиям заявок (ARCH-06).

Проверяется стык между сервисным слоем и очередью: кто получает письмо, какие
внешние системы получают webhook и что попадает в Valkey. Сама доставка —
предмет интеграционных тестов воркера.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.db.models import Notification
from app.domain import webhooks as webhook_domain
from app.domain.channels import ChannelKind
from app.domain.events import TicketEvent
from app.domain.notifications import NotificationChannel, NotificationStatus
from app.domain.webhooks import WebhookFormat
from app.repositories import users as users_repo
from app.services import channels as channels_service
from app.services import queue
from tests import factories

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

SUBJECT = "Сломался сканер"
NEW_TICKET = {"subject": SUBJECT, "body": "Не распознаётся системой", "priority_id": 1}


async def _queued(db: AsyncSession) -> list[Notification]:
    """Все уведомления в порядке постановки."""
    rows = await db.execute(select(Notification).order_by(Notification.id))
    return list(rows.scalars().all())


async def _of_channel(db: AsyncSession, channel: NotificationChannel) -> list[Notification]:
    """Уведомления одного канала."""
    return [item for item in await _queued(db) if item.channel is channel]


async def _create_ticket(client: AsyncClient, headers: dict[str, str]) -> int:
    """Завести заявку и вернуть её идентификатор."""
    response = await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=headers)
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


# --- Кому уходит письмо ----------------------------------------------------- #


async def test_author_of_action_gets_no_email(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Человек, только что нажавший кнопку, письма о своём действии не получает.

    Такие письма приучают не читать все остальные, включая нужные.
    """
    await _create_ticket(client, as_user)
    emails = await _of_channel(seeded_db, NotificationChannel.EMAIL)
    assert emails == []


async def test_assignee_is_notified(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_admin: dict[str, str]
) -> None:
    """Назначенный исполнитель узнаёт о заявке письмом."""
    agent = await users_repo.get_by_email(seeded_db, "agent@example.com")
    assert agent is not None
    ticket_id = await _create_ticket(client, as_user)

    response = await client.patch(
        f"/api/v1/tickets/{ticket_id}/assign",
        json={"assignee_id": str(agent.id)},
        headers=as_admin,
    )
    assert response.status_code == 200, response.text

    recipients = {
        item.recipient
        for item in await _queued(seeded_db)
        if item.channel is NotificationChannel.EMAIL
    }
    assert "agent@example.com" in recipients
    assert "admin@example.com" not in recipients


async def test_internal_note_does_not_reach_requester(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Внутренняя заметка не уходит ни письмом, ни webhook (SEC-12).

    Заявитель не видит её в переписке — тем более она не должна прийти ему на
    почту, где правила видимости уже не действуют.
    """
    ticket_id = await _create_ticket(client, as_user)
    response = await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Похоже на аппаратный сбой, менять не будем", "is_internal": True},
        headers=as_agent,
    )
    assert response.status_code == 201, response.text
    assert await _queued(seeded_db) == []


async def test_public_comment_notifies_requester(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Публичный ответ сотрудника доходит до заявителя."""
    ticket_id = await _create_ticket(client, as_user)
    await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Выехал инженер, будет в 15:00"},
        headers=as_agent,
    )

    emails = await _of_channel(seeded_db, NotificationChannel.EMAIL)
    assert [item.recipient for item in emails] == ["user@example.com"]
    assert emails[0].event_type is TicketEvent.COMMENT_ADDED


async def test_email_body_carries_ticket_link(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """В письме есть ссылка на заявку, а не только её номер."""
    ticket_id = await _create_ticket(client, as_user)
    await client.post(
        f"/api/v1/tickets/{ticket_id}/comments", json={"body": "Принято в работу"}, headers=as_agent
    )

    email = (await _of_channel(seeded_db, NotificationChannel.EMAIL))[0]
    document = json.loads(email.payload)
    assert str(ticket_id) in document["subject"]
    assert f"/tickets/{ticket_id}" in document["body"]


# --- Исходящие webhook ------------------------------------------------------ #


async def test_subscribed_endpoint_receives_event(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Подписанная система получает уведомление о событии."""
    endpoint = await factories.create_webhook(seeded_db, events=[TicketEvent.CREATED])
    await seeded_db.commit()

    ticket_id = await _create_ticket(client, as_user)
    hooks = await _of_channel(seeded_db, NotificationChannel.WEBHOOK)
    assert len(hooks) == 1
    assert hooks[0].webhook_endpoint_id == endpoint.id
    assert hooks[0].recipient == endpoint.url
    assert json.loads(hooks[0].payload)["ticket"]["id"] == ticket_id


async def test_unsubscribed_event_is_not_delivered(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Событие, на которое не подписывались, уведомления не порождает."""
    await factories.create_webhook(seeded_db, events=[TicketEvent.SLA_BREACHED])
    await seeded_db.commit()

    await _create_ticket(client, as_user)
    assert await _queued(seeded_db) == []


async def test_disabled_endpoint_is_skipped(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Отключённая подписка не получает ничего.

    Отключение — способ временно остановить поток, не теряя настройку; если бы
    уведомления продолжали копиться, после включения получатель получил бы их
    все разом.
    """
    await factories.create_webhook(seeded_db, events=[TicketEvent.CREATED], is_active=False)
    await seeded_db.commit()

    await _create_ticket(client, as_user)
    assert await _queued(seeded_db) == []


async def test_webhook_body_is_signable(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Тело хранится готовой строкой и подписывается без пересборки.

    Повторная сериализация перед отправкой изменила бы пробелы и порядок ключей,
    и получатель не сошёлся бы с нами в подписи.
    """
    endpoint = await factories.create_webhook(seeded_db, events=[TicketEvent.CREATED])
    await seeded_db.commit()
    await _create_ticket(client, as_user)

    hook = (await _of_channel(seeded_db, NotificationChannel.WEBHOOK))[0]
    signature = webhook_domain.sign(endpoint.secret, 1_800_000_000, hook.payload)
    assert webhook_domain.verify(
        endpoint.secret, 1_800_000_000, hook.payload, signature, now=1_800_000_000
    )
    assert json.loads(hook.payload)["event"] == TicketEvent.CREATED


# --- Стык с Valkey ---------------------------------------------------------- #


async def test_queued_ids_reach_valkey(
    client: AsyncClient,
    seeded_db: AsyncSession,
    valkey: FakeAsyncValkey,
    as_user: dict[str, str],
) -> None:
    """Идентификаторы уведомлений попадают в очередь готовых."""
    await factories.create_webhook(seeded_db, events=[TicketEvent.CREATED])
    await seeded_db.commit()

    await _create_ticket(client, as_user)
    stored = [item.id for item in await _queued(seeded_db)]
    assert await queue.NOTIFICATIONS.pop_ready(valkey, 10) == stored


async def test_queue_records_start_as_pending(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Новое уведомление ждёт отправки и ещё не имеет попыток."""
    await factories.create_webhook(seeded_db, events=[TicketEvent.CREATED])
    await seeded_db.commit()
    await _create_ticket(client, as_user)

    notification = (await _queued(seeded_db))[0]
    assert notification.status is NotificationStatus.QUEUED
    assert notification.attempts == 0
    assert notification.next_attempt_at is None


# --- Уведомления в мессенджеры (M13) ------------------------------------------ #


async def test_mattermost_subscription_gets_chat_message(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Подписка в формате Mattermost получает текст, а не подписанный документ.

    Формат тела задан самим Mattermost, и подписи в нём нет: секретом служит
    адрес входящего вебхука, который он выдаёт.
    """
    await factories.create_webhook(
        seeded_db,
        url="https://chat.example.com/hooks/abc123",
        events=[TicketEvent.CREATED],
        format=WebhookFormat.MATTERMOST,
    )
    await seeded_db.commit()

    await _create_ticket(client, as_user)

    assert await _of_channel(seeded_db, NotificationChannel.WEBHOOK) == []
    messages = await _of_channel(seeded_db, NotificationChannel.MATTERMOST)
    assert len(messages) == 1
    assert SUBJECT in messages[0].payload


async def test_chat_message_starts_with_the_point(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Суть события — в первой строке.

    В чате длинное сообщение сворачивается, и человек видит только её.
    """
    await factories.create_webhook(
        seeded_db, events=[TicketEvent.CREATED], format=WebhookFormat.MATTERMOST
    )
    await seeded_db.commit()

    ticket_id = await _create_ticket(client, as_user)
    text = (await _of_channel(seeded_db, NotificationChannel.MATTERMOST))[0].payload

    first, *rest = text.splitlines()
    assert SUBJECT in first
    assert any(str(ticket_id) in line for line in rest)


async def test_linked_chat_receives_notification(
    client: AsyncClient,
    seeded_db: AsyncSession,
    valkey: FakeAsyncValkey,
    as_user: dict[str, str],
    as_agent: dict[str, str],
) -> None:
    """Уведомление уходит в привязанный чат Telegram.

    Получатель здесь — идентификатор чата: адреса почты Telegram не сообщает, и
    связь идёт через привязку учётной записи.
    """
    requester = await users_repo.get_by_email(seeded_db, "user@example.com")
    assert requester is not None
    await channels_service.link(
        seeded_db,
        ChannelKind.TELEGRAM,
        external_id="918273645",
        user_id=requester.id,
        display_name="Иван Иванов",
    )

    ticket_id = await _create_ticket(client, as_user)
    # Действие агента, а не самого заявителя: о собственных действиях не
    # уведомляют.
    response = await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Выехал специалист", "is_internal": False},
        headers=as_agent,
    )
    assert response.status_code == 201, response.text

    messages = await _of_channel(seeded_db, NotificationChannel.TELEGRAM)
    assert [item.recipient for item in messages] == ["918273645"]


async def test_unlinked_recipient_gets_no_chat_message(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Без привязки уведомление в Telegram не ставится.

    Иначе в очереди копились бы заведомо недоставимые строки.
    """
    ticket_id = await _create_ticket(client, as_user)
    await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Выехал специалист", "is_internal": False},
        headers=as_agent,
    )

    assert await _of_channel(seeded_db, NotificationChannel.TELEGRAM) == []


async def test_author_of_action_gets_no_chat_message(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """О собственном действии в чат тоже не пишут.

    Правило то же, что и для писем: такие уведомления приучают не читать все
    остальные.
    """
    requester = await users_repo.get_by_email(seeded_db, "user@example.com")
    assert requester is not None
    await channels_service.link(
        seeded_db,
        ChannelKind.TELEGRAM,
        external_id="918273645",
        user_id=requester.id,
        display_name=None,
    )

    await _create_ticket(client, as_user)
    assert await _of_channel(seeded_db, NotificationChannel.TELEGRAM) == []
