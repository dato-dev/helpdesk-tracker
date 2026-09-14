"""Язык условий правил автоматизации (M15).

Проверяется то, из-за чего правило либо сработает не тогда, либо не сработает
никогда: сравнение разнотипных значений, пустые поля и набор операторов,
допустимых полю.
"""

from __future__ import annotations

import pytest

from app.domain.automation import (
    Condition,
    ConditionField,
    Operator,
    matches,
    supported_operators,
)

SNAPSHOT = {
    "status": "new",
    "priority_id": 3,
    "category_id": None,
    "team_id": 2,
    "assignee_id": None,
    "source": "email",
    "subject": "Не печатает принтер в 302",
    "minutes_since_created": 45,
    "minutes_since_updated": 10,
    "minutes_without_reply": 45,
}


def _condition(field: str, operator: Operator, value: str = "") -> Condition:
    """Одно условие."""
    return Condition(field=ConditionField(field), operator=operator, value=value)


# --- Сравнение --------------------------------------------------------------------- #


def test_all_conditions_must_hold() -> None:
    """Условия соединены «и»: одно непройденное отменяет правило.

    «Или» выражается двумя правилами — набор из двух читается лучше, чем одно
    правило со скобками.
    """
    both = [
        _condition("status", Operator.EQ, "new"),
        _condition("priority_id", Operator.EQ, "3"),
    ]
    one_off = [*both, _condition("team_id", Operator.EQ, "99")]

    assert matches(SNAPSHOT, both)
    assert not matches(SNAPSHOT, one_off)


def test_number_is_compared_to_a_string_value() -> None:
    """Число сравнивается со строковым образцом без лишних преобразований.

    Значение условия всегда строка — в одном столбце соседствуют номер
    приоритета и кусок темы.
    """
    assert matches(SNAPSHOT, [_condition("priority_id", Operator.EQ, "3")])
    assert not matches(SNAPSHOT, [_condition("priority_id", Operator.EQ, "2")])


def test_elapsed_time_is_an_ordinary_field() -> None:
    """Условие по времени — обычное сравнение числа.

    Поэтому временной триггер и не требует своего языка: воркер вычисляет поле,
    а проверяет его тот же код.
    """
    assert matches(SNAPSHOT, [_condition("minutes_since_created", Operator.GTE, "30")])
    assert not matches(SNAPSHOT, [_condition("minutes_since_created", Operator.GTE, "60")])


def test_text_match_ignores_case() -> None:
    """Вхождение в текст ищется без учёта регистра.

    Человек, пишущий правило, не обязан угадывать, с какой буквы заявитель
    начнёт слово.
    """
    assert matches(SNAPSHOT, [_condition("subject", Operator.CONTAINS, "ПРИНТЕР")])


def test_empty_field_is_recognised() -> None:
    """Пустое поле проверяется отдельным оператором.

    «Без исполнителя» — самое частое условие в правилах распределения, и
    выражать его сравнением с пустой строкой было бы гаданием.
    """
    assert matches(SNAPSHOT, [_condition("assignee_id", Operator.IS_EMPTY)])
    assert not matches(SNAPSHOT, [_condition("assignee_id", Operator.IS_NOT_EMPTY)])
    assert matches(SNAPSHOT, [_condition("team_id", Operator.IS_NOT_EMPTY)])


def test_empty_field_does_not_equal_a_value() -> None:
    """Пустая категория не равна никакому номеру."""
    assert not matches(SNAPSHOT, [_condition("category_id", Operator.EQ, "1")])
    assert matches(SNAPSHOT, [_condition("category_id", Operator.NE, "1")])


def test_text_compared_to_a_number_does_not_match() -> None:
    """Нечисловое значение в числовом сравнении не срабатывает, а не падает.

    Условие с мусором в значении обязано быть ложным: исключение здесь
    уронило бы проход воркера по чужой ошибке в справочнике.
    """
    assert not matches(SNAPSHOT, [_condition("minutes_since_created", Operator.GTE, "полчаса")])


def test_rule_without_conditions_matches_everything() -> None:
    """Правило без условий подходит всем заявкам.

    Это осознанный случай «применять ко всему потоку», а не ошибка настройки.
    """
    assert matches(SNAPSHOT, [])


# --- Операторы по полям ------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("field", "operator", "allowed"),
    [
        ("minutes_since_created", Operator.GTE, True),
        ("minutes_since_created", Operator.CONTAINS, False),
        ("subject", Operator.CONTAINS, True),
        ("subject", Operator.GTE, False),
        ("assignee_id", Operator.IS_EMPTY, True),
        ("priority_id", Operator.IS_EMPTY, False),
    ],
)
def test_operator_fits_the_field(field: str, operator: Operator, allowed: bool) -> None:
    """Оператор, не подходящий полю, не считается допустимым.

    «Приоритет содержит 3» не значит ничего, и правило с таким условием не
    сработало бы никогда — а понять почему было бы негде.
    """
    assert (operator in supported_operators(ConditionField(field))) is allowed
