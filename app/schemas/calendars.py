"""Схемы рабочих календарей (M15)."""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class WorkdayIn(BaseModel):
    """Рабочий интервал одного дня недели."""

    model_config = ConfigDict(extra="forbid")

    # Понедельник — 0, как в `datetime.weekday()`. Число, а не название: имена
    # дней переводятся, а ключ расписания обязан быть одинаковым во всех языках.
    weekday: Annotated[int, Field(ge=0, le=6)]
    starts_at: time
    ends_at: time


class WorkdayOut(WorkdayIn):
    """Рабочий интервал в ответе."""

    model_config = ConfigDict(from_attributes=True)


class CalendarIn(BaseModel):
    """Календарь вместе с недельным расписанием.

    Расписание передаётся целиком: его правят как единое целое, и частичное
    обновление оставило бы вторник от прежней версии, а среду от новой.
    """

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(min_length=2, max_length=100)]
    # Имя зоны IANA. Проверяется сервисом: смещение здесь не подойдёт — оно
    # меняется дважды в год там, где есть летнее время.
    timezone: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    workdays: list[WorkdayIn]


class HolidayIn(BaseModel):
    """Исключение календаря: праздник или перенос рабочего дня."""

    model_config = ConfigDict(extra="forbid")

    day: date
    name: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    # `true` означает перенос: суббота, ставшая рабочей. Тогда часы обязательны
    # — обычный ритм дня недели для такой даты не годится.
    is_working: bool = False
    starts_at: time | None = None
    ends_at: time | None = None


class HolidayOut(HolidayIn):
    """Исключение в ответе."""

    model_config = ConfigDict(from_attributes=True)


class CalendarOut(BaseModel):
    """Календарь целиком."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    timezone: str
    created_at: datetime
    workdays: list[WorkdayOut] = Field(default_factory=list)
    holidays: list[HolidayOut] = Field(default_factory=list)
