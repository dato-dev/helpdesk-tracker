"""Рабочие календари: справочник и сборка расписания (M15).

Обоснование — [ADR-0016](../../docs/adr/0016-working-time-calendar.md). Здесь
две разные обязанности: вести справочник (это делает администратор) и
превращать его строки в ``domain.worktime.Schedule``, по которому считаются
сроки.

Проверки часового пояса и интервалов выполняются при сохранении, а не при
расчёте: неверная зона, обнаруженная на первой же заявке, означала бы, что
заявку невозможно создать, а причина — в справочнике, куда никто не смотрит.
"""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING

from loguru import logger

from app.core.errors import ConflictError, NotFoundError, RuleViolationError
from app.db.models import BusinessCalendar, CalendarHoliday, CalendarWorkday
from app.domain.worktime import (
    WEEKDAYS,
    Interval,
    Schedule,
    UnknownTimezoneError,
    resolve_timezone,
)
from app.repositories import calendars as repo

if TYPE_CHECKING:
    from datetime import date

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.schemas.calendars import CalendarIn, HolidayIn


def _checked_timezone(name: str) -> str:
    """Проверить имя зоны и вернуть его же.

    Зона приходит из формы администратора; опечатка в ней должна отвергаться
    сразу и с внятным текстом.
    """
    try:
        resolve_timezone(name)
    except UnknownTimezoneError as exc:
        raise RuleViolationError(str(exc)) from exc
    return name


def _intervals(payload: CalendarIn) -> list[CalendarWorkday]:
    """Развернуть расписание из запроса в строки таблицы.

    Пересечения внутри одного дня отвергаются: два наложенных интервала
    означали бы, что одна и та же минута рабочая дважды, и норматив в восемь
    часов исчерпывался бы за четыре.
    """
    rows: list[CalendarWorkday] = []
    for item in payload.workdays:
        if not 0 <= item.weekday < WEEKDAYS:
            raise RuleViolationError("День недели задаётся числом от 0 (понедельник) до 6")
        if item.ends_at <= item.starts_at:
            raise RuleViolationError("Начало рабочего интервала должно быть раньше окончания")
        rows.append(
            CalendarWorkday(weekday=item.weekday, starts_at=item.starts_at, ends_at=item.ends_at)
        )

    for weekday in range(WEEKDAYS):
        same_day = sorted(
            (row for row in rows if row.weekday == weekday), key=lambda row: row.starts_at
        )
        for previous, current in pairwise(same_day):
            if current.starts_at < previous.ends_at:
                raise RuleViolationError("Рабочие интервалы одного дня не должны пересекаться")

    if not rows:
        raise RuleViolationError("В календаре должен быть хотя бы один рабочий интервал")
    return rows


async def listing(db: AsyncSession) -> list[BusinessCalendar]:
    """Все календари."""
    return await repo.listing(db)


async def get(db: AsyncSession, calendar_id: int) -> BusinessCalendar:
    """Найти календарь или сообщить, что его нет."""
    calendar = await repo.get(db, calendar_id)
    if calendar is None:
        raise NotFoundError("Календарь не найден")
    return calendar


async def create(db: AsyncSession, payload: CalendarIn) -> BusinessCalendar:
    """Завести календарь вместе с недельным расписанием."""
    if await repo.by_name(db, payload.name) is not None:
        raise ConflictError("Календарь с таким названием уже есть")

    calendar = BusinessCalendar(name=payload.name, timezone=_checked_timezone(payload.timezone))
    calendar.workdays.extend(_intervals(payload))
    await repo.add(db, calendar)
    await db.commit()

    logger.info("Заведён рабочий календарь {name}", name=calendar.name)
    return await get(db, calendar.id)


async def update(db: AsyncSession, calendar_id: int, payload: CalendarIn) -> BusinessCalendar:
    """Изменить календарь.

    Сроки уже созданных заявок не пересчитываются: норматив был посчитан по
    правилам, действовавшим в момент поступления, и менять его задним числом
    значило бы, что отчёт за прошлый месяц меняется от правки справочника.
    """
    calendar = await get(db, calendar_id)

    existing = await repo.by_name(db, payload.name)
    if existing is not None and existing.id != calendar_id:
        raise ConflictError("Календарь с таким названием уже есть")

    calendar.name = payload.name
    calendar.timezone = _checked_timezone(payload.timezone)
    await repo.replace_workdays(db, calendar, _intervals(payload))
    await db.commit()
    return await get(db, calendar_id)


async def delete(db: AsyncSession, calendar_id: int) -> None:
    """Удалить календарь, если на него никто не ссылается."""
    calendar = await get(db, calendar_id)
    await repo.remove(db, calendar)
    await db.commit()


async def add_holiday(db: AsyncSession, calendar_id: int, payload: HolidayIn) -> CalendarHoliday:
    """Добавить исключение — праздник или перенос рабочего дня."""
    await get(db, calendar_id)

    if await repo.holiday(db, calendar_id, payload.day) is not None:
        raise ConflictError("Исключение на эту дату уже есть")

    starts_at, ends_at = payload.starts_at, payload.ends_at
    if payload.is_working and (starts_at is None or ends_at is None):
        raise RuleViolationError("У рабочего дня-исключения должны быть заданы часы")
    if starts_at is not None and ends_at is not None and ends_at <= starts_at:
        raise RuleViolationError("Начало рабочего интервала должно быть раньше окончания")

    item = CalendarHoliday(
        calendar_id=calendar_id,
        day=payload.day,
        name=payload.name,
        is_working=payload.is_working,
        starts_at=payload.starts_at,
        ends_at=payload.ends_at,
    )
    await repo.add_holiday(db, item)
    await db.commit()
    return item


async def delete_holiday(db: AsyncSession, calendar_id: int, day: date) -> None:
    """Убрать исключение."""
    item = await repo.holiday(db, calendar_id, day)
    if item is None:
        raise NotFoundError("Исключение не найдено")
    await repo.remove_holiday(db, item)
    await db.commit()


def build_schedule(calendar: BusinessCalendar) -> Schedule:
    """Собрать расписание для доменного расчёта.

    Единственное место, где строки справочника превращаются в правило. Связи
    обязаны быть загружены (``repositories.calendars`` делает это через
    ``selectinload``): они объявлены с ``lazy="raise"``.
    """
    week: dict[int, tuple[Interval, ...]] = {}
    for row in sorted(calendar.workdays, key=lambda item: (item.weekday, item.starts_at)):
        week.setdefault(row.weekday, ())
        week[row.weekday] = (*week[row.weekday], Interval(start=row.starts_at, end=row.ends_at))

    exceptions: dict[date, tuple[Interval, ...]] = {}
    for item in calendar.holidays:
        if item.is_working and item.starts_at is not None and item.ends_at is not None:
            exceptions[item.day] = (Interval(start=item.starts_at, end=item.ends_at),)
        else:
            # Пустой набор интервалов означает выходной: правило дня недели он
            # перекрывает целиком.
            exceptions[item.day] = ()

    return Schedule(timezone=resolve_timezone(calendar.timezone), week=week, exceptions=exceptions)


async def schedule_for(db: AsyncSession, calendar_id: int | None) -> Schedule | None:
    """Расписание политики SLA.

    ``None`` означает «считать в календарном времени» — политика без
    календаря ведёт себя как до M15 (ADR-0004).
    """
    if calendar_id is None:
        return None
    return build_schedule(await get(db, calendar_id))
