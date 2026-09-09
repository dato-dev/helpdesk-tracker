"""Видимость событий в потоке живого обновления (M7).

Поток SSE отдаёт клиенту то же, что и обычные эндпоинты, поэтому правила
видимости обязаны совпадать. Иначе поток становится обходным каналом: заявитель
узнаёт о существовании чужих заявок и о служебной переписке, не имея доступа ни
к тем, ни к другой.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.core.deps import ROLE_ADMIN, ROLE_AGENT, ROLE_USER, CurrentUser
from app.services import events

REQUESTER_ID = uuid4()
OTHER_ID = uuid4()


def _user(user_id: object, *roles: str) -> CurrentUser:
    """Собрать пользователя с заданными ролями."""
    return CurrentUser(
        id=user_id,  # type: ignore[arg-type]
        email="someone@example.com",
        full_name="Кто-то",
        roles=frozenset(roles),
        session_id="sid",
        token_id="jti",
        token_expires_at=0.0,
    )


def _event(*, is_internal: bool = False) -> dict[str, object]:
    """Собрать событие по заявке пользователя REQUESTER_ID."""
    return events.build(
        events.TICKET_COMMENT_ADDED,
        ticket_id=1,
        requester_id=REQUESTER_ID,
        actor_id=OTHER_ID,
        is_internal=is_internal,
    )


def test_event_carries_fields_needed_for_filtering() -> None:
    """Событие несёт владельца заявки и признак внутренней заметки."""
    event = _event()
    assert event["requester_id"] == str(REQUESTER_ID)
    assert event["is_internal"] is False
    assert event["type"] == events.TICKET_COMMENT_ADDED


@pytest.mark.parametrize("role", [ROLE_ADMIN, ROLE_AGENT])
def test_staff_sees_every_event(role: str) -> None:
    """Сотрудник поддержки получает события по всем заявкам."""
    assert events.is_visible(_event(), _user(OTHER_ID, role))


def test_requester_sees_events_of_own_ticket() -> None:
    """Заявитель получает события по своей заявке."""
    assert events.is_visible(_event(), _user(REQUESTER_ID, ROLE_USER))


def test_requester_does_not_see_foreign_tickets() -> None:
    """Событие по чужой заявке до заявителя не доходит."""
    assert not events.is_visible(_event(), _user(OTHER_ID, ROLE_USER))


def test_internal_note_is_hidden_from_requester() -> None:
    """Внутренняя заметка не видна заявителю даже по его собственной заявке."""
    assert not events.is_visible(_event(is_internal=True), _user(REQUESTER_ID, ROLE_USER))


def test_internal_note_is_visible_to_staff() -> None:
    """Сотруднику внутренняя заметка видна."""
    assert events.is_visible(_event(is_internal=True), _user(OTHER_ID, ROLE_AGENT))
