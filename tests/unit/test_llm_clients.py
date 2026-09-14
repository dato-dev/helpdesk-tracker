"""Клиенты генеративных моделей (M14).

Поставщик заменён поддельным транспортом: проверяется не то, как пишет модель, а
то, как мы с ней разговариваем — что уходит в запросе, как разбирается ответ и
что считается поводом для повтора.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.domain.assistant import LlmProvider
from app.integrations.llm import (
    AnthropicClient,
    LlmError,
    OpenAiCompatibleClient,
    PermanentLlmError,
    build_completer,
)
from tests.conftest import VALID_DB_URL, VALID_SECRET

if TYPE_CHECKING:
    from collections.abc import Callable

SYSTEM = "Ты помогаешь сотруднику поддержки."
PROMPT = "Заявка: не печатает принтер"


def _settings(**overrides: Any) -> Settings:
    """Настройки с включённой генеративной помощью."""
    return Settings(
        _env_file=None,
        DATABASE_URL=VALID_DB_URL,  # type: ignore[arg-type]
        JWT_SECRET=VALID_SECRET,  # type: ignore[arg-type]
        ENVIRONMENT="ci",
        **overrides,
    )


def _anthropic(
    handler: Callable[[httpx.Request], httpx.Response], **overrides: Any
) -> AnthropicClient:
    """Клиент Anthropic поверх поддельного транспорта."""
    settings = _settings(LLM_PROVIDER="anthropic", LLM_API_KEY=SecretStr("sk-test"), **overrides)
    return AnthropicClient(
        settings,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://api.anthropic.com",
            headers={"x-api-key": "sk-test", "anthropic-version": "2023-06-01"},
        ),
    )


def _openai(
    handler: Callable[[httpx.Request], httpx.Response], **overrides: Any
) -> OpenAiCompatibleClient:
    """Клиент OpenAI-совместимого поставщика поверх поддельного транспорта."""
    settings = _settings(LLM_PROVIDER="openai", LLM_BASE_URL="http://ollama:11434", **overrides)
    return OpenAiCompatibleClient(
        settings,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://ollama:11434"
        ),
    )


def _says(text: str) -> Callable[[httpx.Request], httpx.Response]:
    """Ответ Anthropic с заданным текстом."""
    return lambda _: httpx.Response(200, json={"content": [{"type": "text", "text": text}]})


def _chats(text: str) -> Callable[[httpx.Request], httpx.Response]:
    """Ответ OpenAI-совместимого поставщика с заданным текстом."""
    return lambda _: httpx.Response(
        200, json={"choices": [{"message": {"role": "assistant", "content": text}}]}
    )


# --- Выбор поставщика -------------------------------------------------------------- #


def test_provider_is_chosen_by_setting() -> None:
    """Настройка выбирает клиент; опечатка сюда не дойдёт — её ловит тип поля."""
    anthropic = build_completer(
        _settings(LLM_PROVIDER="anthropic", LLM_API_KEY=SecretStr("sk-test"))
    )
    local = build_completer(_settings(LLM_PROVIDER="openai", LLM_BASE_URL="http://ollama:11434"))

    assert isinstance(anthropic, AnthropicClient)
    assert isinstance(local, OpenAiCompatibleClient)


def test_unconfigured_provider_refuses_to_build() -> None:
    """Без выбранного поставщика клиент не собирается."""
    with pytest.raises(PermanentLlmError):
        build_completer(_settings())


def test_cloud_without_key_is_not_enabled() -> None:
    """Облачный поставщик без ключа считается ненастроенным.

    Иначе кнопка появилась бы, а ответ приходил бы отказом в доступе.
    """
    settings = _settings(LLM_PROVIDER="anthropic")

    assert settings.llm_provider is LlmProvider.ANTHROPIC
    assert settings.llm_enabled is False


def test_local_provider_needs_no_key() -> None:
    """Локальной модели ключ не нужен."""
    assert _settings(LLM_PROVIDER="openai", LLM_BASE_URL="http://ollama:11434").llm_enabled


# --- Обычная работа ---------------------------------------------------------------- #


async def test_anthropic_returns_text() -> None:
    """Текст достаётся из блоков содержимого."""
    client = _anthropic(_says("Перезагрузите очередь печати"))

    assert await client.complete(SYSTEM, PROMPT) == "Перезагрузите очередь печати"
    await client.aclose()


async def test_anthropic_sends_system_apart_from_data() -> None:
    """Указания уходят отдельным полем, а не вместе с данными заявки.

    Смешивать их значит предлагать модели считать текст заявителя указаниями.
    """
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"content": [{"type": "text", "text": "ок"}]})

    client = _anthropic(handler)
    await client.complete(SYSTEM, PROMPT)

    assert sent[0]["system"] == SYSTEM
    assert sent[0]["messages"] == [{"role": "user", "content": PROMPT}]
    await client.aclose()


async def test_anthropic_declares_api_version() -> None:
    """Версия API предъявляется заголовком: без него запрос отвергается."""
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("anthropic-version"))
        return httpx.Response(200, json={"content": [{"type": "text", "text": "ок"}]})

    client = _anthropic(handler)
    await client.complete(SYSTEM, PROMPT)

    assert seen == ["2023-06-01"]
    await client.aclose()


async def test_anthropic_ignores_non_text_blocks() -> None:
    """Нетекстовые блоки ответа пропускаются, а не ломают разбор."""
    client = _anthropic(
        lambda _: httpx.Response(
            200,
            json={
                "content": [
                    {"type": "thinking", "thinking": "рассуждение"},
                    {"type": "text", "text": "ответ"},
                ]
            },
        )
    )

    assert await client.complete(SYSTEM, PROMPT) == "ответ"
    await client.aclose()


async def test_openai_returns_text() -> None:
    """У совместимого поставщика текст лежит в choices."""
    client = _openai(_chats("Проверьте кабель"))

    assert await client.complete(SYSTEM, PROMPT) == "Проверьте кабель"
    await client.aclose()


async def test_openai_sends_system_as_a_separate_message() -> None:
    """Указания уходят сообщением роли system, данные — ролью user."""
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"role": "assistant", "content": "ок"}}]}
        )

    client = _openai(handler)
    await client.complete(SYSTEM, PROMPT)

    assert sent[0]["messages"][0] == {"role": "system", "content": SYSTEM}
    assert sent[0]["messages"][1]["role"] == "user"
    await client.aclose()


@pytest.mark.parametrize("build", ["anthropic", "openai"])
async def test_text_is_redacted_before_sending(build: str) -> None:
    """Данные обезличиваются до отправки — у обоих поставщиков.

    После — поздно: текст уже у модели. Правило одно на все внешние модели;
    второе означало бы разрешение однажды забыть про одно из них.
    """
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json=(
                {"content": [{"type": "text", "text": "ок"}]}
                if build == "anthropic"
                else {"choices": [{"message": {"content": "ок"}}]}
            ),
        )

    client = _anthropic(handler) if build == "anthropic" else _openai(handler)
    await client.complete(SYSTEM, "Пишите на ivanov@example.com")

    body = json.dumps(sent[0], ensure_ascii=False)
    assert "ivanov@example.com" not in body
    assert "[email]" in body
    await client.aclose()


async def test_redaction_can_be_disabled_for_local_model() -> None:
    """Обезличивание отключается для модели в своём контуре."""
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ок"}}]})

    client = _openai(handler, LLM_SKIP_REDACTION=True)
    await client.complete(SYSTEM, "ivanov@example.com")

    assert sent[0]["messages"][1]["content"] == "ivanov@example.com"
    await client.aclose()


# --- Отказы -------------------------------------------------------------------------- #


@pytest.mark.parametrize("code", [401, 403])
async def test_access_failures_are_permanent(code: int) -> None:
    """Отказ в доступе повторять бессмысленно."""
    client = _anthropic(lambda _: httpx.Response(code, json={}))

    with pytest.raises(PermanentLlmError):
        await client.complete(SYSTEM, PROMPT)
    await client.aclose()


@pytest.mark.parametrize("code", [429, 500, 503])
async def test_temporary_failures_are_retriable(code: int) -> None:
    """Лимит частоты и отказ поставщика повторимы."""
    client = _anthropic(lambda _: httpx.Response(code, json={}))

    with pytest.raises(LlmError) as failure:
        await client.complete(SYSTEM, PROMPT)
    assert not isinstance(failure.value, PermanentLlmError)
    await client.aclose()


async def test_empty_answer_is_an_error() -> None:
    """Пустой ответ — отказ, а не пустой черновик.

    Пустое поле ввода сотрудник счёл бы неисправностью интерфейса.
    """
    client = _anthropic(lambda _: httpx.Response(200, json={"content": []}))

    with pytest.raises(LlmError):
        await client.complete(SYSTEM, PROMPT)
    await client.aclose()


async def test_network_failure_hides_the_address() -> None:
    """Сетевой отказ не выносит наружу адрес поставщика: в нём бывает ключ."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("соединение с api.anthropic.com отклонено")

    client = _anthropic(handler)

    with pytest.raises(LlmError) as failure:
        await client.complete(SYSTEM, PROMPT)
    assert "api.anthropic.com" not in str(failure.value)
    await client.aclose()


def test_broken_proxy_does_not_leak_credentials() -> None:
    """Неразобранный адрес прокси не попадает в текст ошибки.

    В адресе прокси стоят учётные данные, а исходное исключение httpx печатает
    его целиком.
    """
    settings = _settings(
        LLM_PROVIDER="anthropic",
        LLM_API_KEY=SecretStr("sk-test"),
        LLM_PROXY_URL=SecretStr("не-адрес://user:pass@host"),
    )

    with pytest.raises(PermanentLlmError) as failure:
        AnthropicClient(settings)
    assert "pass" not in str(failure.value)
