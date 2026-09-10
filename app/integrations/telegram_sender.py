"""Доставка уведомлений в Telegram (M13).

Отдельный модуль от клиента Bot API: клиент умеет и получать сообщения, а
отправитель встраивается в очередь уведомлений с её повторами и списком
недоставленных. Разделение позволяет воркеру доставки не поднимать опрос
обновлений, а боту — не зависеть от очереди.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.integrations.base import Delivery, DeliveryError, PermanentDeliveryError
from app.integrations.telegram import TelegramClient, TelegramError

if TYPE_CHECKING:
    from app.core.config import Settings


class TelegramSender:
    """Отправитель уведомлений в чат Telegram."""

    def __init__(self, settings: Settings, client: TelegramClient | None = None) -> None:
        self._client = client or TelegramClient(settings)

    async def aclose(self) -> None:
        """Закрыть клиент."""
        await self._client.aclose()

    async def send(self, delivery: Delivery) -> None:
        """Отправить сообщение в чат."""
        try:
            chat_id = int(delivery.recipient)
        except ValueError as exc:
            # Получатель здесь — идентификатор чата. Нечисловое значение
            # означает испорченную запись очереди: повторять нечего.
            raise PermanentDeliveryError("Получатель не является идентификатором чата") from exc

        try:
            await self._client.send(chat_id, delivery.body)
        except TelegramError as exc:
            # Bot API не различает «чат удалён» и «сеть недоступна» кодом
            # ответа, поэтому повторяем: политика повторов сама остановится,
            # исчерпав попытки, и уведомление попадёт в недоставленные.
            raise DeliveryError(str(exc)) from exc
