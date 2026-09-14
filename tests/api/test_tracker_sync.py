"""Синхронизация заявок с трекерами задач (M12).

Проверяется то, без чего двусторонняя синхронизация вредна: что событие из
трекера не обходит модель переходов, что наше же действие не возвращается
обратно петлёй и что повторная доставка не заводит второй комментарий.

Трекер здесь не поднимается: события приходят уже приведёнными к общему виду,
а разбор конкретного формата — забота модуля своего трекера.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from app.db.models import Comment, TicketLink
from app.domain.tickets import TicketStatusCode
from app.domain.trackers import LinkKind, LinkState
from app.integrations.trackers.base import InboundEvent
from app.repositories import users as users_repo
from app.services import trackers as service
from tests import factories

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db.models import Ticket, TrackerConnection

ISSUE = "17"


def _event(**overrides: object) -> InboundEvent:
    """Событие трекера с заполненными обязательными полями."""
    fields: dict[str, object] = {
        "delivery_id": factories.unique("delivery"),
        "event": "issue",
        "external_id": ISSUE,
        "kind": LinkKind.ISSUE,
        "author_id": "developer-4",
        "author_name": "Пётр Петров",
    }
    return InboundEvent(**{**fields, **overrides})  # type: ignore[arg-type]


async def _ticket(
    db: AsyncSession, *, status: TicketStatusCode = TicketStatusCode.IN_PROGRESS
) -> Ticket:
    """Заявка в заданном состоянии."""
    user = await users_repo.get_by_email(db, "user@example.com")
    assert user is not None
    return await factories.create_ticket(
        db, requester_id=user.id, status_id=factories.STATUS_IDS[status]
    )


async def _comments(db: AsyncSession, ticket_id: int) -> list[Comment]:
    """Комментарии заявки в порядке создания."""
    rows = await db.execute(
        select(Comment).where(Comment.ticket_id == ticket_id).order_by(Comment.id)
    )
    return list(rows.scalars().all())


async def _linked(
    db: AsyncSession,
    *,
    status: TicketStatusCode = TicketStatusCode.IN_PROGRESS,
    **connection: object,
) -> tuple[Ticket, TrackerConnection]:
    """Заявка со связанной задачей трекера."""
    ticket = await _ticket(db, status=status)
    tracker = await factories.create_tracker(db, **connection)  # type: ignore[arg-type]
    await factories.create_link(db, ticket_id=ticket.id, connection_id=tracker.id)
    await db.commit()
    return ticket, tracker


# --- Состояние задачи переносится на заявку ---------------------------------- #


async def test_closed_issue_resolves_ticket(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Закрытая задача переводит заявку в «решена».

    Не в «закрыта»: разработчик знает, что починил, а подтверждает это
    заявитель.
    """
    ticket, tracker = await _linked(seeded_db)

    outcome = await service.apply_event(seeded_db, valkey, tracker, _event(state=LinkState.CLOSED))

    assert outcome is service.Outcome.STATUS
    await seeded_db.refresh(ticket)
    assert ticket.status_id == factories.STATUS_IDS[TicketStatusCode.RESOLVED]


async def test_reopened_issue_returns_ticket_to_work(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Переоткрытая задача возвращает решённую заявку в работу."""
    ticket, tracker = await _linked(seeded_db, status=TicketStatusCode.RESOLVED)

    await service.apply_event(seeded_db, valkey, tracker, _event(state=LinkState.OPEN))

    await seeded_db.refresh(ticket)
    assert ticket.status_id == factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS]


async def test_closed_ticket_is_not_moved_by_tracker(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Закрытую заявку внешняя система не трогает.

    Модель переходов заведена затем, чтобы её никто не обходил, — трекер
    исключением не является.
    """
    ticket, tracker = await _linked(seeded_db, status=TicketStatusCode.CLOSED)

    outcome = await service.apply_event(seeded_db, valkey, tracker, _event(state=LinkState.OPEN))

    assert outcome is service.Outcome.NOTHING
    await seeded_db.refresh(ticket)
    assert ticket.status_id == factories.STATUS_IDS[TicketStatusCode.CLOSED]


async def test_state_is_remembered_even_when_status_untouched(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Состояние задачи запоминается, даже если заявку менять не за чем.

    Иначе карточка заявки показывала бы «открыт» у давно закрытой задачи.
    """
    ticket, tracker = await _linked(seeded_db, status=TicketStatusCode.CLOSED)

    await service.apply_event(seeded_db, valkey, tracker, _event(state=LinkState.CLOSED))

    rows = await seeded_db.execute(select(TicketLink).where(TicketLink.ticket_id == ticket.id))
    link = rows.scalars().one()
    assert link.state is LinkState.CLOSED
    assert link.last_synced_at is not None


async def test_status_sync_can_be_disabled(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """С выключенной синхронизацией состояние переносится, а статус — нет."""
    ticket, tracker = await _linked(seeded_db, sync_status=False)

    outcome = await service.apply_event(seeded_db, valkey, tracker, _event(state=LinkState.CLOSED))

    assert outcome is service.Outcome.DISABLED
    await seeded_db.refresh(ticket)
    assert ticket.status_id == factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS]


# --- Комментарии ---------------------------------------------------------------- #


async def test_comment_reaches_ticket(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Комментарий из задачи попадает в заявку внутренней заметкой.

    Обсуждение разработчиков заявителю чаще вредно, чем полезно.
    """
    ticket, tracker = await _linked(seeded_db)

    outcome = await service.apply_event(
        seeded_db, valkey, tracker, _event(comment="Воспроизвёл на стенде", comment_id="c-1")
    )

    assert outcome is service.Outcome.COMMENT
    comments = await _comments(seeded_db, ticket.id)
    assert len(comments) == 1
    assert "Воспроизвёл на стенде" in comments[0].body
    assert comments[0].is_internal is True


async def test_comment_visibility_is_configurable(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Настройкой соединения комментарий делается видимым заявителю."""
    ticket, tracker = await _linked(seeded_db, comments_internal=False)

    await service.apply_event(
        seeded_db, valkey, tracker, _event(comment="Обновите драйвер", comment_id="c-2")
    )

    assert (await _comments(seeded_db, ticket.id))[0].is_internal is False


async def test_comment_names_its_author(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Видно, кто и где написал: иначе заметка выглядит как наша собственная."""
    ticket, tracker = await _linked(seeded_db)

    await service.apply_event(
        seeded_db, valkey, tracker, _event(comment="Готово", comment_id="c-3")
    )

    body = (await _comments(seeded_db, ticket.id))[0].body
    assert tracker.name in body
    assert "Пётр Петров" in body


# --- Защита от петли и повторов -------------------------------------------------- #


async def test_our_own_action_is_dropped(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Событие нашего же авторства не разбирается.

    Первый рубеж: комментарий, который мы сами отправили в задачу, возвращается
    вебхуком и без проверки завёлся бы в заявке вторично.
    """
    ticket, tracker = await _linked(seeded_db, account_id="bot-1")

    outcome = await service.apply_event(
        seeded_db,
        valkey,
        tracker,
        _event(author_id="bot-1", comment="Заявка HD-1 принята", comment_id="c-4"),
    )

    assert outcome is service.Outcome.ECHO
    assert await _comments(seeded_db, ticket.id) == []


async def test_own_comment_dropped_even_under_foreign_authorship(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Запомненный нами комментарий отбрасывается и с чужим авторством.

    Второй рубеж: человек может ходить в трекер тем же служебным токеном, и
    проверка по автору тогда не срабатывает.
    """
    ticket, tracker = await _linked(seeded_db)
    await service.remember_comment(seeded_db, tracker.id, "c-5")

    outcome = await service.apply_event(
        seeded_db, valkey, tracker, _event(comment="наш текст", comment_id="c-5")
    )

    assert outcome is service.Outcome.ECHO
    assert await _comments(seeded_db, ticket.id) == []


async def test_redelivery_changes_nothing(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """Повторная доставка того же вебхука второй комментарий не заводит.

    Трекер повторяет доставку при любом сомнении в успехе — например, если наш
    ответ не дошёл из-за таймаута.
    """
    ticket, tracker = await _linked(seeded_db)
    event = _event(comment="Взял в работу", comment_id="c-6")

    first = await service.apply_event(seeded_db, valkey, tracker, event)
    second = await service.apply_event(seeded_db, valkey, tracker, event)

    assert first is service.Outcome.COMMENT
    assert second is service.Outcome.DUPLICATE
    assert len(await _comments(seeded_db, ticket.id)) == 1


# --- Связь по ссылке в тексте ------------------------------------------------------ #


async def test_reference_in_issue_creates_link(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Задача со ссылкой «HD-N» связывается с заявкой сама.

    Разработчик завёл задачу руками и сослался на заявку — единственный способ
    об этом узнать.
    """
    ticket = await _ticket(seeded_db)
    tracker = await factories.create_tracker(seeded_db)
    await seeded_db.commit()

    outcome = await service.apply_event(
        seeded_db,
        valkey,
        tracker,
        _event(external_id="99", ticket_ids=[ticket.id], state=LinkState.OPEN, title="HD-1 Чиню"),
    )

    assert outcome is service.Outcome.LINKED
    rows = await seeded_db.execute(select(TicketLink).where(TicketLink.ticket_id == ticket.id))
    link = rows.scalars().one()
    assert link.external_id == "99"
    # Связь завела система, а не человек.
    assert link.created_by is None


async def test_unknown_issue_without_reference_ignored(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Чужая задача без ссылки на заявку пропускается.

    В проекте идёт своя работа, и заводить связь с каждой задачей незачем.
    """
    tracker = await factories.create_tracker(seeded_db)
    await seeded_db.commit()

    outcome = await service.apply_event(
        seeded_db, valkey, tracker, _event(external_id="404", state=LinkState.CLOSED)
    )

    assert outcome is service.Outcome.UNKNOWN_ISSUE
    rows = await seeded_db.execute(select(TicketLink))
    assert list(rows.scalars().all()) == []


async def test_reference_to_missing_ticket_ignored(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Ссылка на несуществующую заявку связь не заводит."""
    tracker = await factories.create_tracker(seeded_db)
    await seeded_db.commit()

    outcome = await service.apply_event(
        seeded_db, valkey, tracker, _event(external_id="7", ticket_ids=[999999])
    )

    assert outcome is service.Outcome.UNKNOWN_ISSUE


@pytest.mark.parametrize("event_kind", ["push", "pipeline"])
async def test_event_without_issue_is_skipped(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, event_kind: str
) -> None:
    """Событие не про задачу разбор не роняет."""
    tracker = await factories.create_tracker(seeded_db)
    await seeded_db.commit()

    outcome = await service.apply_event(
        seeded_db, valkey, tracker, _event(event=event_kind, external_id=None)
    )
    assert outcome is service.Outcome.NOTHING
