"""Превращение алертов Prometheus в инциденты.

Alertmanager шлёт группу алертов одним запросом и повторяет её, пока алерт
активен. Отсюда два требования, без которых интеграция бесполезна:

* **дедупликация.** Повтор не должен заводить вторую заявку — иначе за ночь
  недоступности их накопятся сотни, и разбирать придётся не инцидент, а очередь.
* **автозакрытие.** Alertmanager сообщает и о разрешении; заявка, которую надо
  закрывать вручную, обесценивает автоматику.

Ключ дедупликации — ``fingerprint``: Alertmanager считает его от набора меток
алерта, и он одинаков у всех повторов одного и того же алерта.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

# Длина темы заявки ограничена схемой; ограничение повторено здесь, чтобы
# слишком длинное имя алерта не отвергалось валидацией уже после разбора.
MAX_SUBJECT = 200

# Метки, которые попадают в тело заявки первыми: по ним инцидент опознаётся без
# перехода в Prometheus.
_LEADING_LABELS = ("alertname", "severity", "instance", "job", "namespace", "service")


class AlertStatus(StrEnum):
    """Состояние алерта в сообщении Alertmanager."""

    FIRING = "firing"
    RESOLVED = "resolved"


@dataclass(frozen=True, slots=True)
class Alert:
    """Один алерт из группы."""

    fingerprint: str
    status: AlertStatus
    labels: Mapping[str, str]
    annotations: Mapping[str, str]
    starts_at: str | None = None
    generator_url: str | None = None

    @property
    def name(self) -> str:
        """Имя правила, породившего алерт."""
        return self.labels.get("alertname", "alert")

    @property
    def severity(self) -> str:
        """Уровень серьёзности; при отсутствии — «неизвестно»."""
        return self.labels.get("severity", "unknown").lower()


def parse_severity_mapping(raw: str) -> dict[str, str]:
    """Разобрать настройку соответствия уровня алерта коду приоритета.

    Формат ``critical=high,warning=low``: пары через запятую. Значение настройки
    приходит из окружения, то есть плоской строкой, и JSON здесь читался бы
    хуже, чем пишется.
    """
    mapping: dict[str, str] = {}
    for chunk in raw.split(","):
        key, separator, value = chunk.partition("=")
        if separator and key.strip() and value.strip():
            mapping[key.strip().lower()] = value.strip()
    return mapping


def priority_code(alert: Alert, mapping: Mapping[str, str], fallback: str) -> str:
    """Определить код приоритета заявки по уровню алерта."""
    return mapping.get(alert.severity, fallback)


def subject(alert: Alert) -> str:
    """Составить тему заявки.

    Берётся краткое описание из аннотаций, а при его отсутствии — имя правила с
    экземпляром: «CPU throttling» без указания, где именно, бесполезно.
    """
    summary = (alert.annotations.get("summary") or "").strip()
    if not summary:
        instance = alert.labels.get("instance", "")
        summary = f"{alert.name}: {instance}".strip(": ")
    return f"[{alert.severity}] {summary}"[:MAX_SUBJECT]


def body(alert: Alert) -> str:
    """Составить описание заявки.

    Метки перечисляются полностью: именно по ним дежурный отличает один
    экземпляр от другого, а в теме места для них нет.
    """
    lines: list[str] = []

    description = (alert.annotations.get("description") or "").strip()
    if description:
        lines.extend([description, ""])

    lines.append("Метки алерта:")
    seen: set[str] = set()
    for key in _LEADING_LABELS:
        if key in alert.labels:
            lines.append(f"  {key}: {alert.labels[key]}")
            seen.add(key)
    for key in sorted(alert.labels):
        if key not in seen:
            lines.append(f"  {key}: {alert.labels[key]}")

    if alert.starts_at:
        lines.extend(["", f"Началось: {alert.starts_at}"])
    if alert.generator_url:
        lines.extend(["", f"Правило: {alert.generator_url}"])

    runbook = (alert.annotations.get("runbook_url") or "").strip()
    if runbook:
        lines.extend(["", f"Инструкция: {runbook}"])

    return "\n".join(lines)


def resolution_note(alert: Alert) -> str:
    """Текст комментария, добавляемого при разрешении алерта."""
    return f"Alertmanager сообщил о разрешении алерта {alert.name}."
