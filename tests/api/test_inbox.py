"""Приём заявок по электронной почте (M13).

Проверяется разбор, а не транспорт: клиент IMAP — тонкая обёртка над
``imaplib``, и поднимать почтовый сервер ради проверки того, что ответ попал
комментарием в нужную заявку, незачем.

Порядок проверок здесь важнее самого разбора: каждая отсекает случай, в котором
заявка не должна появиться.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.models import Comment, InboundEmail, Ticket
from app.domain.mail import REPLY_MARKER, build_message_id
from app.integrations.imap import InboundMessage
from app.repositories import users as users_repo
from app.services import inbox, intake
from tests import factories

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey
    from sqlalchemy.ext.asyncio import AsyncSession

SENDER = "ivanov@example.com"
DOMAIN = "example.com"


def _message(**overrides: Any) -> InboundMessage:
    """Письмо с заполненными обязательными полями."""
    headers: dict[str, str] = {"from": f"Иван Иванов <{SENDER}>", **overrides.pop("headers", {})}
    fields: dict[str, Any] = {
        "uid": "1",
        "message_id": "<letter-1@mail.example.com>",
        "sender": f"Иван Иванов <{SENDER}>",
        "subject": "Не работает принтер",
        "body": "Здравствуйте! Принтер в 302 кабинете не печатает.",
        "headers": headers,
    }
    return InboundMessage(**{**fields, **overrides})


async def _tickets(db: AsyncSession) -> list[Ticket]:
    """Все заявки в порядке создания."""
    rows = await db.execute(select(Ticket).order_by(Ticket.id))
    return list(rows.scalars().all())


async def _comments(db: AsyncSession) -> list[Comment]:
    """Все комментарии в порядке создания."""
    rows = await db.execute(select(Comment).order_by(Comment.id))
    return list(rows.scalars().all())


# --- Новое обращение ------------------------------------------------------------ #


async def test_letter_becomes_ticket(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Письмо на служебный адрес превращается в заявку."""
    assert await inbox.process(seeded_db, valkey, _message()) is inbox.Outcome.TICKET

    tickets = await _tickets(seeded_db)
    assert len(tickets) == 1
    assert tickets[0].subject == "Не работает принтер"
    assert tickets[0].source == "email"
    assert "302 кабинете" in tickets[0].body


async def test_unknown_sender_gets_account_without_password(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Отправителю заводится учётная запись без пароля.

    Это заявитель, а не сотрудник: вход остаётся за порталом и внешними
    источниками личности.
    """
    await inbox.process(seeded_db, valkey, _message(sender="newcomer@example.com"))

    created = await users_repo.get_by_email(seeded_db, "newcomer@example.com")
    assert created is not None
    assert created.password_hash is None


async def test_reply_prefix_stripped_from_subject(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Тема очищается от префиксов ответа."""
    await inbox.process(seeded_db, valkey, _message(subject="Re: Fwd: Не работает принтер"))
    assert (await _tickets(seeded_db))[0].subject == "Не работает принтер"


async def test_letter_without_subject_still_opens_ticket(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Письмо без темы не отбрасывается: сам факт обращения важнее."""
    assert await inbox.process(seeded_db, valkey, _message(subject="")) is inbox.Outcome.TICKET
    assert (await _tickets(seeded_db))[0].subject == intake.FALLBACK_SUBJECT


async def test_creation_can_be_disabled(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Там, где обращения принимают только от своих, незнакомец не проходит."""
    monkeypatch.setattr(settings, "INBOX_CREATE_UNKNOWN_SENDERS", False)

    outcome = await inbox.process(seeded_db, valkey, _message(sender="stranger@example.com"))

    assert outcome is inbox.Outcome.UNKNOWN_SENDER
    assert await _tickets(seeded_db) == []


# --- Ответ на уведомление --------------------------------------------------------- #


async def _ticket_with_notification(db: AsyncSession) -> tuple[Ticket, int]:
    """Заявка и номер отправленного по ней уведомления."""
    requester = await users_repo.get_by_email(db, "user@example.com")
    assert requester is not None
    ticket = await factories.create_ticket(db, requester_id=requester.id)
    notification = await factories.create_notification(
        db, ticket_id=ticket.id, recipient=requester.email
    )
    await db.commit()
    return ticket, notification.id


async def test_reply_becomes_comment(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Ответ на уведомление попадает комментарием в ту же заявку.

    Связь идёт по ``Message-ID`` нашего уведомления, а не по теме письма: тему
    правят, переводят и дополняют префиксами.
    """
    ticket, notification_id = await _ticket_with_notification(seeded_db)

    outcome = await inbox.process(
        seeded_db,
        valkey,
        _message(
            sender="user@example.com",
            message_id="<reply-1@mail.example.com>",
            headers={
                "from": "user@example.com",
                "in-reply-to": build_message_id(notification_id, DOMAIN),
            },
            body="Перезагрузка не помогла.",
        ),
    )

    assert outcome is inbox.Outcome.COMMENT
    comments = await _comments(seeded_db)
    assert len(comments) == 1
    assert comments[0].ticket_id == ticket.id
    assert comments[0].source == "email"
    # Ответ из почты никогда не становится внутренней заметкой: он адресован
    # заявителю, и скрывать его означало бы потерять переписку.
    assert comments[0].is_internal is False


async def test_reply_found_through_references(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Цепочка ``References`` просматривается целиком."""
    ticket, notification_id = await _ticket_with_notification(seeded_db)

    await inbox.process(
        seeded_db,
        valkey,
        _message(
            sender="user@example.com",
            message_id="<reply-2@mail.example.com>",
            headers={
                "from": "user@example.com",
                "references": f"<x@other> {build_message_id(notification_id, DOMAIN)} <y@other>",
            },
        ),
    )
    assert (await _comments(seeded_db))[0].ticket_id == ticket.id


async def test_quote_stripped_from_reply(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Цитата в ответе отрезается.

    Иначе через три письма комментарий занимает экран, а полезного в нём — одна
    строка.
    """
    _, notification_id = await _ticket_with_notification(seeded_db)

    await inbox.process(
        seeded_db,
        valkey,
        _message(
            sender="user@example.com",
            message_id="<reply-3@mail.example.com>",
            headers={
                "from": "user@example.com",
                "in-reply-to": build_message_id(notification_id, DOMAIN),
            },
            body=f"Проверил, не помогло.\n\n{REPLY_MARKER}\nЗаявка #1\nОткрыть: ...",
        ),
    )
    assert (await _comments(seeded_db))[0].body == "Проверил, не помогло."


async def test_reply_from_stranger_rejected(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Ответ с чужого адреса в переписку не попадает.

    Письмо могли переслать третьему лицу: канал не должен становиться обходным
    путём к чужой заявке.
    """
    _, notification_id = await _ticket_with_notification(seeded_db)

    outcome = await inbox.process(
        seeded_db,
        valkey,
        _message(
            sender="other@example.com",
            message_id="<reply-4@mail.example.com>",
            headers={
                "from": "other@example.com",
                "in-reply-to": build_message_id(notification_id, DOMAIN),
            },
        ),
    )

    assert outcome is inbox.Outcome.UNKNOWN_SENDER
    assert await _comments(seeded_db) == []


async def test_foreign_message_id_starts_new_ticket(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Чужой идентификатор в заголовке не принимается за наш."""
    await _ticket_with_notification(seeded_db)

    outcome = await inbox.process(
        seeded_db,
        valkey,
        _message(
            message_id="<reply-5@mail.example.com>",
            headers={"from": SENDER, "in-reply-to": "<helpdesk-notify.9@evil.test>"},
        ),
    )
    assert outcome is inbox.Outcome.TICKET


# --- Что отбрасывается -------------------------------------------------------------- #


async def test_repeat_of_same_letter_ignored(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Повторная выдача письма второй заявки не заводит.

    Почтовый сервер отдаёт письмо заново, если разбор оборвался между обработкой
    и пометкой о прочтении.
    """
    await inbox.process(seeded_db, valkey, _message())
    outcome = await inbox.process(seeded_db, valkey, _message())

    assert outcome is inbox.Outcome.DUPLICATE
    assert len(await _tickets(seeded_db)) == 1


@pytest.mark.parametrize(
    "extra",
    [
        {"auto-submitted": "auto-replied"},
        {"precedence": "bulk"},
        {"x-loop": "helpdesk@example.com"},
        {"list-id": "<news.example.com>"},
    ],
)
async def test_automatic_letters_skipped(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, extra: dict[str, str]
) -> None:
    """Служебное письмо заявкой не становится.

    Ответ на него создаёт петлю: автоответчик отвечает на наше уведомление, мы —
    на его ответ, и так до исчерпания квоты почтового сервера.
    """
    outcome = await inbox.process(seeded_db, valkey, _message(headers={"from": SENDER, **extra}))

    assert outcome is inbox.Outcome.AUTOMATIC
    assert await _tickets(seeded_db) == []


async def test_letter_without_sender_skipped(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Письмо без разбираемого адреса отправителя отбрасывается."""
    outcome = await inbox.process(seeded_db, valkey, _message(sender="Неизвестно кто"))

    assert outcome is inbox.Outcome.NO_SENDER
    assert await _tickets(seeded_db) == []


async def test_unverified_sender_rejected_when_required(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """При включённом требовании письмо без подтверждения не проходит.

    Адрес в ``From`` подделывается тривиально; вердикт SPF и DKIM проставляет
    принимающий MTA — у него для этого есть и адрес источника, и время.
    """
    monkeypatch.setattr(settings, "INBOX_REQUIRE_AUTHENTICATED_SENDER", True)

    failed = await inbox.process(
        seeded_db,
        valkey,
        _message(headers={"from": SENDER, "authentication-results": "mx; spf=fail"}),
    )
    assert failed is inbox.Outcome.UNVERIFIED

    missing = await inbox.process(
        seeded_db, valkey, _message(message_id="<letter-2@mail.example.com>")
    )
    # Заголовка нет — значит, перед ящиком не стоит MTA, который бы проверял.
    # При включённом требовании это равносильно отказу.
    assert missing is inbox.Outcome.UNVERIFIED


async def test_verified_sender_passes(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Подтверждённый отправитель проходит."""
    monkeypatch.setattr(settings, "INBOX_REQUIRE_AUTHENTICATED_SENDER", True)

    outcome = await inbox.process(
        seeded_db,
        valkey,
        _message(headers={"from": SENDER, "authentication-results": "mx; spf=pass; dkim=pass"}),
    )
    assert outcome is inbox.Outcome.TICKET


# --- Журнал разобранных писем --------------------------------------------------------- #


async def test_skipped_letters_recorded(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Пропущенные письма тоже попадают в журнал.

    Иначе автоответ, приходящий каждый час, разбирался бы заново каждый раз — а
    разбираться в нём нечему.
    """
    await inbox.process(
        seeded_db, valkey, _message(headers={"from": SENDER, "auto-submitted": "auto-replied"})
    )

    rows = await seeded_db.execute(select(InboundEmail))
    record = rows.scalars().one()
    assert record.skipped_reason == inbox.Outcome.AUTOMATIC
    assert record.ticket_id is None


async def test_processed_letter_links_to_ticket(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Разобранное письмо связывается с заведённой заявкой."""
    await inbox.process(seeded_db, valkey, _message())

    rows = await seeded_db.execute(select(InboundEmail))
    record = rows.scalars().one()
    assert record.ticket_id == (await _tickets(seeded_db))[0].id
    assert record.skipped_reason is None
