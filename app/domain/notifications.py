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
    MATTERMOST = "mattermost"


class NotificationStatus(StrEnum):
    """Состояние уведомления в очереди.

    ``SENDING`` появляется в момент, когда воркер забрал уведомление в работу.
    Без этого состояния два воркера, одновременно вынувшие из очереди один и тот
    же идентификатор, отправили бы письмо дважды: переход
    ``queued|error -> sending`` выполняется одним UPDATE с условием на текущий
    статус, и выигрывает ровно один.

    ``DEAD`` — исчерпаны попытки. Запись остаётся в базе: уведомление, которое
    не удалось доставить, важнее доставленного, и удалять его нельзя.
    """

    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    ERROR = "error"
    DEAD = "dead"


# Состояния, из которых уведомление больше не будет отправлено.
TERMINAL_NOTIFICATION_STATUSES = frozenset({NotificationStatus.SENT, NotificationStatus.DEAD})

# Состояния, из которых воркер вправе забрать уведомление в работу.
CLAIMABLE_STATUSES = frozenset({NotificationStatus.QUEUED, NotificationStatus.ERROR})
