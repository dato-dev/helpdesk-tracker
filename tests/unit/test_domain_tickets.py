"""Правила предметной области: машина состояний и расчёт SLA.

Критерий готовности M3: правила проверяются вызовом функции — без HTTP-клиента,
без базы, без поднятого приложения. Ни один импорт в этом файле не тянет ни
FastAPI, ни SQLAlchemy.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.domain.tickets import (
    SLA_PAUSED_STATUSES,
    TERMINAL_STATUSES,
    TicketStatusCode,
    allowed_transitions,
    can_transition,
    compute_sla_deadlines,
    is_overdue,
)

MOMENT = datetime(2026, 3, 2, 10, 0, 0)  # noqa: DTZ001 — naive до DATA-04 (M4)


# --- Машина состояний ------------------------------------------------------ #


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (TicketStatusCode.NEW, TicketStatusCode.IN_PROGRESS),
        (TicketStatusCode.IN_PROGRESS, TicketStatusCode.PENDING),
        (TicketStatusCode.IN_PROGRESS, TicketStatusCode.RESOLVED),
        (TicketStatusCode.PENDING, TicketStatusCode.IN_PROGRESS),
        (TicketStatusCode.RESOLVED, TicketStatusCode.CLOSED),
        (TicketStatusCode.RESOLVED, TicketStatusCode.IN_PROGRESS),
        (TicketStatusCode.CLOSED, TicketStatusCode.IN_PROGRESS),
    ],
)
def test_valid_transitions_allowed(current: TicketStatusCode, target: TicketStatusCode) -> None:
    """Переходы, соответствующие процессу обработки заявки, разрешены."""
    assert can_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        # Заявку нельзя объявить решённой, не начав над ней работать.
        (TicketStatusCode.NEW, TicketStatusCode.RESOLVED),
        (TicketStatusCode.NEW, TicketStatusCode.PENDING),
        # Возврат в начальное состояние обнулил бы историю обработки.
        (TicketStatusCode.IN_PROGRESS, TicketStatusCode.NEW),
        (TicketStatusCode.CLOSED, TicketStatusCode.NEW),
        (TicketStatusCode.RESOLVED, TicketStatusCode.PENDING),
        # Закрытая заявка возвращается только в работу.
        (TicketStatusCode.CLOSED, TicketStatusCode.RESOLVED),
    ],
)
def test_invalid_transitions_rejected(current: TicketStatusCode, target: TicketStatusCode) -> None:
    """Переходы, ломающие логику процесса, запрещены."""
    assert not can_transition(current, target)


@pytest.mark.parametrize("code", list(TicketStatusCode))
def test_no_self_transition(code: TicketStatusCode) -> None:
    """Статус не переходит сам в себя: такая смена не является событием."""
    assert code not in allowed_transitions(code)


@pytest.mark.parametrize("code", list(TicketStatusCode))
def test_every_status_has_transitions(code: TicketStatusCode) -> None:
    """Из любого статуса есть выход: тупик сделал бы заявку неуправляемой."""
    assert allowed_transitions(code)


def test_every_status_is_reachable() -> None:
    """Каждый статус, кроме начального, достижим хотя бы из одного другого."""
    reachable = {target for code in TicketStatusCode for target in allowed_transitions(code)}
    assert reachable == set(TicketStatusCode) - {TicketStatusCode.NEW}


def test_terminal_and_paused_statuses_are_known() -> None:
    """Служебные множества статусов состоят из существующих кодов."""
    assert set(TicketStatusCode) >= TERMINAL_STATUSES
    assert set(TicketStatusCode) >= SLA_PAUSED_STATUSES


# --- Расчёт сроков SLA ----------------------------------------------------- #


def test_deadlines_computed_from_policy() -> None:
    """Сроки отсчитываются от момента постановки заявки."""
    deadlines = compute_sla_deadlines(MOMENT, first_response_mins=60, resolution_mins=1440)
    assert deadlines.first_response_due_at == MOMENT + timedelta(hours=1)
    assert deadlines.resolution_due_at == MOMENT + timedelta(days=1)


def test_response_deadline_precedes_resolution() -> None:
    """Первый ответ всегда раньше решения."""
    deadlines = compute_sla_deadlines(MOMENT, first_response_mins=15, resolution_mins=240)
    assert deadlines.first_response_due_at < deadlines.resolution_due_at


@pytest.mark.parametrize(
    ("first_response", "resolution"),
    [(0, 60), (-1, 60), (60, 0), (60, -5)],
)
def test_non_positive_norms_rejected(first_response: int, resolution: int) -> None:
    """Нулевой или отрицательный норматив — ошибка настройки политики."""
    with pytest.raises(ValueError, match="положительными"):
        compute_sla_deadlines(MOMENT, first_response, resolution)


def test_resolution_earlier_than_response_rejected() -> None:
    """Политика, требующая решить раньше, чем ответить, противоречива."""
    with pytest.raises(ValueError, match="раньше срока первого ответа"):
        compute_sla_deadlines(MOMENT, first_response_mins=120, resolution_mins=60)


def test_equal_norms_allowed() -> None:
    """Совпадение нормативов допустимо: ответ и есть решение."""
    deadlines = compute_sla_deadlines(MOMENT, first_response_mins=30, resolution_mins=30)
    assert deadlines.first_response_due_at == deadlines.resolution_due_at


# --- Просрочка ------------------------------------------------------------- #


def test_overdue_detected_after_deadline() -> None:
    assert is_overdue(MOMENT + timedelta(minutes=1), MOMENT)


def test_not_overdue_before_deadline() -> None:
    assert not is_overdue(MOMENT - timedelta(minutes=1), MOMENT)


def test_deadline_moment_is_not_overdue() -> None:
    """Ровно в срок — ещё не просрочка."""
    assert not is_overdue(MOMENT, MOMENT)


def test_missing_deadline_is_never_overdue() -> None:
    """К заявке без политики SLA просрочка неприменима."""
    assert not is_overdue(MOMENT, None)
