"""Правило эскалации по нарушенному сроку SLA."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.tickets import SlaBreachKind, TicketStatusCode, needs_escalation

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
PAST = NOW - timedelta(minutes=5)
FUTURE = NOW + timedelta(minutes=5)


def test_overdue_open_ticket_is_escalated() -> None:
    """Открытая заявка с истёкшим сроком подлежит эскалации."""
    assert needs_escalation(
        now=NOW, status=TicketStatusCode.IN_PROGRESS, due_at=PAST, breached_at=None
    )


def test_deadline_ahead_is_not_a_breach() -> None:
    """Не наступивший срок нарушением не является."""
    assert not needs_escalation(
        now=NOW, status=TicketStatusCode.IN_PROGRESS, due_at=FUTURE, breached_at=None
    )


def test_missing_deadline_cannot_be_breached() -> None:
    """Заявка без политики SLA не имеет срока и не эскалируется."""
    assert not needs_escalation(now=NOW, status=TicketStatusCode.NEW, due_at=None, breached_at=None)


def test_recorded_breach_is_not_repeated() -> None:
    """Повторная эскалация не выполняется.

    Иначе каждый проход воркера слал бы дежурному одно и то же письмо, и через
    сутки простоя их накопились бы тысячи.
    """
    assert not needs_escalation(
        now=NOW, status=TicketStatusCode.IN_PROGRESS, due_at=PAST, breached_at=PAST
    )


@pytest.mark.parametrize("status", [TicketStatusCode.RESOLVED, TicketStatusCode.CLOSED])
def test_finished_ticket_is_not_escalated(status: TicketStatusCode) -> None:
    """У обработанной заявки просроченный срок уже ничего не меняет."""
    assert not needs_escalation(now=NOW, status=status, due_at=PAST, breached_at=None)


def test_paused_ticket_is_not_escalated() -> None:
    """Пока ждём ответа заявителя, время идёт не против поддержки."""
    assert not needs_escalation(
        now=NOW, status=TicketStatusCode.PENDING, due_at=PAST, breached_at=None
    )


def test_answered_ticket_does_not_breach_first_response() -> None:
    """Срок первого ответа, закрытый по существу, не считается нарушенным.

    Сотрудник ответил до истечения срока — наступление даты после этого уже не
    нарушение, и уведомлять о нём некого и не о чем.
    """
    assert not needs_escalation(
        now=NOW,
        status=TicketStatusCode.IN_PROGRESS,
        due_at=PAST,
        breached_at=None,
        satisfied_at=PAST - timedelta(minutes=30),
    )


def test_breach_kinds_are_stable_strings() -> None:
    """Виды нарушений — метки метрик, поэтому их значения фиксированы."""
    assert str(SlaBreachKind.FIRST_RESPONSE) == "first_response"
    assert str(SlaBreachKind.RESOLUTION) == "resolution"
