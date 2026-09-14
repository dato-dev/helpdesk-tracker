"""Обезличивание текста перед отправкой во внешнюю модель (M14).

Проверяется и что убирается, и что остаётся: правило, съедающее обычные слова,
портит поиск не хуже утечки — только незаметно.
"""

from __future__ import annotations

import pytest

from app.domain.redaction import redact


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("Напишите на ivanov@example.com", "[email]"),
        ("Почта petrov.ivan+work@mail.example.org не работает", "[email]"),
        ("Телефон +7 (916) 123-45-67", "[phone]"),
        ("Звоните 8 916 123 45 67", "[phone]"),
        ("Карта 4276 1600 1234 5678", "[card]"),
        ("Карта 4276160012345678 отклонена", "[card]"),
        ("Паспорт 4510 123456", "[passport]"),
        ("Токен ghp_abcdefghijklmnopqrstuvwxyz0123456789", "[token]"),
    ],
)
def test_personal_data_replaced(text: str, label: str) -> None:
    """Распознаваемые персональные данные заменяются меткой."""
    result = redact(text)

    assert label in result
    assert not any(char.isdigit() for char in result.replace(label, "")) or "@" not in result


def test_replacement_keeps_the_shape() -> None:
    """Данные заменяются меткой, а не вырезаются.

    Модели важно, что на этом месте был адрес: «напишите на [email]» несёт
    смысл, «напишите на» — нет.
    """
    assert redact("напишите на a@b.ru") == "напишите на [email]"


@pytest.mark.parametrize(
    "text",
    [
        "Не печатает принтер в 302 кабинете",
        "Заявка HD-42 от 12.09.2026",
        "Версия 1.2.3, сборка 456",
        "Ошибка 404 при входе",
        "Кабинет 302, этаж 3",
    ],
)
def test_ordinary_text_survives(text: str) -> None:
    """Обычный текст не портится.

    Правило, съедающее номера кабинетов и версий, обесценивает поиск: вектор
    считается по тексту, из которого выкинули смысл.
    """
    assert redact(text) == text


def test_several_kinds_at_once() -> None:
    """Несколько видов данных в одном тексте обрабатываются вместе."""
    result = redact("Иванов, ivanov@example.com, +7 916 123-45-67, карта 4276 1600 1234 5678")

    assert "[email]" in result
    assert "[phone]" in result
    assert "[card]" in result
    # Имя остаётся: распознать его по форме нельзя, и притворяться, что текст
    # после обезличивания безличен, — хуже, чем не обезличивать вовсе.
    assert "Иванов" in result


def test_card_wins_over_phone() -> None:
    """Номер карты разбирается раньше телефона.

    Иначе правило для одиннадцатизначного номера откусило бы у шестнадцати
    цифр кусок, и в текст попала бы половина номера карты.
    """
    assert redact("4276 1600 1234 5678") == "[card]"


def test_empty_text_survives() -> None:
    """Пустой текст не роняет обработку."""
    assert redact("") == ""
