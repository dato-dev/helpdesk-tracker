"""Исходящие webhook с подписью HMAC.

Получатель обязан уметь отличить наше сообщение от подделки: URL известен всем,
кто его настраивал, и без подписи любой, кто этот адрес узнал, может прислать
«заявка закрыта». Подпись считается в ``app.domain.webhooks`` — здесь только
транспорт и разбор ответа.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

from app.core.clock import utcnow
from app.domain import webhooks
from app.integrations.base import Delivery, DeliveryError, PermanentDeliveryError

if TYPE_CHECKING:
    from app.core.config import Settings

# Ответы, после которых повтор осмыслен: получатель перегружен либо временно
# сломан. Остальные 4xx означают, что он сообщение понял и принимать отказался.
_RETRYABLE_STATUSES = frozenset({408, 425, 429})
_SERVER_ERROR_FLOOR = 500

# Схемы, по которым разрешено обращаться наружу. Ограничение снимает целый класс
# подделок: без него в настройки подписки можно записать file:// или gopher://.
_SECURE_SCHEMES = frozenset({"https"})
_INSECURE_SCHEMES = frozenset({"http", "https"})


def allowed_schemes(settings: Settings) -> frozenset[str]:
    """Вернуть схемы URL, разрешённые текущей конфигурацией."""
    return _INSECURE_SCHEMES if settings.WEBHOOK_ALLOW_INSECURE else _SECURE_SCHEMES


def validate_url(url: str, settings: Settings) -> None:
    """Проверить, что по адресу вообще допустимо отправлять webhook.

    Проверка выполняется дважды: при сохранении подписки — чтобы администратор
    узнал об ошибке сразу, — и перед отправкой, потому что настройка
    ``WEBHOOK_ALLOW_INSECURE`` могла измениться после сохранения.
    """
    parts = urlsplit(url)
    allowed = allowed_schemes(settings)
    if parts.scheme not in allowed:
        raise ValueError(f"Схема '{parts.scheme}' недопустима; разрешены: {sorted(allowed)}")
    if not parts.hostname:
        raise ValueError("В адресе не указан узел")


class WebhookSender:
    """Отправитель webhook по HTTP."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        # Клиент переиспользуется между отправками: установка TLS-сессии на
        # каждое событие заметно дороже самой передачи.
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.WEBHOOK_TIMEOUT_SECONDS),
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрыть клиент и освободить соединения."""
        await self._client.aclose()

    async def send(self, delivery: Delivery) -> None:
        """Доставить webhook получателю."""
        if delivery.secret is None:
            raise PermanentDeliveryError("Для webhook не задан секрет подписи")

        try:
            validate_url(delivery.recipient, self._settings)
        except ValueError as exc:
            raise PermanentDeliveryError(str(exc)) from exc

        timestamp = int(utcnow().timestamp())
        headers = {
            "Content-Type": "application/json",
            webhooks.SIGNATURE_HEADER: webhooks.sign(delivery.secret, timestamp, delivery.body),
            webhooks.TIMESTAMP_HEADER: str(timestamp),
            webhooks.DELIVERY_HEADER: str(delivery.delivery_id),
            webhooks.EVENT_HEADER: str(delivery.event or ""),
        }

        try:
            # content, а не json=: подпись считается по конкретной строке, и
            # повторная сериализация могла бы изменить пробелы и порядок ключей,
            # после чего получатель не сошёлся бы с нами в подписи.
            response = await self._client.post(
                delivery.recipient, content=delivery.body.encode("utf-8"), headers=headers
            )
        except httpx.HTTPError as exc:
            raise DeliveryError(f"Сбой запроса: {type(exc).__name__}") from exc

        self._check(response)

    @staticmethod
    def _check(response: httpx.Response) -> None:
        """Разобрать ответ получателя."""
        if response.is_success:
            return
        code = response.status_code
        if code in _RETRYABLE_STATUSES or code >= _SERVER_ERROR_FLOOR:
            raise DeliveryError(f"Получатель ответил {code}")
        # Перенаправления сюда же: следовать за ними нельзя — редирект уводит
        # подписанное тело на адрес, которого администратор не настраивал.
        raise PermanentDeliveryError(f"Получатель ответил {code}")
