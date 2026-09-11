"""Клиент Bot API Telegram (M13).

**Про прокси.** В России домен ``api.telegram.org`` недоступен, и без прокси бот
не запустится вовсе. Поэтому адрес прокси — обычная настройка, а не обходной
путь: поддерживаются ``http://``, ``https://`` и ``socks5://``, в том числе с
учётными данными в адресе. Организация, поднявшая собственный сервер
``telegram-bot-api``, вместо прокси меняет базовый адрес.

Получение сообщений — длинным опросом (``getUpdates``), а не вебхуком: вебхук
требует публичного адреса с действующим сертификатом, которого у внутренней
системы поддержки обычно нет, да и через прокси он бы не работал.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from loguru import logger

if TYPE_CHECKING:
    from app.core.config import Settings

# Телеграм режет сообщения длиннее 4096 символов. Обрезаем сами, чтобы отправка
# не отклонялась целиком из-за длинного описания заявки.
MAX_MESSAGE = 4096

# Запас поверх времени длинного опроса: сервер держит запрос открытым ровно
# столько, сколько попросили, и таймаут клиента обязан это пережить.
_TIMEOUT_MARGIN_SECONDS = 10


class TelegramError(Exception):
    """Bot API недоступен или ответил отказом."""


@dataclass(frozen=True, slots=True)
class Update:
    """Входящее сообщение бота."""

    update_id: int
    chat_id: int
    text: str
    sender_name: str | None = None


class TelegramClient:
    """Обращения к Bot API."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        token = settings.TELEGRAM_BOT_TOKEN
        if token is None:
            raise TelegramError("TELEGRAM_BOT_TOKEN не задан")

        self._base = f"{settings.TELEGRAM_API_URL.rstrip('/')}/bot{token.get_secret_value()}"
        self._poll_timeout = settings.TELEGRAM_POLL_TIMEOUT_SECONDS
        proxy = settings.TELEGRAM_PROXY_URL
        try:
            self._client = client or httpx.AsyncClient(
                # Прокси задаётся здесь и только здесь: подменять переменные
                # окружения процесса ради одного клиента значило бы увести через
                # прокси и обращения к своей же базе.
                proxy=proxy.get_secret_value() if proxy else None,
                timeout=httpx.Timeout(self._poll_timeout + _TIMEOUT_MARGIN_SECONDS),
                follow_redirects=False,
            )
        except (ValueError, httpx.InvalidURL) as exc:
            # Сообщение исходного исключения содержит разобранный адрес целиком,
            # а в адресе прокси стоят учётные данные. Наружу уходит только тип.
            raise TelegramError(f"TELEGRAM_PROXY_URL не разобран: {type(exc).__name__}") from None

    async def aclose(self) -> None:
        """Закрыть клиент."""
        await self._client.aclose()

    async def _call(self, method: str, payload: dict[str, Any]) -> Any:
        """Выполнить вызов Bot API."""
        try:
            response = await self._client.post(f"{self._base}/{method}", json=payload)
        except httpx.HTTPError as exc:
            raise TelegramError(f"Bot API недоступен: {type(exc).__name__}") from exc

        if response.status_code != httpx.codes.OK:
            # Тело ответа наружу не уходит: в нём встречается сам токен бота.
            logger.warning(
                "Telegram отверг {method}: HTTP {status}",
                method=method,
                status=response.status_code,
            )
            raise TelegramError(f"Bot API вернул {response.status_code}")

        document = response.json()
        if not document.get("ok"):
            raise TelegramError(str(document.get("description", "неизвестная ошибка")))
        return document.get("result")

    async def check(self) -> str:
        """Убедиться, что токен рабочий, и вернуть имя бота."""
        result = await self._call("getMe", {})
        return str(result.get("username", "")) if isinstance(result, dict) else ""

    async def poll(self, offset: int | None) -> list[Update]:
        """Забрать новые сообщения длинным опросом.

        ``offset`` подтверждает предыдущую порцию: Telegram хранит обновления
        сутки и выдаёт их заново, пока не получит подтверждения.
        """
        payload: dict[str, Any] = {
            "timeout": self._poll_timeout,
            # Нужны только сообщения: подписки на всё подряд означали бы разбор
            # событий, которые бот не обрабатывает.
            "allowed_updates": ["message"],
        }
        if offset is not None:
            payload["offset"] = offset

        result = await self._call("getUpdates", payload)
        if not isinstance(result, list):
            return []
        return [update for update in map(_parse_update, result) if update is not None]

    async def send(self, chat_id: int, text: str) -> None:
        """Отправить сообщение в чат."""
        await self._call(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": text[:MAX_MESSAGE],
                # Разметка отключена: текст заявки пишет пользователь, и звёздочка
                # в нём не должна ломать отправку разбором сущностей.
                "disable_web_page_preview": True,
            },
        )


def _parse_update(raw: Any) -> Update | None:
    """Разобрать обновление, отбросив всё, что не текстовое сообщение."""
    if not isinstance(raw, dict):
        return None

    message = raw.get("message")
    if not isinstance(message, dict):
        return None

    chat = message.get("chat")
    text = message.get("text")
    if not isinstance(chat, dict) or not isinstance(text, str):
        return None

    sender = message.get("from") or {}
    name = " ".join(
        part
        for part in (sender.get("first_name"), sender.get("last_name"))
        if isinstance(part, str) and part
    )
    return Update(
        update_id=int(raw["update_id"]),
        chat_id=int(chat["id"]),
        text=text.strip(),
        sender_name=name or sender.get("username"),
    )
