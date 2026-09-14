"""Рабочие календари (M15).

Чтение доступно любому вошедшему: по календарю видно, почему у заявки такой
срок, и прятать это от сотрудника незачем. Изменение — администратору: правка
расписания меняет сроки всех заявок, созданных после неё.

Сроки уже созданных заявок не пересчитываются
([ADR-0016](../../../docs/adr/0016-working-time-calendar.md)).
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, status

from app.core.deps import AdminDep, CurrentUserDep, DbDep
from app.schemas.calendars import CalendarIn, CalendarOut, HolidayIn, HolidayOut
from app.services import calendars as service

router = APIRouter()


@router.get(
    "/",
    response_model=list[CalendarOut],
    operation_id="listCalendars",
    summary="Рабочие календари",
)
async def list_calendars(db: DbDep, _: CurrentUserDep) -> list[CalendarOut]:
    """Вернуть календари вместе с расписанием и исключениями."""
    return [CalendarOut.model_validate(item) for item in await service.listing(db)]


@router.get(
    "/{calendar_id}",
    response_model=CalendarOut,
    operation_id="getCalendar",
    summary="Календарь целиком",
)
async def get_calendar(calendar_id: int, db: DbDep, _: CurrentUserDep) -> CalendarOut:
    """Вернуть один календарь."""
    return CalendarOut.model_validate(await service.get(db, calendar_id))


@router.post(
    "/",
    response_model=CalendarOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createCalendar",
    summary="Завести календарь",
)
async def create_calendar(payload: CalendarIn, db: DbDep, _: AdminDep) -> CalendarOut:
    """Завести календарь вместе с недельным расписанием."""
    return CalendarOut.model_validate(await service.create(db, payload))


@router.put(
    "/{calendar_id}",
    response_model=CalendarOut,
    operation_id="updateCalendar",
    summary="Изменить календарь",
)
async def update_calendar(
    calendar_id: int, payload: CalendarIn, db: DbDep, _: AdminDep
) -> CalendarOut:
    """Заменить календарь и его расписание.

    PUT, а не PATCH: расписание передаётся целиком, потому что правят его как
    единое целое.
    """
    return CalendarOut.model_validate(await service.update(db, calendar_id, payload))


@router.delete(
    "/{calendar_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteCalendar",
    summary="Удалить календарь",
)
async def delete_calendar(calendar_id: int, db: DbDep, _: AdminDep) -> None:
    """Удалить календарь.

    Календарь, на который ссылается политика SLA, удалить нельзя: иначе её
    сроки молча вернулись бы к круглосуточному отсчёту.
    """
    await service.delete(db, calendar_id)


@router.post(
    "/{calendar_id}/holidays",
    response_model=HolidayOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="addCalendarHoliday",
    summary="Добавить праздник или перенос",
)
async def add_holiday(calendar_id: int, payload: HolidayIn, db: DbDep, _: AdminDep) -> HolidayOut:
    """Добавить исключение календаря.

    Производственный календарь вводится администратором, а не приходит с
    миграцией: у внешних данных есть срок годности, и вшитый список молча
    устарел бы через год.
    """
    return HolidayOut.model_validate(await service.add_holiday(db, calendar_id, payload))


@router.delete(
    "/{calendar_id}/holidays/{day}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteCalendarHoliday",
    summary="Убрать праздник или перенос",
)
async def delete_holiday(calendar_id: int, day: date, db: DbDep, _: AdminDep) -> None:
    """Убрать исключение календаря."""
    await service.delete_holiday(db, calendar_id, day)
