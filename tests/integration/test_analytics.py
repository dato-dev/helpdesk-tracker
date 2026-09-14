"""Арифметика отчётности на настоящем PostgreSQL (M15).

Показатели считает СУБД, поэтому проверяются они здесь: на SQLite совпали бы
не все типы и не все функции, а расхождение обнаружилось бы на стенде
([ADR-0018](../../docs/adr/0018-analytics-and-csat.md)).

Отметки времени задаются вручную: среднее время решения нельзя проверить на
заявках, прожитых за миллисекунды теста.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from app.core.clock import utcnow
from app.db.models import TicketRating
from app.domain.tickets import TicketStatusCode
from app.repositories import analytics as repo
from tests import factories

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db.models import Ticket, User

pytestmark = pytest.mark.integration

STATUS = factories.STATUS_IDS


async def _resolved_ticket(
    db: AsyncSession,
    *,
    requester: User,
    assignee: User | None = None,
    age_hours: float,
    response_hours: float | None = None,
    resolution_hours: float | None = None,
    breached: bool = False,
    category_id: int | None = None,
) -> Ticket:
    """Заявка с заданной историей: когда создана, отвечена и решена."""
    created_at = utcnow() - timedelta(hours=age_hours)
    ticket = await factories.create_ticket(
        db,
        requester_id=requester.id,
        assignee_id=assignee.id if assignee else None,
        category_id=category_id,
        status_id=STATUS[TicketStatusCode.CLOSED]
        if resolution_hours
        else STATUS[TicketStatusCode.NEW],
    )
    ticket.created_at = created_at
    if response_hours is not None:
        ticket.first_responded_at = created_at + timedelta(hours=response_hours)
    if resolution_hours is not None:
        ticket.resolved_at = created_at + timedelta(hours=resolution_hours)
    if breached:
        ticket.resolution_breached_at = created_at + timedelta(hours=1)
    await db.flush()
    return ticket


# --- Сводка ------------------------------------------------------------------------- #


async def test_average_times_are_measured_in_hours(pg_session: AsyncSession) -> None:
    """Средние время реакции и решения считаются в часах.

    Величины календарные: они отвечают на вопрос заявителя «сколько я ждал», а
    ждал он и ночью.
    """
    user = await factories.create_user(pg_session)
    await _resolved_ticket(
        pg_session, requester=user, age_hours=10, response_hours=1, resolution_hours=5
    )
    await _resolved_ticket(
        pg_session, requester=user, age_hours=10, response_hours=3, resolution_hours=7
    )

    now = utcnow()
    summary = await repo.summary(pg_session, since=now - timedelta(days=1), until=now)

    assert summary.avg_first_response_hours == pytest.approx(2.0, abs=0.01)
    assert summary.avg_resolution_hours == pytest.approx(6.0, abs=0.01)


async def test_created_and_resolved_are_counted_by_different_marks(
    pg_session: AsyncSession,
) -> None:
    """Заявка, созданная до периода и решённая внутри, считается решённой.

    Иначе сумма по месяцам не сходилась бы ни с чем: заявка жила бы в отчёте
    того месяца, в котором её завели, и «решено» показывало бы не то.
    """
    user = await factories.create_user(pg_session)
    # Создана десять суток назад, решена час назад.
    await _resolved_ticket(pg_session, requester=user, age_hours=240, resolution_hours=239)

    now = utcnow()
    summary = await repo.summary(pg_session, since=now - timedelta(days=2), until=now)

    assert summary.created == 0
    assert summary.resolved == 1


async def test_empty_period_has_no_average(pg_session: AsyncSession) -> None:
    """Пустое среднее остаётся пустым, а не превращается в ноль.

    Ноль означал бы мгновенный ответ — это другое утверждение.
    """
    now = utcnow()
    summary = await repo.summary(pg_session, since=now - timedelta(days=1), until=now)

    assert summary.created == 0
    assert summary.avg_resolution_hours is None


async def test_breaches_are_counted_by_their_marks(pg_session: AsyncSession) -> None:
    """Нарушения считаются по отметкам, а не пересчитываются заново.

    Отметку поставил контроль сроков, и она уже учитывает рабочий календарь —
    отчёт её только складывает.
    """
    user = await factories.create_user(pg_session)
    await _resolved_ticket(pg_session, requester=user, age_hours=5, breached=True)
    await _resolved_ticket(pg_session, requester=user, age_hours=5)

    now = utcnow()
    summary = await repo.summary(pg_session, since=now - timedelta(days=1), until=now)

    assert summary.created == 2
    assert summary.breached == 1


# --- Разрезы ------------------------------------------------------------------------- #


async def test_agent_row_joins_load_and_rating(pg_session: AsyncSession) -> None:
    """Нагрузка и оценка приходят одной строкой.

    Порознь они вводят в заблуждение: быстрый сотрудник с низкой оценкой
    закрывает заявки, а не решает их.
    """
    requester = await factories.create_user(pg_session)
    agent = await factories.create_user(pg_session)
    ticket = await _resolved_ticket(
        pg_session, requester=requester, assignee=agent, age_hours=8, resolution_hours=4
    )
    pg_session.add(TicketRating(ticket_id=ticket.id, author_id=requester.id, score=4))
    await pg_session.flush()

    now = utcnow()
    rows = await repo.by_agent(pg_session, since=now - timedelta(days=1), until=now)

    row = next(item for item in rows if item.user_id == str(agent.id))
    assert row.assigned == 1
    assert row.resolved == 1
    assert row.avg_resolution_hours == pytest.approx(4.0, abs=0.01)
    assert row.avg_rating == pytest.approx(4.0)
    assert row.ratings == 1


async def test_tickets_without_category_are_a_row_of_their_own(
    pg_session: AsyncSession,
) -> None:
    """Заявки без категории попадают отдельной строкой.

    Их доля и есть мера того, насколько работает классификация — и
    автоматическая, и ручная.
    """
    user = await factories.create_user(pg_session)
    await _resolved_ticket(pg_session, requester=user, age_hours=2)
    await _resolved_ticket(pg_session, requester=user, age_hours=2, category_id=1)

    now = utcnow()
    rows = await repo.by_category(pg_session, since=now - timedelta(days=1), until=now)

    without = next(item for item in rows if item.category_id is None)
    assert without.total == 1


async def test_dynamics_counts_both_sides_of_the_day(pg_session: AsyncSession) -> None:
    """Динамика показывает и созданные, и решённые за день.

    Заявка, решённая в тот же день, попадает в обе величины — и это верно: день
    отвечает на два вопроса сразу.
    """
    user = await factories.create_user(pg_session)
    await _resolved_ticket(pg_session, requester=user, age_hours=3, resolution_hours=1)

    now = utcnow()
    rows = await repo.by_day(pg_session, since=now - timedelta(days=1), until=now)

    today = next(item for item in rows if item.created or item.resolved)
    assert today.created == 1
    assert today.resolved == 1


async def test_ratings_carry_the_agent(pg_session: AsyncSession) -> None:
    """Оценка приходит вместе с исполнителем: отзыв адресован работе, а не системе."""
    requester = await factories.create_user(pg_session)
    agent = await factories.create_user(pg_session, full_name="Дежурный по печати")
    ticket = await _resolved_ticket(
        pg_session, requester=requester, assignee=agent, age_hours=4, resolution_hours=2
    )
    pg_session.add(
        TicketRating(ticket_id=ticket.id, author_id=requester.id, score=5, comment="Спасибо")
    )
    await pg_session.flush()

    now = utcnow()
    rows = await repo.ratings(pg_session, since=now - timedelta(days=1), until=now)

    assert rows[0].agent == "Дежурный по печати"
    assert rows[0].comment == "Спасибо"


async def test_rating_is_unique_per_ticket(pg_session: AsyncSession) -> None:
    """Вторая оценка той же заявки не вставляется.

    Иначе показатель зависел бы от настойчивости, а не от качества работы.
    """
    from sqlalchemy.exc import IntegrityError  # noqa: PLC0415 — нужен только здесь

    user = await factories.create_user(pg_session)
    ticket = await _resolved_ticket(pg_session, requester=user, age_hours=2, resolution_hours=1)
    pg_session.add(TicketRating(ticket_id=ticket.id, author_id=user.id, score=5))
    await pg_session.flush()

    pg_session.add(TicketRating(ticket_id=ticket.id, author_id=user.id, score=1))
    with pytest.raises(IntegrityError):
        await pg_session.flush()


async def test_score_outside_the_scale_is_rejected(pg_session: AsyncSession) -> None:
    """Оценка вне шкалы отвергается базой, а не только формой."""
    from sqlalchemy.exc import IntegrityError  # noqa: PLC0415 — нужен только здесь

    user = await factories.create_user(pg_session)
    ticket = await _resolved_ticket(pg_session, requester=user, age_hours=2, resolution_hours=1)

    pg_session.add(TicketRating(ticket_id=ticket.id, author_id=user.id, score=7))
    with pytest.raises(IntegrityError):
        await pg_session.flush()
