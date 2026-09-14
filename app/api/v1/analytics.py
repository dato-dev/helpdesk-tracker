"""Отчётность и оценки заявителей (M15).

Отчёты — сотруднику: они считаются по всем заявкам, и заявителю там делать
нечего. Оценку, наоборот, ставит заявитель на своей заявке
([ADR-0018](../../../docs/adr/0018-analytics-and-csat.md)).

Выгрузка отдаётся в CSV с меткой порядка байт: XLSX потребовал бы зависимости
ради формата, который Excel и так открывает.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Response, status

from app.core.deps import CurrentUserDep, DbDep, StaffDep
from app.schemas.analytics import (
    AgentOut,
    CategoryStatOut,
    CountOut,
    DayOut,
    RatingIn,
    RatingOut,
    RatingRowOut,
    ReportOut,
    SummaryOut,
)
from app.services import analytics as service

router = APIRouter()

# Имена файлов выгрузки. Латиницей: имя файла в заголовке Content-Disposition
# требует отдельного кодирования для не-ASCII, а получателю важнее содержимое.
_FILES = {"agents": "agents.csv", "categories": "categories.csv", "dynamics": "dynamics.csv"}

DaysParam = Annotated[int, Query(ge=1, le=service.MAX_DAYS, description="Период в днях")]


@router.get(
    "/report",
    response_model=ReportOut,
    operation_id="getAnalyticsReport",
    summary="Отчёт за период",
)
async def get_report(db: DbDep, _: StaffDep, days: DaysParam = service.DEFAULT_DAYS) -> ReportOut:
    """Собрать отчёт: сводка, сотрудники, категории, динамика."""
    data = await service.report(db, days)
    created = data.summary.created

    return ReportOut(
        since=data.period.since,
        until=data.period.until,
        days=data.period.days,
        summary=SummaryOut(
            created=created,
            resolved=data.summary.resolved,
            avg_first_response_hours=data.summary.avg_first_response_hours,
            avg_resolution_hours=data.summary.avg_resolution_hours,
            breached=data.summary.breached,
            # Деление на ноль — не «ошибка клиента», а пустой период.
            breached_share=round(data.summary.breached / created, 4) if created else 0.0,
        ),
        agents=[AgentOut(**row._asdict()) for row in data.agents],
        categories=[CategoryStatOut(**row._asdict()) for row in data.categories],
        dynamics=[DayOut(**row._asdict()) for row in data.days],
        statuses=[CountOut(code=code, total=total) for code, total in data.statuses],
        priorities=[CountOut(code=code, total=total) for code, total in data.priorities],
    )


@router.get(
    "/ratings",
    response_model=list[RatingRowOut],
    operation_id="listRatings",
    summary="Оценки заявителей",
)
async def list_ratings(
    db: DbDep, _: StaffDep, days: DaysParam = service.DEFAULT_DAYS
) -> list[RatingRowOut]:
    """Вернуть оценки за период вместе с заявками."""
    return [RatingRowOut(**row._asdict()) for row in await service.ratings(db, days)]


@router.get(
    "/export/{report}",
    operation_id="exportReport",
    summary="Выгрузка отчёта в CSV",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV с меткой порядка байт"}},
)
async def export_report(
    report: str, db: DbDep, _: StaffDep, days: DaysParam = service.DEFAULT_DAYS
) -> Response:
    """Выгрузить один из разрезов отчёта.

    Разделитель — точка с запятой, дробная часть — через запятую: Excel в
    русской локали иначе складывает строку в одну ячейку и считает числа
    текстом.
    """
    data = await service.report(db, days)
    builders = {
        "agents": service.agents_csv,
        "categories": service.categories_csv,
        "dynamics": service.days_csv,
    }
    builder = builders.get(report)
    if builder is None:
        from app.core.errors import NotFoundError  # noqa: PLC0415 — цикл импорта

        raise NotFoundError("Такого отчёта нет")

    return Response(
        content=builder(data),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{_FILES[report]}"'},
    )


@router.get(
    "/tickets/{ticket_id}/rating",
    response_model=RatingOut | None,
    operation_id="getTicketRating",
    summary="Оценка заявки",
)
async def get_rating(ticket_id: int, db: DbDep, _: CurrentUserDep) -> RatingOut | None:
    """Вернуть оценку заявки, если она есть.

    Доступна всем, кто видит саму заявку: заявителю — чтобы не оценить дважды,
    сотруднику — чтобы увидеть отзыв о своей работе.
    """
    rating = await service.rating_of(db, ticket_id)
    return RatingOut.model_validate(rating) if rating is not None else None


@router.post(
    "/tickets/{ticket_id}/rating",
    response_model=RatingOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="rateTicket",
    summary="Оценить работу по заявке",
)
async def rate_ticket(
    ticket_id: int, payload: RatingIn, db: DbDep, user: CurrentUserDep
) -> RatingOut:
    """Принять оценку заявителя.

    Оценивает автор заявки и только завершённую работу: сотрудник, оценивающий
    сам себя, сделал бы показатель бессмысленным.
    """
    rating = await service.rate(db, ticket_id, user, score=payload.score, comment=payload.comment)
    return RatingOut.model_validate(rating)
