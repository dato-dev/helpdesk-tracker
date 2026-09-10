"""Правила ведения журнала изменений (DATA-08)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from app.domain import audit


class _Ticket:
    """Минимальный объект со свойствами заявки: снимок не должен требовать ORM."""

    def __init__(self, **fields: object) -> None:
        for name, value in fields.items():
            setattr(self, name, value)


def test_diff_reports_only_changed_fields() -> None:
    """В журнал попадают изменившиеся поля, а не весь набор.

    Запись «приоритет: 1 → 1» засоряет ленту и заставляет читателя проверять
    каждую строку на содержательность.
    """
    before = {"subject": "Старая", "priority_id": 1, "category_id": None}
    after = {"subject": "Новая", "priority_id": 1, "category_id": None}
    assert audit.diff(before, after, ("subject", "priority_id", "category_id")) == [
        audit.FieldChange("subject", "Старая", "Новая")
    ]


def test_diff_records_transition_to_and_from_empty() -> None:
    """Заполнение и очистка поля — тоже изменения."""
    changes = audit.diff({"category_id": None}, {"category_id": 4}, ("category_id",))
    assert changes == [audit.FieldChange("category_id", None, "4")]

    changes = audit.diff({"category_id": 4}, {"category_id": None}, ("category_id",))
    assert changes == [audit.FieldChange("category_id", "4", None)]


def test_diff_ignores_fields_absent_in_one_snapshot() -> None:
    """Поле, которого нет в одном из снимков, не сравнивается.

    Иначе появление новой колонки задним числом записывалось бы в журнал как
    «значение установлено», хотя ничего не менялось.
    """
    assert audit.diff({"subject": "А"}, {}, ("subject",)) == []


def test_render_keeps_empty_distinct_from_text() -> None:
    """Пустое значение остаётся пустым, а не превращается в строку «None»."""
    assert audit.render(None) is None
    assert audit.render("None") == "None"


def test_render_serialises_time_and_identifiers() -> None:
    """Дата и UUID приводятся к однозначному текстовому виду."""
    moment = datetime(2026, 3, 1, 12, 30, tzinfo=UTC)
    assert audit.render(moment) == "2026-03-01T12:30:00+00:00"
    identifier = UUID("11111111-1111-1111-1111-111111111111")
    assert audit.render(identifier) == str(identifier)


def test_snapshot_takes_only_tracked_fields() -> None:
    """Снимок ограничен отслеживаемым набором.

    Служебные колонки вроде ``updated_at`` меняются при каждой записи; попав в
    набор, они порождали бы строку журнала на каждое изменение чего угодно.
    """
    ticket = _Ticket(subject="Тема", priority_id=2, updated_at="сейчас")
    snapshot = audit.snapshot(ticket, ("subject", "priority_id", "updated_at"))
    assert snapshot == {"subject": "Тема", "priority_id": 2, "updated_at": "сейчас"}
    assert "updated_at" not in audit.TRACKED_TICKET_FIELDS


def test_snapshot_skips_missing_attributes() -> None:
    """Отсутствующий атрибут пропускается, а не роняет сборку снимка."""
    assert audit.snapshot(_Ticket(subject="Тема"), ("subject", "team_id")) == {"subject": "Тема"}
