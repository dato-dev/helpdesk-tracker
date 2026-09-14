"""Доступ к данным рабочих календарей (M15)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.db.models import BusinessCalendar, CalendarHoliday, CalendarWorkday

if TYPE_CHECKING:
    from datetime import date

    from sqlalchemy.ext.asyncio import AsyncSession

# Связи объявлены с lazy="raise": расписание нужно почти всегда, и загружать
# его отдельными запросами на каждый день недели незачем.
_WITH_SCHEDULE = (
    selectinload(BusinessCalendar.workdays),
    selectinload(BusinessCalendar.holidays),
)


async def get(db: AsyncSession, calendar_id: int) -> BusinessCalendar | None:
    """Найти календарь вместе с расписанием и исключениями."""
    rows = await db.execute(
        select(BusinessCalendar).where(BusinessCalendar.id == calendar_id).options(*_WITH_SCHEDULE)
    )
    return rows.scalars().first()


async def by_name(db: AsyncSession, name: str) -> BusinessCalendar | None:
    """Найти календарь по имени."""
    rows = await db.execute(select(BusinessCalendar).where(BusinessCalendar.name == name))
    return rows.scalars().first()


async def listing(db: AsyncSession) -> list[BusinessCalendar]:
    """Все календари вместе с расписанием."""
    rows = await db.execute(
        select(BusinessCalendar).order_by(BusinessCalendar.name).options(*_WITH_SCHEDULE)
    )
    return list(rows.scalars().all())


async def add(db: AsyncSession, calendar: BusinessCalendar) -> BusinessCalendar:
    """Сохранить календарь."""
    db.add(calendar)
    await db.flush()
    return calendar


async def replace_workdays(
    db: AsyncSession, calendar: BusinessCalendar, intervals: list[CalendarWorkday]
) -> None:
    """Заменить недельное расписание целиком.

    Целиком, а не по дням: расписание правят как единое целое, и частичное
    обновление оставило бы вторник от прежней версии, а среду от новой.
    """
    calendar.workdays.clear()
    calendar.workdays.extend(intervals)
    await db.flush()


async def holiday(db: AsyncSession, calendar_id: int, day: date) -> CalendarHoliday | None:
    """Найти исключение календаря на дату."""
    rows = await db.execute(
        select(CalendarHoliday).where(
            CalendarHoliday.calendar_id == calendar_id, CalendarHoliday.day == day
        )
    )
    return rows.scalars().first()


async def add_holiday(db: AsyncSession, item: CalendarHoliday) -> CalendarHoliday:
    """Добавить исключение."""
    db.add(item)
    await db.flush()
    return item


async def remove_holiday(db: AsyncSession, item: CalendarHoliday) -> None:
    """Убрать исключение."""
    await db.delete(item)
    await db.flush()


async def remove(db: AsyncSession, calendar: BusinessCalendar) -> None:
    """Удалить календарь.

    Политика SLA, которая на него ссылается, не даст этого сделать: связь
    объявлена с ON DELETE RESTRICT, и отказ приходит из базы.
    """
    await db.delete(calendar)
    await db.flush()
