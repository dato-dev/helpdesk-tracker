"""Подпись исходящих webhook.

Получатель обязан отличать наше сообщение от подделки и от повтора. Здесь
проверяются оба свойства — и то, что подпись их действительно обеспечивает.
"""

from __future__ import annotations

import pytest

from app.domain import webhooks

SECRET = "wh_5f2b8c1d4e7a9036bd15ca7e2f480931"
BODY = '{"event":"ticket.created","ticket":{"id":17}}'
NOW = 1_800_000_000


def test_signature_is_prefixed_hex() -> None:
    """Подпись называет алгоритм и представлена в шестнадцатеричном виде."""
    signature = webhooks.sign(SECRET, NOW, BODY)
    assert signature.startswith("sha256=")
    digest = signature.removeprefix("sha256=")
    assert len(digest) == 64
    assert all(char in "0123456789abcdef" for char in digest)


def test_valid_signature_accepted() -> None:
    """Подпись, посчитанная тем же секретом, проходит проверку."""
    signature = webhooks.sign(SECRET, NOW, BODY)
    assert webhooks.verify(SECRET, NOW, BODY, signature, now=NOW)


def test_tampered_body_rejected() -> None:
    """Изменённое тело не проходит проверку.

    Это и есть цель подписи: адрес получателя знают все, кто его настраивал, и
    без подписи любой из них мог бы прислать «заявка закрыта».
    """
    signature = webhooks.sign(SECRET, NOW, BODY)
    assert not webhooks.verify(SECRET, NOW, BODY.replace("17", "18"), signature, now=NOW)


def test_wrong_secret_rejected() -> None:
    """Подпись чужим секретом не проходит."""
    signature = webhooks.sign("другой-секрет", NOW, BODY)
    assert not webhooks.verify(SECRET, NOW, BODY, signature, now=NOW)


def test_replay_outside_tolerance_rejected() -> None:
    """Перехваченный запрос нельзя повторить спустя время.

    Отметка времени входит в подписанные данные, поэтому подменить её, сохранив
    подпись, невозможно; остаётся лишь отвергнуть слишком старую.
    """
    signature = webhooks.sign(SECRET, NOW, BODY)
    late = NOW + webhooks.DEFAULT_TOLERANCE_SECONDS + 1
    assert not webhooks.verify(SECRET, NOW, BODY, signature, now=late)


def test_clock_skew_within_tolerance_accepted() -> None:
    """Небольшое расхождение часов получателя не ломает доставку."""
    signature = webhooks.sign(SECRET, NOW, BODY)
    skewed = NOW - webhooks.DEFAULT_TOLERANCE_SECONDS + 1
    assert webhooks.verify(SECRET, NOW, BODY, signature, now=skewed)


@pytest.mark.parametrize("timestamp", [NOW, NOW + 1])
def test_timestamp_changes_signature(timestamp: int) -> None:
    """Одно и то же тело в разные моменты подписывается по-разному.

    Иначе подпись тела была бы воспроизводима вечно, и защита от повтора
    существовала бы только на бумаге.
    """
    assert webhooks.sign(SECRET, timestamp, BODY) == webhooks.sign(SECRET, timestamp, BODY)
    assert webhooks.sign(SECRET, NOW, BODY) != webhooks.sign(SECRET, NOW + 100, BODY)


def test_signing_string_is_unambiguous() -> None:
    """Разделитель не позволяет собрать одну строку из разных данных."""
    assert webhooks.signing_string(NOW, BODY) == f"{NOW}.{BODY}"
