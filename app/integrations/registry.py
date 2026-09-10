"""Подбор отправителя по каналу уведомления.

Единственное место, где канал из базы превращается в конкретную реализацию.
Ненастроенный канал не остаётся без ответа: вместо него подставляется заглушка,
сообщающая постоянную ошибку. Иначе воркер, встретив канал без отправителя,
падал бы с KeyError на каждом уведомлении.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.domain.notifications import NotificationChannel
from app.integrations.base import Sender, UnavailableSender
from app.integrations.email import EmailSender
from app.integrations.mattermost import MattermostSender
from app.integrations.telegram import TelegramError
from app.integrations.telegram_sender import TelegramSender
from app.integrations.webhook import WebhookSender

if TYPE_CHECKING:
    from app.core.config import Settings


class SenderRegistry:
    """Набор отправителей, живущий столько же, сколько процесс воркера."""

    def __init__(self, settings: Settings) -> None:
        self._webhook = WebhookSender(settings)
        self._mattermost = MattermostSender(settings)
        self._telegram: TelegramSender | None = None

        email: Sender = (
            EmailSender(settings)
            if settings.email_enabled
            else UnavailableSender(NotificationChannel.EMAIL, "не задан SMTP_HOST")
        )
        self._senders: dict[NotificationChannel, Sender] = {
            NotificationChannel.EMAIL: email,
            NotificationChannel.WEBHOOK: self._webhook,
            NotificationChannel.MATTERMOST: self._mattermost,
            NotificationChannel.TELEGRAM: self._build_telegram(settings),
        }

    def _build_telegram(self, settings: Settings) -> Sender:
        """Подобрать отправителя Telegram.

        Клиент строится сразу: без токена он не создаётся вовсе, и узнать об
        этом лучше при запуске воркера, чем на первом уведомлении.
        """
        if not settings.telegram_enabled:
            return UnavailableSender(NotificationChannel.TELEGRAM, "не задан TELEGRAM_BOT_TOKEN")
        try:
            self._telegram = TelegramSender(settings)
        except TelegramError as exc:  # pragma: no cover — токен проверен выше
            return UnavailableSender(NotificationChannel.TELEGRAM, str(exc))
        return self._telegram

    def resolve(self, channel: NotificationChannel) -> Sender:
        """Вернуть отправителя для канала."""
        return self._senders[channel]

    async def aclose(self) -> None:
        """Освободить ресурсы отправителей."""
        await self._webhook.aclose()
        await self._mattermost.aclose()
        if self._telegram is not None:
            await self._telegram.aclose()
