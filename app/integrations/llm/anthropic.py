"""Клиент Anthropic Messages API (M14).

Отличия от OpenAI-совместимого протокола, из-за которых это отдельный клиент, а
не параметр общего: свой путь (``/v1/messages``), ключ в заголовке ``x-api-key``
вместо ``Authorization``, обязательная версия API заголовком, указания системы
отдельным полем ``system``, а не первым сообщением, и ответ содержимым из
блоков, а не одной строкой.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from app.domain.redaction import redact
from app.integrations.llm.base import LlmError, PermanentLlmError

if TYPE_CHECKING:
    from app.core.config import Settings

# Адрес по умолчанию. Вынесен настройкой, потому что в обращение к облаку
# организация может поставить свой шлюз.
DEFAULT_BASE_URL = "https://api.anthropic.com"

# Версия API фиксируется явно: без заголовка запрос отвергается, а «последняя»
# версия однажды поменяет формат ответа под работающей системой.
API_VERSION = "2023-06-01"


class AnthropicClient:
    """Обращения к Messages API."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        key = settings.LLM_API_KEY
        if key is None:
            raise PermanentLlmError("LLM_API_KEY не задан")

        self._model = settings.LLM_MODEL
        self._max_tokens = settings.LLM_MAX_TOKENS
        self._redact = not settings.LLM_SKIP_REDACTION

        proxy = settings.LLM_PROXY_URL
        try:
            self._client = client or httpx.AsyncClient(
                base_url=(settings.LLM_BASE_URL or DEFAULT_BASE_URL).rstrip("/"),
                timeout=settings.LLM_TIMEOUT_SECONDS,
                headers={
                    "x-api-key": key.get_secret_value(),
                    "anthropic-version": API_VERSION,
                },
                # Прокси задаётся здесь и только здесь: в России домен
                # api.anthropic.com недоступен, а подмена переменных окружения
                # процесса увела бы через прокси и обращения к своей базе.
                proxy=proxy.get_secret_value() if proxy else None,
                follow_redirects=False,
            )
        except (ValueError, httpx.InvalidURL) as exc:
            # В адресе прокси стоят учётные данные, а исходное исключение
            # печатает разобранный адрес целиком. Наружу уходит только тип.
            raise PermanentLlmError(f"LLM_PROXY_URL не разобран: {type(exc).__name__}") from None

    async def aclose(self) -> None:
        """Закрыть клиент."""
        await self._client.aclose()

    @property
    def model(self) -> str:
        """Имя модели."""
        return self._model

    async def complete(self, system: str, prompt: str) -> str:
        """Получить текст по указаниям и данным."""
        payload: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "system": system,
            "messages": [
                {"role": "user", "content": redact(prompt) if self._redact else prompt},
            ],
        }

        try:
            response = await self._client.post("/v1/messages", json=payload)
        except httpx.HTTPError as exc:
            # Только тип: в тексте исключения адрес, а в адресе бывает ключ.
            raise LlmError(f"Модель недоступна: {type(exc).__name__}") from exc

        _check(response)
        return _text(response)


def _check(response: httpx.Response) -> None:
    """Разобрать код ответа."""
    code = response.status_code
    if code < httpx.codes.BAD_REQUEST:
        return
    if code == httpx.codes.TOO_MANY_REQUESTS:
        raise LlmError("Лимит обращений к модели исчерпан")
    if code >= httpx.codes.INTERNAL_SERVER_ERROR:
        raise LlmError(f"Поставщик модели ответил {code}")
    if code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
        raise PermanentLlmError("Поставщик модели отказал в доступе: проверьте ключ")
    raise PermanentLlmError(f"Поставщик модели отверг запрос: {code}")


def _text(response: httpx.Response) -> str:
    """Достать текст из ответа.

    Содержимое приходит списком блоков: кроме текста там бывают вызовы
    инструментов и рассуждения. Берутся только текстовые — остальное нам не
    предназначено.
    """
    try:
        document = response.json()
    except ValueError as exc:
        raise LlmError("Поставщик модели вернул не JSON") from exc

    blocks = document.get("content") if isinstance(document, dict) else None
    if not isinstance(blocks, list):
        raise LlmError("В ответе модели нет содержимого")

    parts = [
        block["text"]
        for block in blocks
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    text = "\n".join(parts).strip()
    if not text:
        raise LlmError("Модель вернула пустой ответ")
    return text
