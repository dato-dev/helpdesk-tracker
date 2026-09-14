"""Правила ведения журнала изменений заявки (DATA-08).

До этого модуля журнал заполнялся только при смене статуса и добавлении
комментария, а ``PUT /tickets/{id}`` менял тему, описание, приоритет, категорию
и SLA, не записав ни строки. Восстановить по такому журналу, кто и когда изменил
срок, было невозможно.

Здесь — чистая часть: что считать изменением и как его описать. Запись в базу и
определение автора остаются выше, в сервисном слое.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable


class AuditAction(StrEnum):
    """Категория записи журнала.

    Отвечает на вопрос «что произошло», тогда как ``field`` отвечает «что
    именно изменилось». Без категории смена исполнителя и смена приоритета
    отличались бы только именем поля, и построить ленту событий заявки, не зная
    заранее всех имён колонок, было бы нельзя.
    """

    CREATED = "created"
    UPDATED = "updated"
    STATUS_CHANGED = "status_changed"
    ASSIGNED = "assigned"
    COMMENTED = "commented"
    ROUTED = "routed"
    SLA_BREACHED = "sla_breached"
    # Решение, принятое классификатором (M14). Отдельное действие, а не
    # `updated`: агент, открывший заявку с проставленной категорией, обязан
    # видеть, что её проставила система, — иначе он поверит ей как коллеге.
    TRIAGED = "triaged"
    # Обращение к генеративной модели (M14). Заявку оно не меняет, но выносит
    # переписку за периметр, и ответ на вопрос «когда и по чьей команде» должен
    # храниться вместе с самой заявкой, а не в ротируемых логах.
    AI_ASSISTED = "ai_assisted"
    # Изменение, внесённое правилом автоматизации (M15). Отдельно от `updated`:
    # агент, открывший заявку, обязан отличать решение правила от решения
    # коллеги — иначе он пойдёт искать коллегу.
    AUTOMATED = "automated"


# Поля заявки, изменения которых попадают в журнал. Список явный, а не «все
# колонки модели»: `updated_at` меняется при каждой записи и засорил бы ленту,
# а появление новой служебной колонки не должно молча начать протоколироваться.
TRACKED_TICKET_FIELDS: tuple[str, ...] = (
    "subject",
    "body",
    "priority_id",
    "category_id",
    "sla_policy_id",
    "status_id",
    "assignee_id",
    "team_id",
    "first_response_due_at",
    "due_at",
)


@dataclass(frozen=True, slots=True)
class FieldChange:
    """Изменение одного поля."""

    field: str
    old_value: str | None
    new_value: str | None


def render(value: Any) -> str | None:
    """Привести значение поля к строке для журнала.

    ``None`` сохраняется как ``None``, а не как строка ``"None"``: пустое
    значение и текст «None» — разные вещи, и на чтении их пришлось бы
    угадывать.
    """
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)


def diff(
    before: dict[str, Any], after: dict[str, Any], fields: Iterable[str] = TRACKED_TICKET_FIELDS
) -> list[FieldChange]:
    """Сравнить снимки заявки и вернуть изменившиеся поля.

    Поле, отсутствующее в одном из снимков, пропускается: сравнивать с
    неизвестным значением нечего, и запись «стало пусто» была бы ложью.
    """
    changes: list[FieldChange] = []
    for field in fields:
        if field not in before or field not in after:
            continue
        old, new = before[field], after[field]
        if old == new:
            continue
        changes.append(FieldChange(field=field, old_value=render(old), new_value=render(new)))
    return changes


def snapshot(source: Any, fields: Iterable[str] = TRACKED_TICKET_FIELDS) -> dict[str, Any]:
    """Снять значения отслеживаемых полей объекта.

    Работает с любым объектом, у которого эти атрибуты есть, — в том числе с
    ORM-моделью. Обращения к связям здесь нет: они объявлены с ``lazy="raise"``,
    и снимок не должен провоцировать загрузку.
    """
    return {field: getattr(source, field) for field in fields if hasattr(source, field)}
