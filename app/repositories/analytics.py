"""Агрегирующие запросы отчётности (M15).

Считает СУБД: приложение получает готовые числа и заявки не читает. Выгрузка
тысяч строк ради среднего — это объём памяти, линейный числу заявок за период
([ADR-0018](../../docs/adr/0018-analytics-and-csat.md)).

Расплата за это — зависимость от диалекта, поэтому запросы отсюда проверяются
интеграционными тестами на настоящем PostgreSQL, а не быстрыми на SQLite.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import ColumnElement, Float, Integer, and_, case, cast, func, select

from app.db.models import Category, Priority, Ticket, TicketRating, TicketStatus, User

if TYPE_CHECKING:
    from datetime import date, datetime

    from sqlalchemy.ext.asyncio import AsyncSession

# Секунд в часе: агрегаты считаются в секундах, а показываются в часах.
_HOUR = 3600.0


class Summary(NamedTuple):
    """Сводка за период."""

    created: int
    resolved: int
    # Часы. Календарные, а не рабочие: величина отвечает на вопрос заявителя
    # «сколько я ждал», а ждал он и ночью (ADR-0018).
    avg_first_response_hours: float | None
    avg_resolution_hours: float | None
    # Заявки, по которым зафиксировано нарушение хотя бы одного срока. Отметку
    # ставит контроль SLA, и она уже учитывает рабочий календарь.
    breached: int


class AgentRow(NamedTuple):
    """Строка отчёта по сотрудникам."""

    user_id: str
    full_name: str
    assigned: int
    resolved: int
    avg_resolution_hours: float | None
    avg_rating: float | None
    ratings: int


class CategoryRow(NamedTuple):
    """Строка распределения по категориям."""

    category_id: int | None
    name: str
    total: int
    breached: int


class DayRow(NamedTuple):
    """Точка динамики по дням."""

    day: date
    created: int
    resolved: int


class RatingRow(NamedTuple):
    """Оценка заявителя вместе с заявкой."""

    ticket_id: int
    subject: str
    score: int
    comment: str | None
    created_at: datetime
    agent: str | None


def _seconds_between(start: Any, end: Any) -> ColumnElement[Any]:
    """Разница двух отметок времени в секундах.

    ``extract(epoch from ...)`` понимают и PostgreSQL, и SQLite через
    SQLAlchemy, но точность и типы у них разные — поэтому отчётность и
    проверяется на настоящей СУБД.
    """
    return func.extract("epoch", end) - func.extract("epoch", start)


def _within(column: Any, since: datetime, until: datetime) -> ColumnElement[bool]:
    """Условие попадания отметки в период.

    Правая граница исключается: сутки заканчиваются в полночь следующих, и
    заявка, созданная ровно в полночь, обязана попасть ровно в один период.
    """
    return and_(column >= since, column < until)


async def summary(db: AsyncSession, *, since: datetime, until: datetime) -> Summary:
    """Сводные показатели за период.

    Созданные и решённые считаются по разным отметкам: заявка, созданная в
    прошлом месяце и решённая в этом, попадает в «решено» этого месяца и в
    «создано» прошлого. Иначе сумма по месяцам не сходилась бы ни с чем.
    """
    breached = case(
        (
            (Ticket.first_response_breached_at.isnot(None))
            | (Ticket.resolution_breached_at.isnot(None)),
            1,
        ),
        else_=0,
    )

    row = (
        await db.execute(
            select(
                func.count().filter(_within(Ticket.created_at, since, until)),
                func.count().filter(_within(Ticket.resolved_at, since, until)),
                func.avg(_seconds_between(Ticket.created_at, Ticket.first_responded_at)).filter(
                    Ticket.first_responded_at.isnot(None)
                ),
                func.avg(_seconds_between(Ticket.created_at, Ticket.resolved_at)).filter(
                    _within(Ticket.resolved_at, since, until)
                ),
                func.sum(cast(breached, Integer)).filter(_within(Ticket.created_at, since, until)),
            )
        )
    ).one()

    return Summary(
        created=int(row[0] or 0),
        resolved=int(row[1] or 0),
        avg_first_response_hours=_to_hours(row[2]),
        avg_resolution_hours=_to_hours(row[3]),
        breached=int(row[4] or 0),
    )


def _to_hours(seconds: float | None) -> float | None:
    """Секунды в часы; ``None`` остаётся ``None``.

    Пустое среднее — это «не по чему считать», и подменять его нулём нельзя:
    ноль означал бы мгновенный ответ.
    """
    if seconds is None:
        return None
    return round(float(seconds) / _HOUR, 2)


async def by_agent(db: AsyncSession, *, since: datetime, until: datetime) -> list[AgentRow]:
    """Нагрузка и качество по сотрудникам.

    Нагрузка и оценка возвращаются вместе намеренно: порознь они вводят в
    заблуждение — быстрый сотрудник с низкой оценкой закрывает заявки, а не
    решает их.
    """
    ratings = (
        select(
            Ticket.assignee_id.label("assignee_id"),
            func.avg(cast(TicketRating.score, Float)).label("avg_score"),
            func.count().label("ratings"),
        )
        .join(Ticket, Ticket.id == TicketRating.ticket_id)
        .where(Ticket.assignee_id.isnot(None))
        .group_by(Ticket.assignee_id)
        .subquery()
    )

    rows = await db.execute(
        select(
            User.id,
            User.full_name,
            func.count().filter(_within(Ticket.created_at, since, until)),
            func.count().filter(_within(Ticket.resolved_at, since, until)),
            func.avg(_seconds_between(Ticket.created_at, Ticket.resolved_at)).filter(
                _within(Ticket.resolved_at, since, until)
            ),
            func.max(ratings.c.avg_score),
            func.max(ratings.c.ratings),
        )
        .join(Ticket, Ticket.assignee_id == User.id)
        .outerjoin(ratings, ratings.c.assignee_id == User.id)
        .group_by(User.id, User.full_name)
        .order_by(func.count().desc())
    )

    return [
        AgentRow(
            user_id=str(row[0]),
            full_name=row[1],
            assigned=int(row[2] or 0),
            resolved=int(row[3] or 0),
            avg_resolution_hours=_to_hours(row[4]),
            avg_rating=round(float(row[5]), 2) if row[5] is not None else None,
            ratings=int(row[6] or 0),
        )
        for row in rows
    ]


async def by_category(db: AsyncSession, *, since: datetime, until: datetime) -> list[CategoryRow]:
    """Распределение заявок по категориям.

    Заявки без категории попадают отдельной строкой: их доля и есть мера того,
    насколько работает классификация — и автоматическая, и ручная.
    """
    breached = case(
        (
            (Ticket.first_response_breached_at.isnot(None))
            | (Ticket.resolution_breached_at.isnot(None)),
            1,
        ),
        else_=0,
    )

    rows = await db.execute(
        select(Ticket.category_id, Category.name, func.count(), func.sum(cast(breached, Integer)))
        .outerjoin(Category, Category.id == Ticket.category_id)
        .where(_within(Ticket.created_at, since, until))
        .group_by(Ticket.category_id, Category.name)
        .order_by(func.count().desc())
    )

    return [
        CategoryRow(
            category_id=row[0],
            name=row[1] or "",
            total=int(row[2] or 0),
            breached=int(row[3] or 0),
        )
        for row in rows
    ]


async def by_day(db: AsyncSession, *, since: datetime, until: datetime) -> list[DayRow]:
    """Динамика по дням: сколько создано и сколько решено.

    Дни, в которые ничего не происходило, в выдачу не попадают: достраивать
    пустые точки — работа того, кто рисует график, а не того, кто считает.
    """
    created = (
        select(func.date(Ticket.created_at).label("day"), func.count().label("total"))
        .where(_within(Ticket.created_at, since, until))
        .group_by(func.date(Ticket.created_at))
        .subquery()
    )
    resolved = (
        select(func.date(Ticket.resolved_at).label("day"), func.count().label("total"))
        .where(_within(Ticket.resolved_at, since, until))
        .group_by(func.date(Ticket.resolved_at))
        .subquery()
    )

    rows = await db.execute(
        select(
            func.coalesce(created.c.day, resolved.c.day),
            func.coalesce(created.c.total, 0),
            func.coalesce(resolved.c.total, 0),
        )
        .select_from(created)
        .join(resolved, resolved.c.day == created.c.day, full=True)
        .order_by(func.coalesce(created.c.day, resolved.c.day))
    )

    return [DayRow(day=row[0], created=int(row[1] or 0), resolved=int(row[2] or 0)) for row in rows]


async def ratings(db: AsyncSession, *, since: datetime, until: datetime) -> list[RatingRow]:
    """Оценки заявителей за период вместе с заявками."""
    agent = User.__table__.alias("agent")

    rows = await db.execute(
        select(
            Ticket.id,
            Ticket.subject,
            TicketRating.score,
            TicketRating.comment,
            TicketRating.created_at,
            agent.c.full_name,
        )
        .join(Ticket, Ticket.id == TicketRating.ticket_id)
        .outerjoin(agent, agent.c.id == Ticket.assignee_id)
        .where(_within(TicketRating.created_at, since, until))
        .order_by(TicketRating.created_at.desc())
    )

    return [
        RatingRow(
            ticket_id=row[0],
            subject=row[1],
            score=row[2],
            comment=row[3],
            created_at=row[4],
            agent=row[5],
        )
        for row in rows
    ]


async def rating_for(db: AsyncSession, ticket_id: int) -> TicketRating | None:
    """Оценка конкретной заявки."""
    rows = await db.execute(select(TicketRating).where(TicketRating.ticket_id == ticket_id))
    return rows.scalars().first()


async def add_rating(db: AsyncSession, rating: TicketRating) -> TicketRating:
    """Сохранить оценку."""
    db.add(rating)
    await db.flush()
    return rating


async def status_counts(db: AsyncSession) -> list[tuple[str, int]]:
    """Сколько заявок в каждом статусе прямо сейчас.

    Без периода: это текущее состояние очереди, а не показатель за интервал.
    """
    rows = await db.execute(
        select(TicketStatus.code, func.count(Ticket.id))
        .outerjoin(Ticket, Ticket.status_id == TicketStatus.id)
        .group_by(TicketStatus.code, TicketStatus.id)
        .order_by(TicketStatus.id)
    )
    return [(row[0], int(row[1] or 0)) for row in rows]


async def priority_counts(
    db: AsyncSession, *, since: datetime, until: datetime
) -> list[tuple[str, int]]:
    """Распределение по приоритетам за период."""
    rows = await db.execute(
        select(Priority.code, func.count(Ticket.id))
        .join(Ticket, Ticket.priority_id == Priority.id)
        .where(_within(Ticket.created_at, since, until))
        .group_by(Priority.code, Priority.weight)
        .order_by(Priority.weight.desc())
    )
    return [(row[0], int(row[1] or 0)) for row in rows]
