"""Клиент поставщика эмбеддингов (M14).

Говорит по OpenAI-совместимому ``/v1/embeddings``. Тот же протокол понимают
Ollama, LocalAI и llama.cpp, поэтому «работать полностью локально» — вопрос
адреса в настройке, а не отдельной реализации и не модели внутри процесса.

Различие «повторим — не повторим» такое же, как у остальных интеграций: без
него система либо шесть раз стучится в модель, которой не существует, либо
сдаётся после первого разрыва соединения.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

import httpx
from loguru import logger

from app.domain.redaction import redact

if TYPE_CHECKING:
    from app.core.config import Settings

from collections.abc import Sequence  # noqa: TC003 — нужен протоколу в рантайме

__all__ = [
    "Embedder",
    "EmbeddingClient",
    "EmbeddingError",
    "PermanentEmbeddingError",
    "close_embedding_client",
    "get_embedding_client",
]


class EmbeddingError(Exception):
    """Не удалось получить векторы, но попытку имеет смысл повторить."""


class PermanentEmbeddingError(EmbeddingError):
    """Векторы получить нельзя; повторять не следует.

    Неверный ключ, несуществующая модель, ответ другой размерности. Повторы
    здесь только откладывают момент, когда станет ясно, что настройку надо
    менять.
    """


class Embedder(Protocol):
    """Способность превратить тексты в векторы.

    Сервисы зависят от неё, а не от конкретного клиента: так поиск проверяется
    без сети и без поставщика, а подменить модель можно, не трогая вызывающих.
    """

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Вернуть по вектору на каждый текст, в том же порядке."""
        ...


# Ограничение на длину одного текста. Модели принимают несколько тысяч токенов;
# отправлять статью целиком незачем — смысл задаёт начало, а хвост лишь
# размывает вектор.
MAX_INPUT_CHARS = 4000


class EmbeddingClient:
    """Обращения к поставщику эмбеддингов."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        if not settings.EMBEDDING_BASE_URL:
            raise PermanentEmbeddingError("EMBEDDING_BASE_URL не задан")

        self._model = settings.EMBEDDING_MODEL
        self._dimensions = settings.EMBEDDING_DIMENSIONS
        self._redact = not settings.EMBEDDING_SKIP_REDACTION

        key = settings.EMBEDDING_API_KEY
        headers = {"Authorization": f"Bearer {key.get_secret_value()}"} if key else {}
        self._client = client or httpx.AsyncClient(
            base_url=settings.EMBEDDING_BASE_URL.rstrip("/"),
            timeout=settings.EMBEDDING_TIMEOUT_SECONDS,
            headers=headers,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрыть клиент."""
        await self._client.aclose()

    @property
    def dimensions(self) -> int:
        """Ожидаемая размерность вектора."""
        return self._dimensions

    def _prepare(self, text: str) -> str:
        """Подготовить текст к отправке.

        Обезличивание идёт до отправки, а не после: после — поздно.
        """
        trimmed = " ".join(text.split())[:MAX_INPUT_CHARS]
        return redact(trimmed) if self._redact else trimmed

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Получить векторы для набора текстов.

        Возвращает столько же векторов, сколько пришло текстов, и в том же
        порядке: вызывающий сопоставляет их с записями по позиции, и
        расхождение здесь означало бы вектор, приписанный чужой статье.
        """
        if not texts:
            return []

        payload: dict[str, Any] = {
            "model": self._model,
            "input": [self._prepare(text) for text in texts],
        }
        # Поставщики, умеющие усечение (OpenAI text-embedding-3), отдадут
        # вектор нужной длины; остальные это поле игнорируют, и размерность
        # проверяется ниже.
        payload["dimensions"] = self._dimensions

        document = await self._request(payload)
        vectors = self._vectors(document)

        if len(vectors) != len(texts):
            raise EmbeddingError(f"Запрошено векторов: {len(texts)}, получено: {len(vectors)}")
        return vectors

    async def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Выполнить запрос, переведя отказ в наши исключения."""
        try:
            response = await self._client.post("/v1/embeddings", json=payload)
        except httpx.HTTPError as exc:
            # Только тип: в тексте исключения адрес поставщика, а в нём бывает
            # и ключ, если его прописали в строке подключения.
            raise EmbeddingError(f"Поставщик недоступен: {type(exc).__name__}") from exc

        self._check(response)
        try:
            document = response.json()
        except ValueError as exc:
            raise EmbeddingError("Поставщик вернул не JSON") from exc
        if not isinstance(document, dict):
            raise EmbeddingError("Поставщик вернул неожиданный документ")
        return document

    @staticmethod
    def _check(response: httpx.Response) -> None:
        """Разобрать код ответа."""
        code = response.status_code
        if code < httpx.codes.BAD_REQUEST:
            return

        if code == httpx.codes.TOO_MANY_REQUESTS:
            raise EmbeddingError("Лимит обращений к поставщику исчерпан")
        if code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise EmbeddingError(f"Поставщик ответил {code}")
        if code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            raise PermanentEmbeddingError("Поставщик отказал в доступе: проверьте ключ")
        raise PermanentEmbeddingError(f"Поставщик отверг запрос: {code}")

    def _vectors(self, document: dict[str, Any]) -> list[list[float]]:
        """Достать векторы из ответа и проверить их размерность.

        Несовпадение размерности — постоянный отказ: модель сменили, и писать
        такой вектор в колонку другой ширины нельзя. Молчаливое усечение или
        дополнение нулями превратило бы поиск в выдачу случайных статей.
        """
        data = document.get("data")
        if not isinstance(data, list):
            raise EmbeddingError("В ответе поставщика нет поля data")

        vectors: list[list[float]] = []
        for item in data:
            vector = (item or {}).get("embedding") if isinstance(item, dict) else None
            if not isinstance(vector, list):
                raise EmbeddingError("В ответе поставщика нет вектора")
            if len(vector) != self._dimensions:
                raise PermanentEmbeddingError(
                    f"Размерность вектора {len(vector)} не совпадает с ожидаемой "
                    f"{self._dimensions}: смените EMBEDDING_DIMENSIONS и пересчитайте векторы"
                )
            vectors.append([float(value) for value in vector])
        return vectors

    async def check(self) -> int:
        """Убедиться, что поставщик отвечает, и вернуть размерность.

        Обращение с одним коротким текстом: проверять настройку на настоящем
        запросе дешевле, чем выяснять её правильность по пустому поиску.
        """
        vectors = await self.embed(["проверка соединения"])
        logger.info("Эмбеддинги: поставщик отвечает, размерность {size}", size=len(vectors[0]))
        return len(vectors[0])


class _Provider:
    """Держатель общего клиента.

    Один на процесс: соединение к поставщику переиспользуется между запросами,
    а клиент на запрос устанавливал бы TLS-сессию заново на каждое нажатие
    клавиши в поле подсказок.
    """

    def __init__(self) -> None:
        self._client: EmbeddingClient | None = None

    def get(self, settings: Settings) -> EmbeddingClient | None:
        """Вернуть клиент либо ``None``, если поставщик не настроен.

        ``None`` — не ошибка: векторный поиск выключен, полнотекстовый
        работает, и подсказки продолжают появляться.
        """
        if not settings.embeddings_enabled:
            return None
        if self._client is None:
            self._client = EmbeddingClient(settings)
        return self._client

    async def aclose(self) -> None:
        """Закрыть соединение."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None


_provider = _Provider()


def get_embedding_client() -> EmbeddingClient | None:
    """Вернуть общий клиент эмбеддингов процесса."""
    from app.core.config import settings  # noqa: PLC0415 — импорт по требованию

    return _provider.get(settings)


async def close_embedding_client() -> None:
    """Закрыть общий клиент. Нужна воркеру при остановке."""
    await _provider.aclose()
