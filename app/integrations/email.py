"""Отправка уведомлений по электронной почте.

Используется ``smtplib`` из стандартной библиотеки: отдельный асинхронный
SMTP-клиент добавил бы зависимость ради одного вызова в фоновом процессе, где
задержка не критична. Блокирующий вызов уходит в поток — держать событийный цикл
воркера занятым на время рукопожатия TLS нельзя, иначе остальные уведомления
ждут его молча.
"""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from typing import TYPE_CHECKING

from app.domain.mail import build_message_id
from app.integrations.base import Delivery, DeliveryError, PermanentDeliveryError

if TYPE_CHECKING:
    from app.core.config import Settings

# Ответы SMTP с кодом 5xx означают окончательный отказ (RFC 5321 §4.2.1):
# несуществующий ящик, отвергнутое содержимое. Коды 4xx — временные.
_PERMANENT_CODE_FLOOR = 500


class EmailSender:
    """Отправитель писем через SMTP."""

    def __init__(self, settings: Settings) -> None:
        self._host = settings.SMTP_HOST
        self._port = settings.SMTP_PORT
        self._username = settings.SMTP_USERNAME
        self._password = settings.SMTP_PASSWORD.get_secret_value() if settings.SMTP_PASSWORD else ""
        self._starttls = settings.SMTP_STARTTLS
        self._timeout = settings.SMTP_TIMEOUT_SECONDS
        self._from = settings.SMTP_FROM
        self._from_name = settings.SMTP_FROM_NAME
        self._domain = settings.mail_domain

    async def send(self, delivery: Delivery) -> None:
        """Отправить письмо, не блокируя событийный цикл."""
        message = self._build(delivery)
        await asyncio.to_thread(self._deliver, message)

    def _build(self, delivery: Delivery) -> EmailMessage:
        """Собрать письмо.

        ``formataddr`` вместо конкатенации: имя отправителя содержит кириллицу,
        и без кодирования заголовок уходит в виде, который часть почтовых
        клиентов показывает набором вопросительных знаков.
        """
        message = EmailMessage()
        message["From"] = formataddr((self._from_name, self._from))
        message["To"] = delivery.recipient
        message["Subject"] = delivery.subject
        # Идентификатор доставки в заголовке: по нему письмо в журнале почтового
        # сервера сопоставляется со строкой очереди.
        message["X-Helpdesk-Delivery"] = str(delivery.delivery_id)
        # Идентификатор сообщения выводится из номера уведомления: по нему ответ
        # пользователя связывается с заявкой. Тема для этого не годится — её
        # правят, переводят и дополняют префиксами (M13).
        message["Message-ID"] = build_message_id(delivery.delivery_id, self._domain)
        # Пометки автоматического письма. Без них автоответчик на той стороне
        # ответит на уведомление, мы ответим на его ответ, и переписка пойдёт по
        # кругу до исчерпания квоты почтового сервера.
        message["Auto-Submitted"] = "auto-generated"
        message["X-Loop"] = self._from
        message.set_content(delivery.body)
        return message

    def _deliver(self, message: EmailMessage) -> None:
        """Выполнить синхронную отправку. Вызывается в отдельном потоке."""
        try:
            with smtplib.SMTP(self._host, self._port, timeout=self._timeout) as client:
                if self._starttls:
                    # create_default_context проверяет сертификат и имя узла;
                    # передавать сюда непроверяющий контекст нельзя — это
                    # сводит на нет смысл STARTTLS.
                    client.starttls(context=ssl.create_default_context())
                if self._username:
                    client.login(self._username, self._password)
                client.send_message(message)
        except smtplib.SMTPResponseException as exc:
            if exc.smtp_code >= _PERMANENT_CODE_FLOOR:
                raise PermanentDeliveryError(f"SMTP {exc.smtp_code}") from exc
            raise DeliveryError(f"SMTP {exc.smtp_code}") from exc
        except smtplib.SMTPRecipientsRefused as exc:
            raise PermanentDeliveryError("Адрес получателя отвергнут") from exc
        except (smtplib.SMTPException, OSError) as exc:
            # Сетевой сбой, разрыв соединения, таймаут — повторяем.
            raise DeliveryError(f"Сбой SMTP: {type(exc).__name__}") from exc
