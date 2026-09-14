"""Правила жизненного цикла заявки.

Модуль намеренно не импортирует ни SQLAlchemy, ни FastAPI: правила проверяются
вызовом функции, без базы и без HTTP-клиента. Это и есть критерий готовности
milestone M3.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING

from app.domain.worktime import Schedule, add_working_time

if TYPE_CHECKING:
    from datetime import datetime


class TicketStatusCode(StrEnum):
    """Коды статусов заявки.

    Работаем с кодами, а не с числовыми идентификаторами: ``status_id`` зависит
    от порядка строк в справочнике и на разных стендах может отличаться.
    """

    NEW = "new"
    IN_PROGRESS = "in_progress"
    PENDING = "pending"
    RESOLVED = "resolved"
    CLOSED = "closed"


# Допустимые переходы. Раньше эндпоинт принимал любой status_id, поэтому заявка
# могла попасть из «Новой» сразу в «Решена», минуя работу над ней, а из
# «Закрыта» вернуться в «Новая», обнулив историю обработки.
_TRANSITIONS: dict[TicketStatusCode, frozenset[TicketStatusCode]] = {
    TicketStatusCode.NEW: frozenset({TicketStatusCode.IN_PROGRESS, TicketStatusCode.CLOSED}),
    TicketStatusCode.IN_PROGRESS: frozenset(
        {TicketStatusCode.PENDING, TicketStatusCode.RESOLVED, TicketStatusCode.CLOSED}
    ),
    TicketStatusCode.PENDING: frozenset(
        {TicketStatusCode.IN_PROGRESS, TicketStatusCode.RESOLVED, TicketStatusCode.CLOSED}
    ),
    # Возврат в работу: решение не помогло, заявитель вернулся с тем же вопросом.
    TicketStatusCode.RESOLVED: frozenset({TicketStatusCode.CLOSED, TicketStatusCode.IN_PROGRESS}),
    # Переоткрытие закрытой заявки.
    TicketStatusCode.CLOSED: frozenset({TicketStatusCode.IN_PROGRESS}),
}

# Статусы, в которых отсчёт SLA приостановлен: ждём ответа заявителя, и
# просрочка не является виной поддержки. Полноценная пауза SLA — задача M15.
SLA_PAUSED_STATUSES = frozenset({TicketStatusCode.PENDING})

# Статусы, в которых заявка считается обработанной.
TERMINAL_STATUSES = frozenset({TicketStatusCode.RESOLVED, TicketStatusCode.CLOSED})


def allowed_transitions(current: TicketStatusCode) -> frozenset[TicketStatusCode]:
    """Вернуть статусы, в которые можно перейти из текущего."""
    return _TRANSITIONS[current]


def can_transition(current: TicketStatusCode, target: TicketStatusCode) -> bool:
    """Проверить допустимость перехода между статусами."""
    return target in _TRANSITIONS[current]


@dataclass(frozen=True, slots=True)
class SlaDeadlines:
    """Сроки, рассчитанные по политике SLA."""

    first_response_due_at: datetime
    resolution_due_at: datetime


def compute_sla_deadlines(
    started_at: datetime,
    first_response_mins: int,
    resolution_mins: int,
    schedule: Schedule | None = None,
) -> SlaDeadlines:
    """Рассчитать сроки первого ответа и решения.

    ``schedule`` задаёт рабочие часы политики. Без него отсчёт идёт в
    календарном времени — поведение до M15 (ADR-0004): заявка, поступившая в
    пятницу вечером, «просрочится» за выходные. С ним норматив расходуется
    только в рабочее время (ADR-0016).
    """
    if first_response_mins <= 0 or resolution_mins <= 0:
        raise ValueError("Нормативы SLA должны быть положительными")
    if resolution_mins < first_response_mins:
        raise ValueError("Срок решения не может быть раньше срока первого ответа")

    if schedule is None:
        return SlaDeadlines(
            first_response_due_at=started_at + timedelta(minutes=first_response_mins),
            resolution_due_at=started_at + timedelta(minutes=resolution_mins),
        )

    return SlaDeadlines(
        first_response_due_at=add_working_time(started_at, first_response_mins, schedule),
        resolution_due_at=add_working_time(started_at, resolution_mins, schedule),
    )


def shift_deadlines(
    deadlines: SlaDeadlines, minutes: int, schedule: Schedule | None = None
) -> SlaDeadlines:
    """Отодвинуть оба срока на заданное число минут.

    Нужна паузе SLA: пока ждали ответа заявителя, время шло не против
    поддержки, и на столько же сдвигается срок. Сдвиг идёт по тем же правилам,
    по которым срок считался: у политики с календарём — по рабочим часам.

    Неположительный сдвиг ничего не меняет: пауза короче минуты — не повод
    трогать сроки.
    """
    if minutes <= 0:
        return deadlines

    if schedule is None:
        return SlaDeadlines(
            first_response_due_at=deadlines.first_response_due_at + timedelta(minutes=minutes),
            resolution_due_at=deadlines.resolution_due_at + timedelta(minutes=minutes),
        )

    return SlaDeadlines(
        first_response_due_at=add_working_time(deadlines.first_response_due_at, minutes, schedule),
        resolution_due_at=add_working_time(deadlines.resolution_due_at, minutes, schedule),
    )


def is_overdue(now: datetime, due_at: datetime | None) -> bool:
    """Проверить, нарушен ли срок.

    Незаданный срок нарушить нельзя: политика SLA к заявке не применялась.
    """
    return due_at is not None and now > due_at


class SlaBreachKind(StrEnum):
    """Какой из сроков SLA нарушен."""

    FIRST_RESPONSE = "first_response"
    RESOLUTION = "resolution"


def needs_escalation(
    *,
    now: datetime,
    status: TicketStatusCode,
    due_at: datetime | None,
    breached_at: datetime | None,
    satisfied_at: datetime | None = None,
) -> bool:
    """Проверить, пора ли эскалировать нарушение срока.

    Четыре условия, и каждое отсекает свой ложный случай:

    * ``breached_at`` уже проставлен — нарушение зафиксировано, повторная
      эскалация превратила бы почту дежурного в поток одинаковых писем на
      каждом проходе воркера;
    * заявка в терминальном статусе — просроченный срок решения у закрытой
      заявки уже ничего не меняет;
    * заявка в приостановленном статусе — ждём ответа заявителя, и время идёт
      не против поддержки;
    * ``satisfied_at`` — срок закрыт по существу: для первого ответа это момент,
      когда сотрудник ответил. Наступление срока после этого — не нарушение.
    """
    if breached_at is not None or satisfied_at is not None:
        return False
    if status in TERMINAL_STATUSES or status in SLA_PAUSED_STATUSES:
        return False
    return is_overdue(now, due_at)
