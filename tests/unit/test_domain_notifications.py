"""Состояния уведомления (ARCH-06).

Политика повторов переехала в ``domain/retry`` вместе со вторым потребителем —
см. tests/unit/test_domain_retry.py.
"""

from __future__ import annotations

from app.domain.notifications import (
    CLAIMABLE_STATUSES,
    TERMINAL_NOTIFICATION_STATUSES,
    NotificationStatus,
)


def test_terminal_and_claimable_statuses_do_not_overlap() -> None:
    """Забрать в работу можно только то, что ещё не завершено.

    Пересечение означало бы, что воркер способен повторно отправить уже
    доставленное уведомление.
    """
    assert not TERMINAL_NOTIFICATION_STATUSES & CLAIMABLE_STATUSES
    assert NotificationStatus.SENDING not in CLAIMABLE_STATUSES
