"""Чтение почтового ящика поддержки (M13).

Используется ``imaplib`` из стандартной библиотеки: отдельный асинхронный
IMAP-клиент добавил бы зависимость ради опроса раз в минуту. Блокирующие вызовы
уходят в поток — как и отправка почты.

Опрос, а не ``IDLE``. Письмо в поддержку не требует секундной реакции, а IDLE
держит соединение открытым и требует собственной обработки обрывов, переоткрытия
и таймаутов сервера: сложность заметная, выигрыш — десятки секунд.

Письмо помечается прочитанным только после того, как разобрано. При обрыве
посреди разбора сервер выдаст его снова, а от повторной обработки защищает
журнал ``inbound_emails``.
"""

from __future__ import annotations

import asyncio
import email
import imaplib
import re
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from email.message import Message

    from app.core.config import Settings

# Разбираем только текст. Вложения — задача ARCH-07, для неё нужны объектное
# хранилище и антивирус; до тех пор файл из письма просто не сохраняется.
_TEXT_TYPE = "text/plain"
_HTML_TYPE = "text/html"

_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s{2,}")

# Ограничение длины тела. Письмо с мегабайтом цитаты не должно превращаться в
# заявку, которую невозможно открыть.
MAX_BODY = 20_000


class ImapError(Exception):
    """Ящик недоступен или ответил неожиданно."""


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """Разобранное письмо."""

    uid: str
    message_id: str
    sender: str | None
    subject: str
    body: str
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def in_reply_to(self) -> str | None:
        """Заголовок ссылки на предыдущее сообщение."""
        return self.headers.get("in-reply-to")

    @property
    def references(self) -> str | None:
        """Цепочка предыдущих сообщений."""
        return self.headers.get("references")

    @property
    def authentication_results(self) -> str | None:
        """Вердикт проверки подлинности отправителя, если его проставил MTA."""
        return self.headers.get("authentication-results")


def decode_value(value: str | None) -> str:
    """Раскодировать заголовок, закодированный по RFC 2047.

    Тема письма на русском приходит как ``=?utf-8?B?...?=``; без раскодирования
    она попала бы в заявку в таком виде.
    """
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value))).strip()
    except (UnicodeDecodeError, LookupError, ValueError):
        # Испорченная кодировка не повод потерять письмо: лучше показать как
        # есть, чем отбросить обращение целиком.
        return value.strip()


def _part_text(part: Message) -> str:
    """Достать текст из части письма."""
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def extract_body(message: Message) -> str:
    """Собрать текстовое тело письма.

    Предпочитается ``text/plain``: разметку HTML пришлось бы вычищать, а
    почтовые клиенты всегда кладут обе версии. Части с вложениями пропускаются —
    файлы система пока не хранит.
    """
    plain: list[str] = []
    html: list[str] = []

    for part in message.walk() if message.is_multipart() else [message]:
        if part.get_content_maintype() == "multipart":
            continue
        if (part.get("Content-Disposition") or "").lower().startswith("attachment"):
            continue
        if part.get_content_type() == _TEXT_TYPE:
            plain.append(_part_text(part))
        elif part.get_content_type() == _HTML_TYPE:
            html.append(_part_text(part))

    if plain:
        return "\n".join(plain)[:MAX_BODY]
    if html:
        # Грубая очистка: письмо без текстовой части встречается редко, и
        # полноценный разбор HTML ради него добавил бы зависимость.
        stripped = _TAGS.sub(" ", "\n".join(html))
        return _SPACES.sub(" ", stripped).strip()[:MAX_BODY]
    return ""


class ImapClient:
    """Чтение писем из ящика поддержки."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _connect(self) -> imaplib.IMAP4:
        """Открыть соединение с ящиком.

        Пароль уходит серверу при ``login``: без шифрования он ушёл бы открытым
        текстом, поэтому обычное соединение поднимается до STARTTLS, а его отказ
        прекращает попытку.
        """
        settings = self._settings
        password = settings.IMAP_PASSWORD.get_secret_value() if settings.IMAP_PASSWORD else ""

        try:
            if settings.IMAP_USE_SSL:
                connection: imaplib.IMAP4 = imaplib.IMAP4_SSL(
                    settings.IMAP_HOST, settings.IMAP_PORT, timeout=settings.IMAP_TIMEOUT_SECONDS
                )
            else:
                connection = imaplib.IMAP4(
                    settings.IMAP_HOST, settings.IMAP_PORT, timeout=settings.IMAP_TIMEOUT_SECONDS
                )
                connection.starttls()
            connection.login(settings.IMAP_USERNAME, password)
            connection.select(settings.IMAP_FOLDER)
        except (imaplib.IMAP4.error, OSError) as exc:
            raise ImapError(f"Ящик недоступен: {type(exc).__name__}") from exc
        return connection

    def _fetch_sync(self, limit: int) -> list[InboundMessage]:
        """Прочитать непрочитанные письма, не помечая их."""
        connection = self._connect()
        try:
            status, data = connection.search(None, "UNSEEN")
            if status != "OK":
                raise ImapError("Поиск непрочитанных писем не выполнен")

            uids = (data[0] or b"").split()[:limit]
            return [
                message
                for message in (self._read(connection, uid) for uid in uids)
                if message is not None
            ]
        finally:
            self._close(connection)

    def _read(self, connection: imaplib.IMAP4, uid: bytes) -> InboundMessage | None:
        """Прочитать одно письмо.

        ``BODY.PEEK`` вместо ``BODY``: обычное чтение помечает письмо
        прочитанным сразу, и оборвавшийся разбор терял бы обращение навсегда.
        """
        status, data = connection.fetch(uid.decode(), "(BODY.PEEK[])")
        if status != "OK" or not data or not isinstance(data[0], tuple):
            logger.warning("Письмо {uid} не прочитано", uid=uid.decode())
            return None

        message = email.message_from_bytes(data[0][1])
        headers = {key.lower(): str(value) for key, value in message.items()}

        message_id = (message.get("Message-ID") or "").strip()
        if not message_id:
            # Без Message-ID письмо нельзя ни связать с заявкой, ни защитить от
            # повторной обработки. Такие письма шлют только самописные скрипты.
            logger.warning("Письмо без Message-ID пропущено")
            return None

        return InboundMessage(
            uid=uid.decode(),
            message_id=message_id,
            sender=message.get("From"),
            subject=decode_value(message.get("Subject")),
            body=extract_body(message),
            headers=headers,
        )

    def _mark_seen_sync(self, uids: list[str]) -> None:
        """Пометить письма прочитанными."""
        if not uids:
            return
        connection = self._connect()
        try:
            connection.store(",".join(uids), "+FLAGS", "\\Seen")
        except (imaplib.IMAP4.error, OSError) as exc:
            # Непомеченное письмо придёт снова; журнал разобранных писем не даст
            # создать по нему вторую заявку.
            logger.warning("Не удалось пометить письма прочитанными: {reason}", reason=exc)
        finally:
            self._close(connection)

    @staticmethod
    def _close(connection: imaplib.IMAP4) -> None:
        """Закрыть соединение, не роняя разбор на ошибке закрытия."""
        try:
            connection.close()
            connection.logout()
        except (imaplib.IMAP4.error, OSError):
            logger.debug("Соединение с ящиком закрылось с ошибкой")

    def _check_sync(self) -> dict[str, str]:
        """Проверить доступность ящика."""
        connection = self._connect()
        try:
            status, data = connection.search(None, "UNSEEN")
            unseen = len((data[0] or b"").split()) if status == "OK" else 0
        finally:
            self._close(connection)
        return {
            "host": self._settings.IMAP_HOST,
            "folder": self._settings.IMAP_FOLDER,
            "unseen": str(unseen),
        }

    async def fetch(self, limit: int) -> list[InboundMessage]:
        """Прочитать непрочитанные письма."""
        return await asyncio.to_thread(self._fetch_sync, limit)

    async def mark_seen(self, uids: list[str]) -> None:
        """Пометить письма разобранными."""
        await asyncio.to_thread(self._mark_seen_sync, uids)

    async def check(self) -> dict[str, str]:
        """Проверить связь с ящиком."""
        return await asyncio.to_thread(self._check_sync)
