"""Подпись исходящих webhook.

Модуль намеренно ограничен стандартной библиотекой: подпись — чистая функция от
секрета, отметки времени и тела, и проверяется без сети.

Схема повторяет принятую в GitHub и Stripe: подписывается не тело само по себе,
а строка ``<timestamp>.<body>``. Подпись одного лишь тела воспроизводима вечно —
перехватив запрос, его можно повторить через месяц, и получатель не отличит
повтор от оригинала. Отметка времени входит в подписанные данные, поэтому
подделать её, сохранив подпись, нельзя, а получатель отвергает запросы старше
допустимого расхождения часов.
"""

from __future__ import annotations

import hashlib
import hmac
from enum import StrEnum


class WebhookFormat(StrEnum):
    """Форма тела исходящего уведомления.

    ``generic`` — наш собственный документ с подписью HMAC: получатель проверяет
    подлинность и обрабатывает событие программно.

    ``mattermost`` — сообщение для входящего вебхука Mattermost. Подписи там нет
    и быть не может: секретом служит сам адрес, который выдаёт Mattermost, а
    формат тела задан им же.
    """

    GENERIC = "generic"
    MATTERMOST = "mattermost"


# Заголовки ответа выбраны по образцу распространённых реализаций: получателю,
# который уже умеет проверять подпись GitHub, не приходится писать новый разбор.
SIGNATURE_HEADER = "X-Helpdesk-Signature"
TIMESTAMP_HEADER = "X-Helpdesk-Timestamp"
DELIVERY_HEADER = "X-Helpdesk-Delivery"
EVENT_HEADER = "X-Helpdesk-Event"

# Префикс называет алгоритм: без него смена алгоритма потребовала бы
# согласованного обновления обеих сторон одномоментно.
SIGNATURE_PREFIX = "sha256="

# Допустимое расхождение часов между отправителем и получателем. Пять минут —
# компромисс: меньше ломается на неточных часах, больше даёт окно для повтора.
DEFAULT_TOLERANCE_SECONDS = 300


def signing_string(timestamp: int, body: str) -> str:
    """Собрать строку, которая подписывается.

    Разделитель — точка: она не встречается в десятичной записи отметки
    времени, поэтому разбор однозначен и склеить два разных набора данных в
    одну и ту же строку нельзя.
    """
    return f"{timestamp}.{body}"


def sign(secret: str, timestamp: int, body: str) -> str:
    """Вычислить подпись тела webhook."""
    digest = hmac.new(
        secret.encode("utf-8"),
        signing_string(timestamp, body).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{SIGNATURE_PREFIX}{digest}"


def verify(
    secret: str,
    timestamp: int,
    body: str,
    signature: str,
    *,
    now: int,
    tolerance_seconds: int = DEFAULT_TOLERANCE_SECONDS,
) -> bool:
    """Проверить подпись и свежесть запроса.

    Существует ради тестов и как эталон для получателя: сама система webhook
    только отправляет. Сравнение — ``compare_digest``: обычное ``==``
    прекращает сравнение на первом различии, и по времени ответа подпись
    подбирается побайтово.
    """
    if abs(now - timestamp) > tolerance_seconds:
        return False
    return hmac.compare_digest(sign(secret, timestamp, body), signature)
