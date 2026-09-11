"""Сравнение общих секретов (M13)."""

from __future__ import annotations

import pytest

from app.domain.secrets import matches

TOKEN = "alertmanager-shared-token-2026"


def test_equal_secrets_match() -> None:
    """Совпадающие значения принимаются."""
    assert matches(TOKEN, TOKEN)


def test_different_secrets_do_not_match() -> None:
    """Различающиеся значения отвергаются."""
    assert not matches(TOKEN, "alertmanager-shared-token-2025")


@pytest.mark.parametrize("claimed", ["токен", "tokén", "🔑"])
def test_non_ascii_claim_rejected_without_error(claimed: str) -> None:
    """Предъявленный секрет с символами вне ASCII отвергается, а не роняет запрос.

    ``hmac.compare_digest`` на строках с такими символами возбуждает
    ``TypeError``. Токен приходит снаружи, поэтому прямой вызов превращал бы
    «неверный токен» в отказ сервера — и давал бы способ его вызвать.
    """
    assert not matches(TOKEN, claimed)


def test_non_ascii_secret_is_comparable() -> None:
    """Настроенный секрет вне ASCII сравнивается с самим собой.

    Разумного применения у такого секрета нет, но падать на нём нельзя.
    """
    assert matches("секрет", "секрет")
    assert not matches("секрет", "секрет ")


@pytest.mark.parametrize(("expected", "claimed"), [(TOKEN, ""), ("", TOKEN), ("", "")])
def test_empty_values_never_match(expected: str, claimed: str) -> None:
    """Пустое значение не совпадает ни с чем, включая пустое.

    Ненастроенная сторона шлёт пустое поле, и принимать его за верный секрет
    значило бы открыть приёмник.
    """
    assert not matches(expected, claimed)
