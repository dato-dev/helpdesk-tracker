"""Клиент OpenAI-совместимого ``/v1/chat/completions`` (M14).

Тот же протокол понимают Ollama, LocalAI и vLLM, поэтому этот клиент и есть
ответ на требование «возможность работать полностью локально»: адрес в
настройке вместо модели внутри образа.

Ключ здесь необязателен — локальной модели он не нужен.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from app.domain.redaction import redact
from app.integrations.llm.base import LlmError, PermanentLlmError

if TYPE_CHECKING:
    from app.core.config import Settings


class OpenAiCompatibleClient:
    """Обращения к чат-совместимому поставщику."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        if not settings.LLM_BASE_URL:
            raise PermanentLlmError("LLM_BASE_URL не задан")

        self._model = settings.LLM_MODEL
        self._max_tokens = settings.LLM_MAX_TOKENS
        self._redact = not settings.LLM_SKIP_REDACTION

        key = settings.LLM_API_KEY
        proxy = settings.LLM_PROXY_URL
        try:
            self._client = client or httpx.AsyncClient(
                base_url=settings.LLM_BASE_URL.rstrip("/"),
                timeout=settings.LLM_TIMEOUT_SECONDS,
                headers={"Authorization": f"Bearer {key.get_secret_value()}"} if key else {},
                proxy=proxy.get_secret_value() if proxy else None,
                follow_redirects=False,
            )
        except (ValueError, httpx.InvalidURL) as exc:
            raise PermanentLlmError(f"LLM_PROXY_URL не разобран: {type(exc).__name__}") from None

    async def aclose(self) -> None:
        """Закрыть клиент."""
        await self._client.aclose()

    @property
    def model(self) -> str:
        """Имя модели."""
        return self._model

    async def complete(self, system: str, prompt: str) -> str:
        """Получить текст по указаниям и данным.

        Указания уходят сообщением роли ``system``, данные — ролью ``user``:
        смешивать их нельзя, потому что данные пишет посторонний человек.
        """
        payload: dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": redact(prompt) if self._redact else prompt},
            ],
        }

        try:
            response = await self._client.post("/v1/chat/completions", json=payload)
        except httpx.HTTPError as exc:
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
    """Достать текст из ответа."""
    try:
        document = response.json()
    except ValueError as exc:
        raise LlmError("Поставщик модели вернул не JSON") from exc

    choices = document.get("choices") if isinstance(document, dict) else None
    if not isinstance(choices, list) or not choices:
        raise LlmError("В ответе модели нет содержимого")

    first = choices[0]
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise LlmError("Модель вернула пустой ответ")
    return content.strip()
