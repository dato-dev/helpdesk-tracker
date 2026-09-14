"""Отчётность и оценки заявителей (M15).

Обоснование — [ADR-0018](../../docs/adr/0018-analytics-and-csat.md). Сервис
переводит период в границы, зовёт агрегаты и собирает выгрузку; сами подсчёты
делает СУБД.

Период задаётся числом дней и всегда заканчивается «сейчас»: отчёт, у которого
границы задаются вручную, первым делом показывают за неправильный интервал.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from app.core.clock import utcnow
from app.core.errors import NotFoundError, RuleViolationError
from app.db.models import TicketRating
from app.domain.tickets import TicketStatusCode
from app.repositories import analytics as repo
from app.repositories import reference as reference_repo
from app.repositories import tickets as tickets_repo

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.deps import CurrentUser

# Период по умолчанию и его предел. Год — граница разумного: отчёт за пять лет
# по дням превращается в две тысячи точек, которые никто не читает.
DEFAULT_DAYS = 30
MAX_DAYS = 366

# Оценку принимаем только по завершённой работе: оценивать незаконченное нечего.
RATEABLE_STATUSES = frozenset({TicketStatusCode.RESOLVED, TicketStatusCode.CLOSED})

# Метка порядка байт. Без неё Excel в русской локали читает UTF-8 как набор
# символов, и первое, что делает получатель отчёта, — жалуется на кракозябры.
_BOM = "﻿"


@dataclass(frozen=True, slots=True)
class Period:
    """Границы отчётного периода."""

    since: datetime
    until: datetime
    days: int


def period(days: int | None = None) -> Period:
    """Собрать период в днях, считая назад от текущего момента."""
    span = days or DEFAULT_DAYS
    if not 1 <= span <= MAX_DAYS:
        raise RuleViolationError(f"Период задаётся числом дней от 1 до {MAX_DAYS}")
    until = utcnow()
    return Period(since=until - timedelta(days=span), until=until, days=span)


@dataclass(frozen=True, slots=True)
class Report:
    """Отчёт целиком: сводка и разрезы."""

    period: Period
    summary: repo.Summary
    agents: list[repo.AgentRow]
    categories: list[repo.CategoryRow]
    days: list[repo.DayRow]
    statuses: list[tuple[str, int]]
    priorities: list[tuple[str, int]]


async def report(db: AsyncSession, days: int | None = None) -> Report:
    """Собрать отчёт за период.

    Разрезы считаются отдельными запросами, а не одним: соединение всех
    группировок в один запрос дало бы декартово произведение строк, из которого
    числа пришлось бы доставать делением.
    """
    span = period(days)
    return Report(
        period=span,
        summary=await repo.summary(db, since=span.since, until=span.until),
        agents=await repo.by_agent(db, since=span.since, until=span.until),
        categories=await repo.by_category(db, since=span.since, until=span.until),
        days=await repo.by_day(db, since=span.since, until=span.until),
        statuses=await repo.status_counts(db),
        priorities=await repo.priority_counts(db, since=span.since, until=span.until),
    )


async def ratings(db: AsyncSession, days: int | None = None) -> list[repo.RatingRow]:
    """Оценки заявителей за период."""
    span = period(days)
    return await repo.ratings(db, since=span.since, until=span.until)


def to_csv(rows: list[list[str]], header: list[str]) -> str:
    """Собрать CSV с меткой порядка байт.

    Разделитель — точка с запятой: Excel в русской локали разбирает запятую как
    десятичный знак и складывает всю строку в одну ячейку.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(header)
    writer.writerows(rows)
    return _BOM + buffer.getvalue()


def agents_csv(report_data: Report) -> str:
    """Выгрузка отчёта по сотрудникам."""
    return to_csv(
        [
            [
                row.full_name,
                str(row.assigned),
                str(row.resolved),
                _number(row.avg_resolution_hours),
                _number(row.avg_rating),
                str(row.ratings),
            ]
            for row in report_data.agents
        ],
        ["Сотрудник", "Заявок", "Решено", "Среднее решение, ч", "Оценка", "Оценок"],
    )


def categories_csv(report_data: Report) -> str:
    """Выгрузка распределения по категориям."""
    return to_csv(
        [
            [row.name or "Без категории", str(row.total), str(row.breached)]
            for row in report_data.categories
        ],
        ["Категория", "Заявок", "С нарушением срока"],
    )


def days_csv(report_data: Report) -> str:
    """Выгрузка динамики по дням."""
    return to_csv(
        [[str(row.day), str(row.created), str(row.resolved)] for row in report_data.days],
        ["Дата", "Создано", "Решено"],
    )


def _number(value: float | None) -> str:
    """Число для выгрузки.

    Дробная часть отделяется запятой: Excel в русской локали точку в числе не
    распознаёт и выравнивает такую ячейку как текст.
    """
    if value is None:
        return ""
    return str(value).replace(".", ",")


async def rate(
    db: AsyncSession, ticket_id: int, user: CurrentUser, *, score: int, comment: str | None
) -> TicketRating:
    """Принять оценку заявителя.

    Оценивает автор заявки: качество работы службы поддержки оценивает тот, для
    кого её выполняли. Сотрудник, поставивший оценку своей же работе, сделал бы
    показатель бессмысленным.
    """
    ticket = await tickets_repo.get(db, ticket_id)
    if ticket is None:
        raise NotFoundError("Заявка не найдена")
    if ticket.requester_id != user.id:
        # Не «нет прав», а «не найдена» — по тем же правилам видимости, что и
        # сама заявка: подтверждать её существование постороннему незачем.
        raise NotFoundError("Заявка не найдена")

    status = await reference_repo.get_status(db, ticket.status_id)
    if status is None or status.code not in {str(code) for code in RATEABLE_STATUSES}:
        raise RuleViolationError("Оценить можно решённую или закрытую заявку")

    if await repo.rating_for(db, ticket_id) is not None:
        raise RuleViolationError("Заявка уже оценена")

    rating = TicketRating(
        ticket_id=ticket_id,
        author_id=user.id,
        score=score,
        comment=(comment or "").strip() or None,
    )
    await repo.add_rating(db, rating)
    await db.commit()
    return rating


async def rating_of(db: AsyncSession, ticket_id: int) -> TicketRating | None:
    """Оценка заявки, если она есть."""
    return await repo.rating_for(db, ticket_id)
