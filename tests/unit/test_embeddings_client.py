"""Клиент поставщика эмбеддингов (M14).

Поставщик заменён поддельным транспортом: проверяется не то, как считает
модель, а то, как мы понимаем её ответы — и, главное, что считаем поводом для
повтора, а что нет.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.integrations.embeddings import (
    EmbeddingClient,
    EmbeddingError,
    PermanentEmbeddingError,
)
from tests.conftest import VALID_DB_URL, VALID_SECRET

if TYPE_CHECKING:
    from collections.abc import Callable

# Минимум, который принимает настройка: меньше не бывает у настоящих моделей.
DIMENSIONS = 64


def _vector(seed: float = 0.1) -> list[float]:
    """Вектор нужной размерности."""
    return [seed] * DIMENSIONS


def _settings(**overrides: Any) -> Settings:
    """Настройки с включённым поставщиком."""
    return Settings(
        _env_file=None,
        DATABASE_URL=VALID_DB_URL,  # type: ignore[arg-type]
        JWT_SECRET=VALID_SECRET,  # type: ignore[arg-type]
        ENVIRONMENT="ci",
        EMBEDDING_BASE_URL="https://models.example.com",
        EMBEDDING_DIMENSIONS=DIMENSIONS,
        **overrides,
    )


def _client(
    handler: Callable[[httpx.Request], httpx.Response], **overrides: Any
) -> EmbeddingClient:
    """Клиент поверх поддельного транспорта."""
    transport = httpx.MockTransport(handler)
    return EmbeddingClient(
        _settings(**overrides),
        client=httpx.AsyncClient(transport=transport, base_url="https://models.example.com"),
    )


def _vectors(*rows: list[float]) -> Callable[[httpx.Request], httpx.Response]:
    """Обработчик, отвечающий заданными векторами."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": row} for row in rows]})

    return handler


ONE = _vector()


# --- Обычная работа ------------------------------------------------------------- #


async def test_vectors_returned_in_order() -> None:
    """Векторы возвращаются в порядке запрошенных текстов.

    Вызывающий сопоставляет их с записями по позиции: перепутанный порядок
    означал бы вектор, приписанный чужой статье, — и поиск, выдающий не то,
    молча.
    """
    first, second = _vector(1.0), _vector(0.5)
    client = _client(_vectors(first, second))

    assert await client.embed(["а", "б"]) == [first, second]
    await client.aclose()


async def test_empty_input_does_not_call_provider() -> None:
    """Пустой список не идёт в сеть."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("обращения к поставщику быть не должно")

    client = _client(handler)

    assert await client.embed([]) == []
    await client.aclose()


async def test_text_is_redacted_before_sending() -> None:
    """Текст обезличивается до отправки, а не после.

    После — поздно: он уже у поставщика.
    """
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"embedding": ONE}]})

    client = _client(handler)
    await client.embed(["Напишите на ivanov@example.com или +7 916 123-45-67"])

    payload = sent[0]["input"][0]
    assert "ivanov@example.com" not in payload
    assert "[email]" in payload
    assert "[phone]" in payload
    await client.aclose()


async def test_redaction_can_be_disabled() -> None:
    """Обезличивание отключается для модели в своём контуре."""
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"embedding": ONE}]})

    client = _client(handler, EMBEDDING_SKIP_REDACTION=True)
    await client.embed(["ivanov@example.com"])

    assert sent[0]["input"][0] == "ivanov@example.com"
    await client.aclose()


async def test_key_sent_as_bearer() -> None:
    """Ключ предъявляется заголовком, а не в адресе."""
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200, json={"data": [{"embedding": ONE}]})

    settings = _settings(EMBEDDING_API_KEY=SecretStr("sk-test"))
    client = EmbeddingClient(
        settings,
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://models.example.com",
            headers={"Authorization": "Bearer sk-test"},
        ),
    )
    await client.embed(["текст"])

    assert seen == ["Bearer sk-test"]
    await client.aclose()


# --- Отказы ---------------------------------------------------------------------- #


async def test_wrong_dimension_is_permanent() -> None:
    """Вектор другой размерности — постоянный отказ.

    Модель сменили. Молчаливое усечение или дополнение нулями превратило бы
    поиск в выдачу случайных статей, а повторы ничего не исправят.
    """
    client = _client(_vectors([0.1, 0.2]))  # размерность 2 вместо 64

    with pytest.raises(PermanentEmbeddingError, match="Размерность"):
        await client.embed(["текст"])
    await client.aclose()


@pytest.mark.parametrize("code", [401, 403])
async def test_access_failures_are_permanent(code: int) -> None:
    """Отказ в доступе повторять бессмысленно."""
    client = _client(lambda _: httpx.Response(code, json={}))

    with pytest.raises(PermanentEmbeddingError):
        await client.embed(["текст"])
    await client.aclose()


@pytest.mark.parametrize("code", [429, 500, 502, 503])
async def test_temporary_failures_are_retried(code: int) -> None:
    """Лимит частоты и отказ на стороне поставщика повторимы."""
    client = _client(lambda _: httpx.Response(code, json={}))

    with pytest.raises(EmbeddingError) as failure:
        await client.embed(["текст"])
    assert not isinstance(failure.value, PermanentEmbeddingError)
    await client.aclose()


async def test_count_mismatch_is_an_error() -> None:
    """Векторов пришло меньше, чем текстов, — отказ, а не частичный результат.

    Частичный привязал бы векторы не к тем записям.
    """
    client = _client(_vectors(ONE))

    with pytest.raises(EmbeddingError, match="получено"):
        await client.embed(["а", "б"])
    await client.aclose()


async def test_network_failure_hides_the_address() -> None:
    """Сетевой отказ не выносит наружу адрес поставщика.

    В строке подключения бывает и ключ.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("соединение с models.example.com отклонено")

    client = _client(handler)

    with pytest.raises(EmbeddingError) as failure:
        await client.embed(["текст"])
    assert "models.example.com" not in str(failure.value)
    await client.aclose()


async def test_unconfigured_provider_refuses_to_build() -> None:
    """Без адреса клиент не создаётся."""
    settings = Settings(
        _env_file=None,
        DATABASE_URL=VALID_DB_URL,  # type: ignore[arg-type]
        JWT_SECRET=VALID_SECRET,  # type: ignore[arg-type]
        ENVIRONMENT="ci",
    )

    with pytest.raises(PermanentEmbeddingError):
        EmbeddingClient(settings)


async def test_long_text_is_trimmed() -> None:
    """Длинный текст усекается до отправки.

    Смысл задаёт начало; хвост размывает вектор и тратит лимит поставщика.
    """
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"embedding": ONE}]})

    client = _client(handler)
    await client.embed(["слово " * 5000])

    from app.integrations.embeddings import MAX_INPUT_CHARS  # noqa: PLC0415

    assert len(sent[0]["input"][0]) <= MAX_INPUT_CHARS
    await client.aclose()
