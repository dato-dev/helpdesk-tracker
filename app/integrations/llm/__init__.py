"""Генеративные модели: выбор поставщика и общий клиент процесса (M14).

Развилка по ``LlmProvider`` закрыта ``assert_never``: третий поставщик обязан
ломать сборку, а не тихо проваливаться в чужую ветку.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, assert_never

from app.domain.assistant import LlmProvider
from app.integrations.llm.anthropic import AnthropicClient
from app.integrations.llm.base import Completer, LlmError, PermanentLlmError
from app.integrations.llm.openai import OpenAiCompatibleClient

if TYPE_CHECKING:
    from app.core.config import Settings

__all__ = [
    "AnthropicClient",
    "Completer",
    "LlmClient",
    "LlmError",
    "OpenAiCompatibleClient",
    "PermanentLlmError",
    "build_completer",
    "close_completer",
    "get_completer",
]


# Закрывать соединение умеют оба клиента, но к способности породить текст это
# отношения не имеет, и в протокол `Completer` не входит: иначе подделка в тесте
# обязана была бы уметь закрываться.
type LlmClient = AnthropicClient | OpenAiCompatibleClient


def build_completer(settings: Settings) -> LlmClient:
    """Собрать клиент выбранного поставщика."""
    provider = settings.llm_provider
    if provider is None:
        raise PermanentLlmError("LLM_PROVIDER не задан")

    match provider:
        case LlmProvider.ANTHROPIC:
            return AnthropicClient(settings)
        case LlmProvider.OPENAI:
            return OpenAiCompatibleClient(settings)
        case _:  # pragma: no cover — исчерпано выше
            assert_never(provider)


class _Provider:
    """Держатель общего клиента процесса.

    Один на процесс: соединение переиспользуется между запросами, а клиент на
    запрос устанавливал бы TLS-сессию заново на каждое нажатие кнопки.
    """

    def __init__(self) -> None:
        self._client: LlmClient | None = None

    def get(self, settings: Settings) -> Completer | None:
        """Вернуть клиент либо ``None``, если поставщик не настроен.

        ``None`` — не ошибка: генеративная помощь выключена, остальное
        работает как прежде.
        """
        if not settings.llm_enabled:
            return None
        if self._client is None:
            self._client = build_completer(settings)
        return self._client

    async def aclose(self) -> None:
        """Закрыть соединение."""
        client = self._client
        self._client = None
        if client is not None:
            await client.aclose()


_provider = _Provider()


def get_completer() -> Completer | None:
    """Вернуть общий клиент генеративной модели процесса."""
    from app.core.config import settings  # noqa: PLC0415 — импорт по требованию

    return _provider.get(settings)


async def close_completer() -> None:
    """Закрыть общий клиент."""
    await _provider.aclose()
