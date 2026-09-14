"""Политика повторов для работы с недоступными внешними системами.

Жила в ``domain/notifications`` — там появился первый потребитель. Ничего про
уведомления здесь нет и не было, а с приходом операций в трекеры задач (M12)
прежнее место стало просто неверным адресом.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Параметры повторной попытки.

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
    Разброс обязателен: без него все попытки, отвергнутые одним и тем же сбоем,
    повторяются синхронно и воспроизводят пик нагрузки, который этот сбой и
    вызвал. Источник случайности снаружи — иначе функция перестала бы быть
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
    """Проверить, исчерпаны ли попытки."""
    return attempts >= policy.max_attempts
