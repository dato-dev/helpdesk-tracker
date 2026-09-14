"""Векторный и гибридный поиск (M14).

Векторы здесь задаются вручную, а не считаются моделью: проверяется хранение,
индекс и слияние, а не качество эмбеддингов. Качество — вопрос выбора модели и
измеряется на корпусе, а не тестом.

Модель заменена поддельной ровно в одном месте — там, где запрос превращается в
вектор. Всё остальное настоящее: расширение, колонка, индекс HNSW, косинусное
расстояние.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text

from app.core.deps import ROLE_AGENT, ROLE_USER, CurrentUser
from app.db.models import EMBEDDING_DIMENSIONS
from app.domain.knowledge import Visibility
from app.repositories import knowledge as repo
from app.services import knowledge as service
from tests import factories

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration


def _vector(*leading: float) -> list[float]:
    """Вектор нужной размерности с заданным началом.

    Хвост нулевой: различать векторы достаточно первых координат, а писать
    тысячу чисел в тест незачем.
    """
    return [*leading, *([0.0] * (EMBEDDING_DIMENSIONS - len(leading)))]


class FakeEmbedder:
    """Модель, отвечающая заранее заданным вектором."""

    def __init__(self, vector: list[float], *, fails: Exception | None = None) -> None:
        self._vector = vector
        self._fails = fails
        self.calls = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        if self._fails is not None:
            raise self._fails
        return [self._vector for _ in texts]


def _user(*, staff: bool) -> CurrentUser:
    """Актор с нужной ролью."""
    from uuid import uuid4  # noqa: PLC0415

    return CurrentUser(
        id=uuid4(),
        email="reader@example.com",
        full_name="Читатель",
        roles=frozenset({ROLE_AGENT if staff else ROLE_USER}),
        session_id="",
        token_id="",
        token_expires_at=0.0,
    )


async def _with_vectors(db: AsyncSession) -> None:
    """Три статьи с заданными векторами."""
    printer = await factories.create_article(
        db, title="Настройка принтера", body="Как добавить сетевой принтер."
    )
    password = await factories.create_article(
        db, title="Сброс пароля", body="Как восстановить доступ."
    )
    vpn = await factories.create_article(
        db, title="Подключение к VPN", body="Как настроить доступ к внутренним ресурсам."
    )

    printer.embedding = _vector(1.0, 0.0, 0.0)
    password.embedding = _vector(0.0, 1.0, 0.0)
    vpn.embedding = _vector(0.0, 0.0, 1.0)
    await db.flush()


# --- Хранение и расстояние -------------------------------------------------------- #


async def test_extension_and_column_present(pg_session: AsyncSession) -> None:
    """Расширение установлено, а колонка имеет объявленную размерность.

    Без расширения миграция не пройдёт вовсе; несовпадение размерности
    обнаружилось бы только при записи первого вектора.
    """
    installed = await pg_session.scalar(
        text("select count(*) from pg_extension where extname = 'vector'")
    )
    assert installed == 1

    dimensions = await pg_session.scalar(
        text(
            "select atttypmod from pg_attribute "
            "where attrelid = 'kb_articles'::regclass and attname = 'embedding'"
        )
    )
    assert dimensions == EMBEDDING_DIMENSIONS


async def test_nearest_vector_wins(pg_session: AsyncSession) -> None:
    """Ближайший по косинусному расстоянию идёт первым."""
    await _with_vectors(pg_session)

    found = await repo.search_by_vector(pg_session, _vector(0.9, 0.1, 0.0), is_staff=True)

    assert found[0].title == "Настройка принтера"


async def test_articles_without_vector_skipped(pg_session: AsyncSession) -> None:
    """Статья без вектора в смысловую выдачу не попадает.

    Ей нечем меряться: NULL в сравнении дал бы NULL, и строка выпала бы и так,
    — но без явного условия PostgreSQL не воспользуется индексом.
    """
    await _with_vectors(pg_session)
    await factories.create_article(pg_session, title="Ещё не посчитана")
    await pg_session.flush()

    found = await repo.search_by_vector(pg_session, _vector(1.0), is_staff=True)

    assert "Ещё не посчитана" not in [item.title for item in found]


async def test_vector_search_uses_the_index(pg_session: AsyncSession) -> None:
    """Смысловой поиск идёт по индексу HNSW, а не перебором.

    На трёх строках планировщик выберет просмотр, поэтому он отключён явно:
    проверяется применимость индекса, а не его решение.
    """
    await _with_vectors(pg_session)
    await pg_session.execute(text("SET LOCAL enable_seqscan = off"))

    literal = "[" + ",".join(["0"] * EMBEDDING_DIMENSIONS) + "]"
    plan = await pg_session.execute(
        text(
            "EXPLAIN SELECT id FROM kb_articles WHERE embedding IS NOT NULL "
            "ORDER BY embedding <=> CAST(:probe AS vector) LIMIT 5"
        ),
        {"probe": literal},
    )
    assert "ix_kb_articles_embedding" in "\n".join(row[0] for row in plan)


async def test_internal_hidden_from_requester(pg_session: AsyncSession) -> None:
    """Правила видимости действуют и в смысловом поиске.

    Иначе внутренняя статья, недоступная по прямой ссылке, приходила бы
    подсказкой.
    """
    article = await factories.create_article(
        pg_session, title="Внутренняя про принтер", visibility=Visibility.INTERNAL
    )
    article.embedding = _vector(1.0)
    await pg_session.flush()

    assert await repo.search_by_vector(pg_session, _vector(1.0), is_staff=False) == []
    assert len(await repo.search_by_vector(pg_session, _vector(1.0), is_staff=True)) == 1


# --- Гибридный поиск --------------------------------------------------------------- #


async def test_hybrid_finds_what_words_miss(pg_session: AsyncSession) -> None:
    """Смысловой поиск находит то, что не находит лексический.

    Ради этого гибрид и заведён: «печатает» и «принтера» не имеют общей
    основы для Snowball, а векторы их сближают.
    """
    await _with_vectors(pg_session)
    embedder = FakeEmbedder(_vector(1.0, 0.0, 0.0))

    lexical = await repo.search(pg_session, "печатает", is_staff=True)
    hybrid = await service.hybrid_search(
        pg_session, "печатает", _user(staff=True), embedder=embedder
    )

    assert lexical == []
    assert hybrid[0].title == "Настройка принтера"


async def test_hybrid_prefers_what_both_found(pg_session: AsyncSession) -> None:
    """Найденное обоими поисками поднимается наверх."""
    await _with_vectors(pg_session)
    embedder = FakeEmbedder(_vector(0.0, 1.0, 0.0))

    found = await service.hybrid_search(pg_session, "пароля", _user(staff=True), embedder=embedder)

    assert found[0].title == "Сброс пароля"


async def test_search_works_without_provider(pg_session: AsyncSession) -> None:
    """Без настроенного поставщика остаётся полнотекстовый поиск.

    Отказ от функции, которая работает и без внешней модели, был бы хуже
    отсутствия самой модели.
    """
    await _with_vectors(pg_session)

    found = await service.hybrid_search(pg_session, "принтера", _user(staff=True), embedder=None)

    assert [item.title for item in found] == ["Настройка принтера"]


async def test_provider_failure_degrades_to_lexical(pg_session: AsyncSession) -> None:
    """Отказ поставщика в рантайме не выключает поиск.

    Недоступность чужого сервиса не должна превращаться в пустую страницу.
    """
    from app.integrations.embeddings import EmbeddingError  # noqa: PLC0415

    await _with_vectors(pg_session)
    embedder = FakeEmbedder(_vector(1.0), fails=EmbeddingError("поставщик недоступен"))

    found = await service.hybrid_search(
        pg_session, "принтера", _user(staff=True), embedder=embedder
    )

    assert [item.title for item in found] == ["Настройка принтера"]


async def test_empty_query_does_not_call_the_model(pg_session: AsyncSession) -> None:
    """Пустой запрос не идёт ни в базу, ни в модель.

    Подсказка вызывается на каждое нажатие клавиши, в том числе когда поле
    только очистили.
    """
    embedder = FakeEmbedder(_vector(1.0))

    assert await service.hybrid_search(pg_session, "  ", _user(staff=True), embedder=embedder) == []
    assert embedder.calls == 0


# --- Расчёт векторов фоном ---------------------------------------------------------- #


async def test_pending_articles_get_vectors(pg_session: AsyncSession) -> None:
    """Воркер считает векторы статьям, у которых их нет."""
    await factories.create_article(pg_session, title="Без вектора")
    await pg_session.flush()
    embedder = FakeEmbedder(_vector(0.5))

    handled = await service.embed_pending(pg_session, embedder, batch_size=10)

    assert handled == 1
    pending = await repo.without_embedding(pg_session, 10)
    assert pending == []


async def test_edited_article_is_recomputed(pg_session: AsyncSession) -> None:
    """Правка статьи возвращает её в очередь на пересчёт.

    Вектор посчитан по прежнему тексту: оставить его значило бы искать по
    тому, чего в статье уже нет.
    """
    article = await factories.create_article(pg_session, title="Статья")
    await pg_session.flush()
    await service.embed_pending(pg_session, FakeEmbedder(_vector(0.5)), batch_size=10)

    article.body = "Совершенно другой текст"
    await pg_session.commit()

    assert [item.id for item in await repo.without_embedding(pg_session, 10)] == [article.id]


async def test_recomputed_article_settles(pg_session: AsyncSession) -> None:
    """После пересчёта статья из очереди уходит и не возвращается.

    Устаревание определяется отпечатком текста: сравнение отметок времени
    оставляло бы статью в очереди навсегда — запись самого вектора двигает
    ``updated_at``, — и воркер жёг бы лимит поставщика на одной записи.
    """
    await factories.create_article(pg_session, title="Статья")
    await pg_session.flush()
    embedder = FakeEmbedder(_vector(0.5))

    first = await service.embed_pending(pg_session, embedder, batch_size=10)
    second = await service.embed_pending(pg_session, embedder, batch_size=10)

    assert first == 1
    assert second == 0
