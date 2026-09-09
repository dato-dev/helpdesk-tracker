"""Единая точка получения текущего времени.

Вынесено отдельно, чтобы время подменялось в тестах одним monkeypatch, а не
поиском ``datetime.now`` по всему коду.

С milestone M4 возвращается timezone-aware значение: колонки объявлены как
``DateTime(timezone=True)``, и смешение naive с aware дало бы ошибки сравнения
при расчёте сроков SLA (DATA-04).
"""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    """Вернуть текущее время в UTC с указанием зоны."""
    return datetime.now(UTC)
