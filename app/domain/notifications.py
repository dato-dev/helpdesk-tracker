"""Правила предметной области для уведомлений."""

from __future__ import annotations

from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Параметры повторной отправки.

    Экспоненциальный рост с потолком: первые попытки идут часто — большинство
    отказов кратковременны (перезапуск SMTP-сервера, сетевой сбой), — а дальше
    интервал растёт, чтобы не долбить недоступную систему сотнями запросов.
    """

    max_attempts: int
    base_seconds: float
    factor: float
    max_seconds: float
    jitter_ratio: float


def retry_delay(policy: RetryPolicy, attempt: int, *, rand: float) -> float:
    """Вычислить задержку перед попыткой номер ``attempt`` (нумерация с 1).

    ``rand`` — доля случайности в диапазоне [0, 1), передаётся вызывающим.
    Разброс обязателен: без него все уведомления, отвергнутые одним и тем же
    сбоем, повторяются синхронно и воспроизводят пик нагрузки, который этот сбой
    и вызвал. Источник случайности снаружи — иначе функция перестала бы быть
    проверяемой.
    """
    if attempt < 1:
        raise ValueError("Номер попытки начинается с 1")

    ceiling = min(policy.base_seconds * policy.factor ** (attempt - 1), policy.max_seconds)
    # Разброс односторонний, вниз от расчётного значения: задержка не должна
    # превышать потолок, заданный политикой.
    spread = ceiling * policy.jitter_ratio
    return ceiling - spread * rand


def is_exhausted(policy: RetryPolicy, attempts: int) -> bool:
    """Проверить, исчерпаны ли попытки доставки."""
    return attempts >= policy.max_attempts
