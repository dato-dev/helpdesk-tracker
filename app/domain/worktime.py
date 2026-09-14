"""Расчёт сроков по рабочему календарю (M15).

Чистая арифметика: расписание на вход, момент на выход. Ни базы, ни `utcnow()`
внутри — поэтому переход через ночь, выходные, праздник и границу летнего
времени проверяются вызовом функции, а не поднятым стендом.

**Вся арифметика идёт в наивном локальном времени зоны календаря.** Прибавление
``timedelta`` к моменту с зоной — сдвиг по абсолютной шкале: в ночь перехода на
летнее время «плюс сутки» попадает на час раньше или позже местного времени
суток, и рабочий день начинается не в девять. Поэтому момент переводится в
локальное наивное время, считается там и локализуется обратно.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = [
    "DEFAULT_TIMEZONE",
    "WEEKDAYS",
    "Interval",
    "Schedule",
    "UnknownTimezoneError",
    "add_working_time",
    "is_working_moment",
    "resolve_timezone",
    "working_minutes_between",
]

# Дней недели в неделе; понедельник — 0, как в `datetime.weekday()`.
WEEKDAYS = 7

DEFAULT_TIMEZONE = "Europe/Moscow"

# Предохранитель обхода дней вперёд. Расписание, в котором рабочих интервалов
# нет вовсе, иначе увело бы поиск в бесконечный цикл. Год с запасом: норматив
# больше рабочего года — ошибка настройки, а не срок.
_MAX_DAYS = 400


class UnknownTimezoneError(ValueError):
    """Часовой пояс не опознан.

    Отдельный тип, потому что причина внешняя: имя зоны приходит из справочника,
    который заполняет администратор, и путать её с ошибкой в коде не следует.
    """


def resolve_timezone(name: str) -> ZoneInfo:
    """Получить зону по имени IANA.

    Проверка вынесена сюда, чтобы неверное имя обнаруживалось при сохранении
    календаря, а не при расчёте срока по первой же заявке.
    """
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise UnknownTimezoneError(f"Неизвестный часовой пояс: {name}") from exc


@dataclass(frozen=True, slots=True)
class Interval:
    """Рабочий промежуток внутри суток, в местном времени."""

    start: time
    end: time

    def __post_init__(self) -> None:
        if self.start >= self.end:
            raise ValueError("Начало рабочего интервала должно быть раньше окончания")


@dataclass(frozen=True, slots=True)
class Schedule:
    """Рабочее расписание: недельный ритм, исключения и часовой пояс.

    ``week`` — интервалы по дням недели, ключ равен ``date.weekday()``. День,
    которого нет в словаре, считается нерабочим.

    ``exceptions`` — конкретные даты, перекрывающие недельный ритм. Пустой
    список интервалов означает выходной; непустой — рабочий день с другими
    часами. Второе нужно для переносов: в России суббота бывает рабочей, и
    справочником одних лишь выходных это не выражается.
    """

    timezone: ZoneInfo
    week: dict[int, tuple[Interval, ...]]
    exceptions: dict[date, tuple[Interval, ...]] = field(default_factory=dict)

    def intervals_on(self, day: date) -> tuple[Interval, ...]:
        """Рабочие интервалы конкретной даты.

        Исключение перекрывает недельный ритм целиком, а не дополняет его:
        «в этот день работаем с 10 до 14» не должно оставлять и обычные часы.
        """
        if day in self.exceptions:
            return self.exceptions[day]
        return self.week.get(day.weekday(), ())

    @property
    def has_working_time(self) -> bool:
        """Есть ли в расписании хоть один рабочий интервал.

        Расписание без рабочего времени — ошибка настройки: по нему ни один
        срок не наступит никогда.
        """
        return any(self.week.values())


def _local(moment: datetime, schedule: Schedule) -> datetime:
    """Перевести момент в наивное локальное время календаря."""
    return moment.astimezone(schedule.timezone).replace(tzinfo=None)


def _aware(local: datetime, schedule: Schedule, like: datetime) -> datetime:
    """Вернуть наивное локальное время в зону исходного момента.

    Зона результата — та же, что у входного момента (в системе это UTC), а не
    зона календаря: наружу отдаётся мгновение, а не показание местных часов.
    Иначе в колонку со сроком попадало бы значение в зоне календаря, и всё, что
    хранит время в UTC, зависело бы от того, чей календарь применился.

    ``fold=0`` оставлен по умолчанию: в час, который при переходе на зимнее
    время повторяется дважды, берётся первое вхождение. Разница в час здесь
    несущественна, а выбор должен быть явным и одинаковым.
    """
    return local.replace(tzinfo=schedule.timezone).astimezone(like.tzinfo)


def _at(day: date, moment: time) -> datetime:
    """Собрать наивный момент из даты и времени суток."""
    return datetime.combine(day, moment)


def is_working_moment(moment: datetime, schedule: Schedule) -> bool:
    """Попадает ли момент в рабочее время.

    Конец интервала не входит: 18:00 при рабочем дне до 18:00 — уже нерабочее
    время, иначе минута между 18:00 и 18:00 считалась бы дважды на стыке дней.
    """
    local = _local(moment, schedule)
    return any(
        interval.start <= local.time() < interval.end
        for interval in schedule.intervals_on(local.date())
    )


def _next_start(local: datetime, schedule: Schedule) -> datetime | None:
    """Ближайший момент рабочего времени, не раньше заданного.

    ``None`` означает, что рабочего времени в обозримом будущем нет: расписание
    пустое либо состоит из одних исключений-выходных.
    """
    day = local.date()
    for offset in range(_MAX_DAYS):
        current = day + timedelta(days=offset)
        for interval in schedule.intervals_on(current):
            start = _at(current, interval.start)
            end = _at(current, interval.end)
            if local < end:
                return max(local, start)
    return None


def add_working_time(start: datetime, minutes: int, schedule: Schedule) -> datetime:
    """Прибавить к моменту заданное число рабочих минут.

    Момент вне рабочего времени сдвигается к началу ближайшего рабочего
    интервала: заявка, пришедшая в субботу, начинает расходовать норматив в
    понедельник утром, а не в момент поступления.

    Расписание без рабочего времени возбуждает ошибку, а не возвращает
    бесконечность: срок, который не наступит никогда, — это ошибка настройки, и
    обнаружить её надо при сохранении календаря.
    """
    if minutes <= 0:
        raise ValueError("Норматив должен быть положительным")
    if start.tzinfo is None:
        # Наивный момент неоднозначен: неизвестно, чьи это часы. В системе
        # время всегда с зоной (DATA-04), и молча достраивать её нельзя.
        raise ValueError("Момент отсчёта должен быть с указанием зоны")
    if not schedule.has_working_time:
        raise ValueError("В расписании нет рабочего времени")

    local = _local(start, schedule)
    cursor = _next_start(local, schedule)
    if cursor is None:
        raise ValueError("В расписании нет рабочего времени")

    remaining = timedelta(minutes=minutes)
    day = cursor.date()
    for _ in range(_MAX_DAYS):
        for interval in schedule.intervals_on(day):
            start_at = _at(day, interval.start)
            end_at = _at(day, interval.end)
            if end_at <= cursor:
                continue

            begin = max(cursor, start_at)
            available = end_at - begin
            if available >= remaining:
                return _aware(begin + remaining, schedule, start)
            remaining -= available

        day += timedelta(days=1)
        # Со следующего дня курсор не ограничивает ничего: рабочее время в нём
        # начнётся с его собственного интервала.
        cursor = _at(day, time.min)

    raise ValueError("Норматив не укладывается в обозримое рабочее время")


def working_minutes_between(start: datetime, end: datetime, schedule: Schedule) -> int:
    """Сколько рабочих минут прошло между двумя моментами.

    Нужна паузе SLA: на столько сдвигаются сроки заявки, простоявшей в
    ожидании ответа. Нерабочее время в паузе не учитывается — иначе ожидание,
    начатое в пятницу вечером, добавляло бы к сроку выходные.

    Обратный порядок моментов даёт ноль, а не отрицательное значение: сдвигать
    срок назад пауза не должна ни при каких часах на сервере.
    """
    if end <= start:
        return 0

    local_start = _local(start, schedule)
    local_end = _local(end, schedule)

    total = timedelta()
    day = local_start.date()
    while day <= local_end.date():
        for interval in schedule.intervals_on(day):
            begin = max(local_start, _at(day, interval.start))
            finish = min(local_end, _at(day, interval.end))
            if finish > begin:
                total += finish - begin
        day += timedelta(days=1)

    return int(total.total_seconds() // 60)
