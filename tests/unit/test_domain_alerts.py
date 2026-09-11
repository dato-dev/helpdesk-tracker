"""Превращение алертов Prometheus в инциденты (M13)."""

from __future__ import annotations

import pytest

from app.domain.alerts import (
    MAX_SUBJECT,
    Alert,
    AlertStatus,
    body,
    parse_severity_mapping,
    priority_code,
    resolution_note,
    subject,
)

MAPPING = {"critical": "high", "warning": "high", "info": "low"}


def _alert(**overrides: object) -> Alert:
    """Алерт с заполненными обязательными полями."""
    fields: dict[str, object] = {
        "fingerprint": "9f2c1a4b7e0d3856",
        "status": AlertStatus.FIRING,
        "labels": {
            "alertname": "HelpdeskWorkerStalled",
            "severity": "critical",
            "instance": "worker-1",
        },
        "annotations": {"summary": "Фоновый цикл не завершал проход успешно"},
    }
    return Alert(**{**fields, **overrides})  # type: ignore[arg-type]


# --- Соответствие уровня приоритету ------------------------------------------- #


def test_mapping_parsed_from_flat_setting() -> None:
    """Настройка приходит из окружения плоской строкой, а не JSON.

    JSON в переменной окружения читался бы хуже, чем пишется.
    """
    assert parse_severity_mapping("critical=high,warning=low") == {
        "critical": "high",
        "warning": "low",
    }


@pytest.mark.parametrize("raw", ["", "мусор", "=", "critical=", "=high", ",,,"])
def test_broken_mapping_does_not_crash(raw: str) -> None:
    """Испорченная настройка даёт пустое соответствие, а не отказ.

    Опечатка администратора не должна ронять приём алертов: заявка заведётся с
    приоритетом по умолчанию.
    """
    assert parse_severity_mapping(raw) == {}


def test_known_severity_mapped() -> None:
    """Уровень превращается в код приоритета."""
    assert priority_code(_alert(), MAPPING, "low") == "high"


def test_unknown_severity_falls_back() -> None:
    """Незнакомый уровень получает приоритет по умолчанию."""
    alert = _alert(labels={"alertname": "X", "severity": "странный"})
    assert priority_code(alert, MAPPING, "low") == "low"


def test_missing_severity_falls_back() -> None:
    """Алерт без уровня — тоже штатный случай."""
    assert priority_code(_alert(labels={"alertname": "X"}), MAPPING, "low") == "low"


def test_severity_case_insensitive() -> None:
    """Регистр уровня значения не имеет."""
    alert = _alert(labels={"alertname": "X", "severity": "CRITICAL"})
    assert priority_code(alert, MAPPING, "low") == "high"


# --- Тема инцидента ------------------------------------------------------------- #


def test_subject_uses_summary() -> None:
    """Тема берётся из краткого описания."""
    assert subject(_alert()) == "[critical] Фоновый цикл не завершал проход успешно"


def test_subject_falls_back_to_name_and_instance() -> None:
    """Без описания берётся имя правила с экземпляром.

    «CPU throttling» без указания, где именно, дежурному бесполезно.
    """
    alert = _alert(annotations={})
    assert subject(alert) == "[critical] HelpdeskWorkerStalled: worker-1"


def test_subject_truncated_to_schema_limit() -> None:
    """Длинное описание обрезается до предела схемы.

    Иначе заявка отвергалась бы валидацией уже после разбора, и алерт пропадал.
    """
    alert = _alert(annotations={"summary": "о" * 500})
    assert len(subject(alert)) == MAX_SUBJECT


# --- Описание инцидента ---------------------------------------------------------- #


def test_body_lists_all_labels() -> None:
    """Метки перечисляются полностью.

    Именно по ним дежурный отличает один экземпляр от другого, а в теме места
    для них нет.
    """
    alert = _alert(
        labels={"alertname": "X", "severity": "warning", "instance": "db-2", "shard": "7"}
    )
    text = body(alert)
    assert "instance: db-2" in text
    assert "shard: 7" in text


def test_body_leads_with_recognisable_labels() -> None:
    """Опознавательные метки идут первыми, а не по алфавиту."""
    alert = _alert(labels={"zzz": "последняя", "alertname": "X", "severity": "info"})
    lines = body(alert).splitlines()
    assert lines.index("  alertname: X") < lines.index("  zzz: последняя")


def test_body_includes_description_and_runbook() -> None:
    """Описание и ссылка на инструкцию попадают в заявку."""
    alert = _alert(
        annotations={
            "summary": "кратко",
            "description": "подробное описание",
            "runbook_url": "https://wiki.example.com/runbook",
        }
    )
    text = body(alert)
    assert text.startswith("подробное описание")
    assert "https://wiki.example.com/runbook" in text


def test_body_includes_generator_url() -> None:
    """Ссылка на правило сохраняется: по ней открывают график."""
    alert = _alert(generator_url="https://prometheus.example.com/graph?g0=x")
    assert "https://prometheus.example.com/graph?g0=x" in body(alert)


def test_body_survives_empty_annotations() -> None:
    """Алерт без аннотаций не роняет сборку описания."""
    assert "Метки алерта:" in body(_alert(annotations={}))


def test_resolution_note_names_the_alert() -> None:
    """Комментарий о закрытии называет алерт.

    Закрытая заявка без объяснения, почему она закрыта, ничем не лучше открытой.
    """
    assert "HelpdeskWorkerStalled" in resolution_note(_alert())
