"""Фоновая эскалация нарушенных сроков SLA на настоящей базе (M10).

Именно забытые заявки нарушают сроки чаще всего: их статус никто не меняет, и
без отдельного прохода нарушение обнаруживается лишь тогда, когда заявитель
приходит спрашивать сам.

Проверка идёт на PostgreSQL: отбор кандидатов опирается на частичные индексы и
на сравнение ``timestamptz``, а на SQLite ни то, ни другое не воспроизводится.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from app.core.clock import utcnow
from app.core.deps import ROLE_AGENT, ROLE_USER
from app.db.models import Notification, TicketHistory
from app.domain.audit import AuditAction
from app.domain.notifications import NotificationChannel
from app.services import sla
from tests import factories

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import Ticket, User

pytestmark = pytest.mark.integration

STATUS_NEW = 1
STATUS_IN_PROGRESS = 2
STATUS_PENDING = 3
STATUS_CLOSED = 5


async def _people(db: AsyncSession) -> tuple[User, User]:
    """Завести заявителя и сотрудника поддержки."""
    requester = await factories.create_user(db, role=ROLE_USER)
    agent = await factories.create_user(db, role=ROLE_AGENT)
    await db.flush()
    return requester, agent


async def _overdue(
    db: AsyncSession, requester: User, *, status_id: int = STATUS_IN_PROGRESS, **extra: Any
) -> Ticket:
    """Заявка с истёкшим сроком решения."""
    ticket = await factories.create_ticket(
        db,
        requester_id=requester.id,
        status_id=status_id,
        due_at=utcnow() - timedelta(hours=2),
        **extra,
    )
    await db.commit()
    return ticket


async def _history(db: AsyncSession, ticket_id: int) -> list[TicketHistory]:
    """Записи журнала заявки."""
    rows = await db.execute(
        select(TicketHistory).where(TicketHistory.ticket_id == ticket_id).order_by(TicketHistory.id)
    )
    return list(rows.scalars().all())


async def _notifications(db: AsyncSession) -> list[Notification]:
    """Уведомления в очереди."""
    rows = await db.execute(select(Notification).order_by(Notification.id))
    return list(rows.scalars().all())


# --- Обнаружение нарушения -------------------------------------------------- #


async def test_overdue_ticket_is_escalated(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Просроченная заявка получает отметку нарушения."""
    requester, agent = await _people(pg_session)
    ticket = await _overdue(pg_session, requester, assignee_id=agent.id)

    assert await sla.escalate_overdue(pg_session, pg_valkey) == 1

    await pg_session.refresh(ticket)
    assert ticket.resolution_breached_at is not None


async def test_escalation_is_recorded_as_system_action(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Нарушение попадает в журнал без человека-автора.

    ``actor_id = null`` означает «сделала система»: подставлять сюда исполнителя
    было бы неправдой — он ничего не делал, в том и суть нарушения.
    """
    requester, agent = await _people(pg_session)
    ticket = await _overdue(pg_session, requester, assignee_id=agent.id)

    await sla.escalate_overdue(pg_session, pg_valkey)

    entry = next(
        item
        for item in await _history(pg_session, ticket.id)
        if item.action is AuditAction.SLA_BREACHED
    )
    assert entry.actor_id is None
    assert entry.field == "sla_resolution"


async def test_second_pass_does_not_repeat_escalation(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Повторный проход ничего не эскалирует заново.

    Отметка нарушения и есть признак «уже сделано»: без неё каждый проход
    воркера слал бы дежурному одно и то же письмо.
    """
    requester, agent = await _people(pg_session)
    await _overdue(pg_session, requester, assignee_id=agent.id)

    assert await sla.escalate_overdue(pg_session, pg_valkey) == 1
    assert await sla.escalate_overdue(pg_session, pg_valkey) == 0
    assert len(await _notifications(pg_session)) == 1


async def test_first_response_deadline_escalated_separately(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Срок первого ответа нарушается независимо от срока решения."""
    requester, agent = await _people(pg_session)
    ticket = await factories.create_ticket(
        pg_session,
        requester_id=requester.id,
        status_id=STATUS_NEW,
        assignee_id=agent.id,
        first_response_due_at=utcnow() - timedelta(minutes=30),
        due_at=utcnow() + timedelta(hours=5),
    )
    await pg_session.commit()

    await sla.escalate_overdue(pg_session, pg_valkey)

    await pg_session.refresh(ticket)
    assert ticket.first_response_breached_at is not None
    assert ticket.resolution_breached_at is None


async def test_answered_ticket_does_not_breach_first_response(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Отметка первого ответа гасит соответствующий срок.

    Сотрудник ответил вовремя — наступление даты после этого нарушением не
    является, и будить им дежурного не за что.
    """
    requester, agent = await _people(pg_session)
    await factories.create_ticket(
        pg_session,
        requester_id=requester.id,
        status_id=STATUS_IN_PROGRESS,
        assignee_id=agent.id,
        first_response_due_at=utcnow() - timedelta(minutes=30),
        first_responded_at=utcnow() - timedelta(hours=1),
    )
    await pg_session.commit()

    assert await sla.escalate_overdue(pg_session, pg_valkey) == 0


async def test_paused_ticket_is_not_escalated(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Пока ждём ответа заявителя, время идёт не против поддержки."""
    requester, agent = await _people(pg_session)
    await _overdue(pg_session, requester, assignee_id=agent.id, status_id=STATUS_PENDING)

    assert await sla.escalate_overdue(pg_session, pg_valkey) == 0


async def test_closed_ticket_is_not_escalated(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """У закрытой заявки просроченный срок уже ничего не меняет."""
    requester, agent = await _people(pg_session)
    await _overdue(pg_session, requester, assignee_id=agent.id, status_id=STATUS_CLOSED)

    assert await sla.escalate_overdue(pg_session, pg_valkey) == 0


async def test_ticket_without_deadline_is_not_escalated(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Заявка без политики SLA срока не имеет и нарушить его не может."""
    requester, agent = await _people(pg_session)
    await factories.create_ticket(
        pg_session, requester_id=requester.id, status_id=STATUS_IN_PROGRESS, assignee_id=agent.id
    )
    await pg_session.commit()

    assert await sla.escalate_overdue(pg_session, pg_valkey) == 0


# --- Кого оповещаем --------------------------------------------------------- #


async def test_assignee_is_notified(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Письмо о нарушении уходит исполнителю."""
    requester, agent = await _people(pg_session)
    await _overdue(pg_session, requester, assignee_id=agent.id)

    await sla.escalate_overdue(pg_session, pg_valkey)

    emails = [
        item
        for item in await _notifications(pg_session)
        if item.channel is NotificationChannel.EMAIL
    ]
    assert [item.recipient for item in emails] == [agent.email]


async def test_requester_is_not_told_about_missed_deadline(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Заявителю о нарушении норматива не сообщают.

    Письмо «мы нарушили срок» решение не приближает, зато выносит наружу
    внутренние нормативы обслуживания.
    """
    requester, agent = await _people(pg_session)
    await _overdue(pg_session, requester, assignee_id=agent.id)

    await sla.escalate_overdue(pg_session, pg_valkey)

    recipients = {item.recipient for item in await _notifications(pg_session)}
    assert requester.email not in recipients


async def test_unassigned_ticket_escalates_to_whole_team(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Без исполнителя письмо уходит всей команде.

    Заявка не должна остаться без адресата именно потому, что её никто не взял.
    """
    requester, agent = await _people(pg_session)
    another = await factories.create_user(pg_session, role=ROLE_AGENT)
    team = await factories.create_team(pg_session, members=[agent.id, another.id])
    await _overdue(pg_session, requester, team_id=team.id)

    await sla.escalate_overdue(pg_session, pg_valkey)

    recipients = {item.recipient for item in await _notifications(pg_session)}
    assert recipients == {agent.email, another.email}


async def test_orphan_ticket_escalates_without_email(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Нарушение фиксируется, даже когда адресата нет.

    Отсутствие получателя не повод потерять сам факт: он нужен отчётности и
    виден в метрике эскалаций.
    """
    requester, _ = await _people(pg_session)
    ticket = await _overdue(pg_session, requester)

    assert await sla.escalate_overdue(pg_session, pg_valkey) == 1

    await pg_session.refresh(ticket)
    assert ticket.resolution_breached_at is not None
    assert await _notifications(pg_session) == []


async def test_batch_limit_is_respected(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Проход разбирает не больше заданного числа заявок.

    Ограничение защищает от ситуации, когда воркер простоял сутки: первый же
    проход после восстановления попытался бы разослать всё разом.
    """
    requester, agent = await _people(pg_session)
    for _ in range(3):
        await _overdue(pg_session, requester, assignee_id=agent.id)

    assert await sla.escalate_overdue(pg_session, pg_valkey, limit=2) == 2
    assert await sla.escalate_overdue(pg_session, pg_valkey, limit=2) == 1
