"""Политика повторных попыток доставки (ARCH-06).

Проверяется чистая функция: ни очереди, ни базы, ни времени — только правило
«через сколько повторить попытку номер N».
"""

from __future__ import annotations

import pytest

from app.domain.notifications import (
    CLAIMABLE_STATUSES,
    TERMINAL_NOTIFICATION_STATUSES,
    NotificationStatus,
    RetryPolicy,
    is_exhausted,
    retry_delay,
)

POLICY = RetryPolicy(
    max_attempts=5, base_seconds=10.0, factor=3.0, max_seconds=600.0, jitter_ratio=0.2
)

# Разброс отключён: с ним ожидаемые значения пришлось бы задавать интервалом, и
# ошибка в самой формуле роста прошла бы незамеченной.
NO_JITTER = RetryPolicy(
    max_attempts=5, base_seconds=10.0, factor=3.0, max_seconds=600.0, jitter_ratio=0.0
)


def test_delay_grows_exponentially() -> None:
    """Задержка растёт по степени основания, начиная с базовой."""
    delays = [retry_delay(NO_JITTER, attempt, rand=0.0) for attempt in range(1, 5)]
    assert delays == [10.0, 30.0, 90.0, 270.0]


def test_delay_is_capped() -> None:
    """Рост ограничен потолком.

    Без потолка шестая попытка ушла бы на несколько часов вперёд, и уведомление
    о нарушенном сроке приходило бы на следующий день.
    """
    assert retry_delay(NO_JITTER, 10, rand=0.0) == 600.0


@pytest.mark.parametrize("rand", [0.0, 0.5, 0.999])
def test_jitter_stays_within_policy(rand: float) -> None:
    """Разброс уменьшает задержку, но не выводит её за границы политики.

    Разброс односторонний — вниз: превысить потолок задержка не должна, иначе
    настройка ``NOTIFY_RETRY_MAX_SECONDS`` перестала бы что-либо гарантировать.
    """
    delay = retry_delay(POLICY, 3, rand=rand)
    ceiling = 90.0
    assert ceiling * (1 - POLICY.jitter_ratio) <= delay <= ceiling


def test_jitter_spreads_repeats() -> None:
    """Разные источники случайности дают разные задержки.

    Без разброса все уведомления, отвергнутые одним сбоем, повторились бы
    одновременно и воспроизвели пик, который этот сбой и вызвал.
    """
    assert retry_delay(POLICY, 4, rand=0.0) != retry_delay(POLICY, 4, rand=0.9)


def test_attempt_numbering_starts_at_one() -> None:
    """Нулевая или отрицательная попытка — ошибка вызывающего, а не тихий ноль."""
    with pytest.raises(ValueError, match="начинается с 1"):
        retry_delay(POLICY, 0, rand=0.0)


@pytest.mark.parametrize(("attempts", "exhausted"), [(0, False), (4, False), (5, True), (9, True)])
def test_exhaustion_matches_policy(attempts: int, exhausted: bool) -> None:
    """Попытки исчерпаны, когда их число достигло предела политики."""
    assert is_exhausted(POLICY, attempts) is exhausted


def test_terminal_and_claimable_statuses_do_not_overlap() -> None:
    """Забрать в работу можно только то, что ещё не завершено.

    Пересечение означало бы, что воркер способен повторно отправить уже
    доставленное уведомление.
    """
    assert not TERMINAL_NOTIFICATION_STATUSES & CLAIMABLE_STATUSES
    assert NotificationStatus.SENDING not in CLAIMABLE_STATUSES
