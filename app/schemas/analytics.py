"""Схемы отчётности и оценок (M15)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class SummaryOut(BaseModel):
    """Сводные показатели за период.

    Часы календарные: величина отвечает на вопрос заявителя «сколько я ждал», а
    ждал он и ночью. Нарушения срока при этом считает рабочий календарь — их
    отметки поставил контроль SLA (ADR-0018).
    """

    created: int
    resolved: int
    avg_first_response_hours: float | None = None
    avg_resolution_hours: float | None = None
    breached: int
    # Доля нарушений среди созданных за период. Считается сервером: клиент,
    # делящий сам, однажды разделит на ноль.
    breached_share: float


class AgentOut(BaseModel):
    """Строка отчёта по сотрудникам."""

    user_id: str
    full_name: str
    assigned: int
    resolved: int
    avg_resolution_hours: float | None = None
    avg_rating: float | None = None
    ratings: int


class CategoryStatOut(BaseModel):
    """Распределение по категориям."""

    category_id: int | None = None
    name: str
    total: int
    breached: int


class DayOut(BaseModel):
    """Точка динамики."""

    day: date
    created: int
    resolved: int


class CountOut(BaseModel):
    """Пара «код — количество» для справочных разрезов."""

    code: str
    total: int


class ReportOut(BaseModel):
    """Отчёт целиком."""

    since: datetime
    until: datetime
    days: int
    summary: SummaryOut
    agents: list[AgentOut] = Field(default_factory=list)
    categories: list[CategoryStatOut] = Field(default_factory=list)
    dynamics: list[DayOut] = Field(default_factory=list)
    statuses: list[CountOut] = Field(default_factory=list)
    priorities: list[CountOut] = Field(default_factory=list)


class RatingIn(BaseModel):
    """Оценка заявителя."""

    model_config = ConfigDict(extra="forbid")

    score: Annotated[int, Field(ge=1, le=5)]
    comment: Annotated[str, StringConstraints(max_length=2000)] | None = None


class RatingOut(BaseModel):
    """Оценка в ответе."""

    model_config = ConfigDict(from_attributes=True)

    ticket_id: int
    score: int
    comment: str | None = None
    created_at: datetime


class RatingRowOut(BaseModel):
    """Оценка вместе с заявкой — для отчёта."""

    ticket_id: int
    subject: str
    score: int
    comment: str | None = None
    created_at: datetime
    agent: str | None = None
