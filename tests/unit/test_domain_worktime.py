"""Арифметика рабочего времени (M15).

Главная проверка milestone'а: заявка, поступившая в пятницу вечером, не должна
«просрочиться» за выходные. Дальше — границы, на которых такие расчёты и
ломаются: ночь, праздник, перенос рабочего дня, переход на летнее время.

Все моменты задаются в UTC, а проверяются в местном времени календаря: именно
так они и живут в системе.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time

import pytest

from app.domain.worktime import (
    Interval,
    Schedule,
    UnknownTimezoneError,
    add_working_time,
    is_working_moment,
    resolve_timezone,
    working_minutes_between,
)

MOSCOW = resolve_timezone("Europe/Moscow")
BERLIN = resolve_timezone("Europe/Berlin")

# Обычные будни: Пн–Пт с 9 до 18.
WEEKDAYS_9_18 = {index: (Interval(time(9), time(18)),) for index in range(5)}


def _schedule(**overrides: object) -> Schedule:
    """Расписание будней с возможностью что-то заменить."""
    return Schedule(
        timezone=overrides.get("timezone", MOSCOW),  # type: ignore[arg-type]
        week=overrides.get("week", WEEKDAYS_9_18),  # type: ignore[arg-type]
        exceptions=overrides.get("exceptions", {}),  # type: ignore[arg-type]
    )


def _moscow(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    """Момент по московскому времени."""
    return datetime(year, month, day, hour, minute, tzinfo=MOSCOW)


def _local(moment: datetime, zone: object = MOSCOW) -> str:
    """Момент в местном времени — в виде, удобном для сравнения."""
    return moment.astimezone(zone).strftime("%Y-%m-%d %H:%M")  # type: ignore[arg-type]


# --- Ради чего всё затевалось ------------------------------------------------------ #


def test_friday_evening_does_not_burn_the_weekend() -> None:
    """Заявка вечером пятницы расходует норматив с утра понедельника.

    Тот самый случай из ADR-0004, ради которого календарь и появился: восемь
    часов норматива при календарном отсчёте истекали бы ночью в субботу.
    """
    # Пятница, 11 сентября 2026 года, 18:05 по Москве.
    friday = _moscow(2026, 9, 11, 18, 5)

    due = add_working_time(friday, 480, _schedule())

    # Понедельник, полный рабочий день: 9:00 + 8 часов.
    assert _local(due) == "2026-09-14 17:00"


def test_night_is_not_working_time() -> None:
    """Норматив не расходуется ночью: остаток переносится на утро."""
    # Среда, 17:30 — до конца дня полчаса.
    due = add_working_time(_moscow(2026, 9, 9, 17, 30), 60, _schedule())

    assert _local(due) == "2026-09-10 09:30"


def test_request_within_working_hours_counts_from_itself() -> None:
    """Внутри рабочего дня отсчёт идёт от самого момента поступления."""
    due = add_working_time(_moscow(2026, 9, 9, 10, 0), 60, _schedule())

    assert _local(due) == "2026-09-09 11:00"


def test_calendar_time_needs_no_schedule() -> None:
    """Расписание без выходных ведёт себя как круглосуточный отсчёт."""
    around_the_clock = Schedule(
        timezone=MOSCOW, week={index: (Interval(time(0), time(23, 59)),) for index in range(7)}
    )

    due = add_working_time(_moscow(2026, 9, 11, 18, 0), 120, around_the_clock)

    assert _local(due) == "2026-09-11 20:00"


# --- Праздники и переносы ----------------------------------------------------------- #


def test_holiday_is_skipped() -> None:
    """Праздник выпадает из отсчёта, как выходной."""
    # 9 сентября 2026 — среда; объявим её выходным.
    schedule = _schedule(exceptions={date(2026, 9, 9): ()})

    due = add_working_time(_moscow(2026, 9, 8, 17, 0), 120, schedule)

    assert _local(due) == "2026-09-10 10:00"


def test_working_saturday_is_counted() -> None:
    """Перенесённая суббота считается рабочей.

    Справочник одних лишь выходных этого не выражает, а в России переносы —
    обычное дело.
    """
    saturday = date(2026, 9, 12)
    schedule = _schedule(exceptions={saturday: (Interval(time(10), time(16)),)})

    due = add_working_time(_moscow(2026, 9, 11, 17, 30), 120, schedule)

    # Полчаса в пятницу, остаток — в субботу с 10:00.
    assert _local(due) == "2026-09-12 11:30"


def test_exception_replaces_the_weekly_rhythm() -> None:
    """Исключение перекрывает обычные часы дня, а не дополняет их.

    «В этот день работаем с 10 до 14» не должно оставлять и девятичасовое
    начало.
    """
    schedule = _schedule(exceptions={date(2026, 9, 9): (Interval(time(10), time(14)),)})

    assert not is_working_moment(_moscow(2026, 9, 9, 9, 30), schedule)
    assert is_working_moment(_moscow(2026, 9, 9, 13, 30), schedule)


# --- Часовые пояса и переход на летнее время ---------------------------------------- #


def test_deadline_is_local_to_the_calendar() -> None:
    """Рабочий день определяется местным временем календаря, а не UTC."""
    schedule = _schedule(timezone=BERLIN)

    # 08:00 UTC — это 10:00 в Берлине летом, рабочее время.
    due = add_working_time(datetime(2026, 9, 9, 8, 0, tzinfo=UTC), 60, schedule)

    assert _local(due, BERLIN) == "2026-09-09 11:00"


def test_working_day_starts_at_nine_across_dst() -> None:
    """После перехода на зимнее время рабочий день начинается всё в девять.

    Прибавление суток к моменту с зоной дало бы здесь восемь или десять утра:
    переход сдвигает абсолютную шкалу, но не рабочий распорядок.
    """
    schedule = _schedule(timezone=BERLIN)
    # Последнее воскресенье октября 2026 — 25-е: в ночь на него Берлин
    # переводит часы назад. Берём пятницу до перехода.
    friday = datetime(2026, 10, 23, 17, 30, tzinfo=BERLIN)

    due = add_working_time(friday, 60, schedule)

    # Полчаса в пятницу до 18:00, остаток — в понедельник с девяти утра уже
    # зимнего времени.
    assert _local(due, BERLIN) == "2026-10-26 09:30"


def test_unknown_timezone_is_rejected() -> None:
    """Неизвестная зона отвергается внятной ошибкой.

    Имя приходит из формы администратора, и опечатка в нём — обычное дело.
    """
    with pytest.raises(UnknownTimezoneError):
        resolve_timezone("Europe/Москва")


# --- Границы ------------------------------------------------------------------------- #


def test_end_of_the_day_is_not_working_time() -> None:
    """Конец интервала в рабочее время не входит.

    Иначе минута между 18:00 и 18:00 считалась бы дважды на стыке дней.
    """
    schedule = _schedule()

    assert is_working_moment(_moscow(2026, 9, 9, 17, 59), schedule)
    assert not is_working_moment(_moscow(2026, 9, 9, 18, 0), schedule)


def test_lunch_break_is_not_working_time() -> None:
    """Два интервала в дне — это перерыв, а не ошибка."""
    week = {0: (Interval(time(9), time(13)), Interval(time(14), time(18)))}
    schedule = _schedule(week=week)

    # Понедельник, 21 сентября 2026: 12:30 + час работы — 14:30.
    due = add_working_time(_moscow(2026, 9, 21, 12, 30), 60, schedule)

    assert _local(due) == "2026-09-21 14:30"
    assert not is_working_moment(_moscow(2026, 9, 21, 13, 30), schedule)


def test_schedule_without_working_time_is_an_error() -> None:
    """Расписание без рабочих часов — ошибка настройки, а не бесконечный срок."""
    empty = Schedule(timezone=MOSCOW, week={})

    with pytest.raises(ValueError, match="нет рабочего времени"):
        add_working_time(_moscow(2026, 9, 9, 10, 0), 60, empty)


def test_non_positive_norm_is_an_error() -> None:
    """Норматив в ноль минут бессмыслен."""
    with pytest.raises(ValueError, match="положительным"):
        add_working_time(_moscow(2026, 9, 9, 10, 0), 0, _schedule())


# --- Пауза ---------------------------------------------------------------------------- #


def test_pause_counts_only_working_time() -> None:
    """Ожидание через выходные добавляет только рабочие минуты.

    Иначе пауза, начатая в пятницу вечером, дарила бы поддержке двое суток.
    """
    friday = _moscow(2026, 9, 11, 17, 30)
    monday = _moscow(2026, 9, 14, 9, 30)

    assert working_minutes_between(friday, monday, _schedule()) == 60


def test_pause_within_one_day() -> None:
    """Пауза внутри рабочего дня считается целиком."""
    start = _moscow(2026, 9, 9, 10, 0)
    end = _moscow(2026, 9, 9, 12, 30)

    assert working_minutes_between(start, end, _schedule()) == 150


def test_reversed_pause_is_zero() -> None:
    """Обратный порядок моментов даёт ноль, а не отрицательный сдвиг.

    Сдвигать срок назад пауза не должна ни при каких часах на сервере.
    """
    start = _moscow(2026, 9, 9, 12, 0)
    end = _moscow(2026, 9, 9, 10, 0)

    assert working_minutes_between(start, end, _schedule()) == 0


def test_pause_entirely_outside_working_hours_is_zero() -> None:
    """Ожидание, уместившееся в выходные, срок не двигает."""
    saturday = _moscow(2026, 9, 12, 10, 0)
    sunday = _moscow(2026, 9, 13, 18, 0)

    assert working_minutes_between(saturday, sunday, _schedule()) == 0
