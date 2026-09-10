"""Отправка сообщений в Mattermost (M13).

Используется входящий вебхук: Mattermost выдаёт адрес вида
``https://mm.example.com/hooks/<токен>``, и секретом служит сам адрес. Подписи
здесь нет и быть не может — формат тела задан Mattermost, а не нами.

Отсюда следствие: адрес вебхука — секрет, и обращаться с ним надо как с
секретом. Наружу через API он не отдаётся, как и остальные.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

from app.integrations.base import Delivery, DeliveryError, PermanentDeliveryError

if TYPE_CHECKING:
    from app.core.config import Settings

# Ответы, после которых повтор осмыслен. Остальные 4xx означают, что Mattermost
# понял запрос и принимать отказался — обычно вебхук удалён.
_RETRYABLE_STATUSES = frozenset({408, 425, 429})
_SERVER_ERROR_FLOOR = 500

# Ограничение Mattermost на длину сообщения.
MAX_MESSAGE = 4000


class MattermostSender:
    """Отправитель сообщений во входящий вебхук Mattermost."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.WEBHOOK_TIMEOUT_SECONDS),
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрыть клиент."""
        await self._client.aclose()

    async def send(self, delivery: Delivery) -> None:
        """Отправить сообщение в канал."""
        scheme = urlsplit(delivery.recipient).scheme
        allowed = {"http", "https"} if self._settings.WEBHOOK_ALLOW_INSECURE else {"https"}
        if scheme not in allowed:
            raise PermanentDeliveryError(f"Схема '{scheme}' недопустима для вебхука Mattermost")

        try:
            response = await self._client.post(
                delivery.recipient, json={"text": delivery.body[:MAX_MESSAGE]}
            )
        except httpx.HTTPError as exc:
            raise DeliveryError(f"Сбой запроса: {type(exc).__name__}") from exc

        if response.is_success:
            return
        code = response.status_code
        if code in _RETRYABLE_STATUSES or code >= _SERVER_ERROR_FLOOR:
            raise DeliveryError(f"Mattermost ответил {code}")
        raise PermanentDeliveryError(f"Mattermost ответил {code}")
