"""Правила автоматизации: язык условий и его вычисление (M15).

Обоснование — [ADR-0017](../../docs/adr/0017-automation-rules.md). Здесь чистая
часть: какие бывают триггеры, поля, операторы и действия, и как проверить
условие. Ни базы, ни времени «сейчас» — на вход подаётся готовый снимок заявки.

Снимок, а не ORM-объект, нужен предпросмотру. «Сухой прогон» обязан считать тем
же кодом, что и применение: отдельная «примерно такая же» реализация врала бы
ровно на границах условий, ради которых прогон и смотрят.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

__all__ = [
    "EVENT_TRIGGERS",
    "TIME_TRIGGERS",
    "Action",
    "ActionKind",
    "Condition",
    "ConditionField",
    "NotifyTarget",
    "Operator",
    "TriggerKind",
    "matches",
    "supported_operators",
]


class TriggerKind(StrEnum):
    """Что запускает правило."""

    CREATED = "created"
    UPDATED = "updated"
    # Заявка провисела в текущем состоянии дольше заданного. Проверяется
    # фоновым проходом: к заявке, которую никто не трогает, событие не придёт.
    TIME_ELAPSED = "time_elapsed"
    # Никто из поддержки не ответил дольше заданного.
    NO_REPLY = "no_reply"


# Триггеры, которые срабатывают на действие человека, — их обрабатывает сервис
# заявок в том же вызове, что и само изменение.
EVENT_TRIGGERS = frozenset({TriggerKind.CREATED, TriggerKind.UPDATED})

# Триггеры, которые может заметить только фоновый проход.
TIME_TRIGGERS = frozenset({TriggerKind.TIME_ELAPSED, TriggerKind.NO_REPLY})


class ConditionField(StrEnum):
    """Поля, по которым проверяется заявка.

    Набор явный: свободная строка в имени поля означала бы, что опечатка
    обнаруживается на живой заявке, а не в форме.
    """

    STATUS = "status"
    PRIORITY_ID = "priority_id"
    CATEGORY_ID = "category_id"
    TEAM_ID = "team_id"
    ASSIGNEE_ID = "assignee_id"
    SOURCE = "source"
    SUBJECT = "subject"
    # Вычисляемые поля. Они и делают условие по времени обычным условием:
    # отдельного языка для временных триггеров не нужно.
    MINUTES_SINCE_CREATED = "minutes_since_created"
    MINUTES_SINCE_UPDATED = "minutes_since_updated"
    MINUTES_WITHOUT_REPLY = "minutes_without_reply"


class Operator(StrEnum):
    """Способ сравнения значения поля с заданным."""

    EQ = "eq"
    NE = "ne"
    GTE = "gte"
    LTE = "lte"
    CONTAINS = "contains"
    IS_EMPTY = "is_empty"
    IS_NOT_EMPTY = "is_not_empty"


class ActionKind(StrEnum):
    """Что правило делает с заявкой.

    Эскалации отдельным действием нет намеренно: она выражается сочетанием
    «поднять приоритет» и «уведомить», а ради чего конструктор и нужен.
    """

    SET_PRIORITY = "set_priority"
    SET_CATEGORY = "set_category"
    SET_TEAM = "set_team"
    ASSIGN = "assign"
    NOTIFY = "notify"


# Кого уведомляет действие `notify`. Свободный адрес не принимается: рассылка
# на произвольный ящик из правила — это способ вынести переписку наружу.
class NotifyTarget(StrEnum):
    """Адресат уведомления от правила."""

    ASSIGNEE = "assignee"
    TEAM = "team"


# Числовые поля сравниваются по величине; строковые — по вхождению; ссылки на
# справочники — на равенство и на пустоту. Ограничение не косметическое:
# «приоритет содержит 3» не значит ничего.
_NUMERIC = frozenset(
    {
        ConditionField.MINUTES_SINCE_CREATED,
        ConditionField.MINUTES_SINCE_UPDATED,
        ConditionField.MINUTES_WITHOUT_REPLY,
    }
)
_TEXT = frozenset({ConditionField.SUBJECT, ConditionField.STATUS, ConditionField.SOURCE})
_NULLABLE = frozenset(
    {ConditionField.CATEGORY_ID, ConditionField.TEAM_ID, ConditionField.ASSIGNEE_ID}
)


def supported_operators(field: ConditionField) -> frozenset[Operator]:
    """Операторы, допустимые для поля."""
    if field in _NUMERIC:
        return frozenset({Operator.GTE, Operator.LTE, Operator.EQ, Operator.NE})
    if field in _TEXT:
        return frozenset({Operator.EQ, Operator.NE, Operator.CONTAINS})
    if field in _NULLABLE:
        return frozenset({Operator.EQ, Operator.NE, Operator.IS_EMPTY, Operator.IS_NOT_EMPTY})
    return frozenset({Operator.EQ, Operator.NE})


@dataclass(frozen=True, slots=True)
class Condition:
    """Одна проверка: поле, способ сравнения, образец.

    ``value`` хранится строкой: в одном столбце соседствуют номер приоритета,
    кусок темы и число минут. Приведение к нужному типу выполняется при
    сравнении, а допустимость пары «поле — оператор» проверяется при сохранении.
    """

    field: ConditionField
    operator: Operator
    value: str


@dataclass(frozen=True, slots=True)
class Action:
    """Одно действие: что сделать и с каким значением."""

    kind: ActionKind
    value: str


def _as_number(value: Any) -> float | None:
    """Привести значение к числу; ``None`` — если это не число."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _by_size(actual: Any, condition: Condition) -> bool:
    """Сравнить по величине.

    Нечисловое значение даёт ложь, а не исключение: условие с мусором в
    значении не должно ронять проход воркера по чужой ошибке в справочнике.
    """
    left, right = _as_number(actual), _as_number(condition.value)
    if left is None or right is None:
        return False
    return left >= right if condition.operator is Operator.GTE else left <= right


def _compare(actual: Any, condition: Condition) -> bool:
    """Сравнить значение поля с образцом условия."""
    operator = condition.operator
    if operator is Operator.IS_EMPTY:
        return actual is None or actual == ""
    if operator is Operator.IS_NOT_EMPTY:
        return actual is not None and actual != ""
    if operator is Operator.CONTAINS:
        # Регистр не учитывается: человек, пишущий правило, не обязан угадывать,
        # с какой буквы заявитель начнёт слово.
        return condition.value.casefold() in str(actual or "").casefold()
    if operator in {Operator.GTE, Operator.LTE}:
        return _by_size(actual, condition)

    # Осталось равенство и его отрицание.
    equal = _equal(actual, condition.value)
    return equal if operator is Operator.EQ else not equal


def _equal(actual: Any, expected: str) -> bool:
    """Сравнить на равенство, не полагаясь на тип хранения.

    Значение условия — всегда строка, а поле заявки бывает числом,
    идентификатором или кодом. Сравнение идёт по строковому представлению;
    пустое поле равно только пустому образцу.
    """
    if actual is None:
        return expected == ""
    return str(actual) == expected


def matches(snapshot: dict[str, Any], conditions: list[Condition]) -> bool:
    """Проверить, подходит ли заявка под все условия правила.

    Все проверки соединены «и». «Или» выражается двумя правилами: набор из двух
    читается лучше, чем одно правило со скобками.

    Правило без условий подходит всем заявкам — это осознанный случай
    «применять ко всему потоку», а не ошибка настройки.
    """
    return all(_compare(snapshot.get(str(item.field)), item) for item in conditions)
