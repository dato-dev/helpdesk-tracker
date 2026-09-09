"""Правила предметной области для уведомлений."""

from __future__ import annotations

from enum import StrEnum


class NotificationChannel(StrEnum):
    """Канал доставки уведомления.

    Раньше поле было свободной строкой: в очередь попадал произвольный текст, и
    воркер получал канал, которого не существует (DATA-09).
    """

    EMAIL = "email"
    WEBHOOK = "webhook"
    TELEGRAM = "telegram"


class NotificationStatus(StrEnum):
    """Состояние уведомления в очереди."""

    QUEUED = "queued"
    SENT = "sent"
    ERROR = "error"


# Состояния, из которых уведомление больше не будет отправлено.
TERMINAL_NOTIFICATION_STATUSES = frozenset({NotificationStatus.SENT})
