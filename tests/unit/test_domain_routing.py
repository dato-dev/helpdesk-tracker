"""Выбор исполнителя при автомаршрутизации."""

from __future__ import annotations

from uuid import UUID

from app.domain.routing import AgentLoad, pick_assignee

FIRST = UUID("11111111-1111-1111-1111-111111111111")
SECOND = UUID("22222222-2222-2222-2222-222222222222")
THIRD = UUID("33333333-3333-3333-3333-333333333333")


def test_least_loaded_wins() -> None:
    """Заявка уходит тому, у кого меньше открытых."""
    candidates = [
        AgentLoad(FIRST, open_tickets=5),
        AgentLoad(SECOND, open_tickets=1),
        AgentLoad(THIRD, open_tickets=3),
    ]
    assert pick_assignee(candidates) == SECOND


def test_free_agent_beats_busy_one() -> None:
    """Сотрудник без заявок получает следующую.

    Именно ради этого случая загрузка считается левым соединением: при обычном
    соединении свободный сотрудник просто не попал бы в выборку.
    """
    assert pick_assignee([AgentLoad(FIRST, 4), AgentLoad(SECOND, 0)]) == SECOND


def test_tie_is_resolved_deterministically() -> None:
    """При равной загрузке результат воспроизводим.

    Случайный выбор выглядел бы справедливее, но делал бы поведение
    невоспроизводимым: один и тот же набор данных давал бы в тесте разный ответ.
    """
    candidates = [AgentLoad(SECOND, 2), AgentLoad(FIRST, 2)]
    assert pick_assignee(candidates) == pick_assignee(list(reversed(candidates)))


def test_empty_team_leaves_ticket_unassigned() -> None:
    """Пустая команда — не ошибка: заявка остаётся в очереди без исполнителя."""
    assert pick_assignee([]) is None
