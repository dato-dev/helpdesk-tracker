"""Доступ к данным базы знаний (M14).

Полнотекстовый поиск — единственное место, где запрос зависит от СУБД:
``to_tsvector`` есть только в PostgreSQL. Поэтому его тесты живут в
``tests/integration``, а не среди быстрых.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, literal_column, select
from sqlalchemy.dialects.postgresql import TSVECTOR

from app.db.models import KB_FTS_EXPRESSION, Category, KnowledgeArticle, KnowledgeVersion
from app.domain.knowledge import SEARCHABLE_STATES, ArticleState, Visibility

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession

# Сколько статей возвращает поиск по умолчанию. Подсказка под полем ввода
# показывает три-четыре; остальное — запас на слияние с векторным поиском.
SEARCH_LIMIT = 10


async def get(db: AsyncSession, article_id: int) -> KnowledgeArticle | None:
    """Найти статью по идентификатору."""
    return await db.get(KnowledgeArticle, article_id)


async def by_slug(db: AsyncSession, slug: str) -> KnowledgeArticle | None:
    """Найти статью по адресу."""
    rows = await db.execute(select(KnowledgeArticle).where(KnowledgeArticle.slug == slug))
    return rows.scalars().one_or_none()


async def slug_taken(db: AsyncSession, slug: str, *, excluding: int | None = None) -> bool:
    """Проверить, занят ли адрес.

    ``excluding`` нужен при переименовании: статья не конфликтует сама с собой.
    """
    statement = select(KnowledgeArticle.id).where(KnowledgeArticle.slug == slug)
    if excluding is not None:
        statement = statement.where(KnowledgeArticle.id != excluding)
    return (await db.execute(statement)).first() is not None


def _visible(
    statement: Select[tuple[KnowledgeArticle]], *, is_staff: bool
) -> Select[tuple[KnowledgeArticle]]:
    """Ограничить выборку тем, что доступно читателю.

    Условие накладывается запросом, а не фильтрацией в приложении: иначе
    постраничная выдача считала бы всего одно, а отдавала другое.
    """
    if is_staff:
        return statement
    return statement.where(
        KnowledgeArticle.state == ArticleState.PUBLISHED,
        KnowledgeArticle.visibility == Visibility.PUBLIC,
    )


async def paginate(
    db: AsyncSession,
    *,
    limit: int,
    offset: int,
    is_staff: bool,
    category_id: int | None = None,
) -> tuple[list[KnowledgeArticle], int]:
    """Вернуть страницу статей и их общее число."""
    statement = _visible(select(KnowledgeArticle), is_staff=is_staff)
    if category_id is not None:
        statement = statement.where(KnowledgeArticle.category_id == category_id)

    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = await db.execute(
        statement.order_by(KnowledgeArticle.updated_at.desc()).limit(limit).offset(offset)
    )
    return list(rows.scalars().all()), int(total or 0)


async def search(
    db: AsyncSession, query: str, *, is_staff: bool, limit: int = SEARCH_LIMIT
) -> list[KnowledgeArticle]:
    """Найти статьи полнотекстовым поиском.

    Запрос разбирается ``websearch_to_tsquery``, а не ``to_tsquery``: последний
    возбуждает ошибку на любом неожиданном символе, а строку сюда вводит
    человек. Кавычки, минус и «or» при этом работают как в поисковике.

    Выражение совпадает с индексным посимвольно — иначе PostgreSQL индекс не
    применит и уйдёт в последовательный просмотр, что заметно только под
    нагрузкой.
    """
    # literal_column с типом, а не text(): иначе выражение не знает про
    # оператор `@@` и не участвует в проверке типов.
    document = literal_column(f"({KB_FTS_EXPRESSION})", type_=TSVECTOR)
    tsquery = func.websearch_to_tsquery("russian", query)

    statement = (
        select(KnowledgeArticle)
        .where(document.bool_op("@@")(tsquery))
        .where(KnowledgeArticle.state.in_(SEARCHABLE_STATES))
        .order_by(func.ts_rank(document, tsquery).desc(), KnowledgeArticle.id)
        .limit(limit)
    )
    if not is_staff:
        statement = statement.where(KnowledgeArticle.visibility == Visibility.PUBLIC)

    rows = await db.execute(statement)
    return list(rows.scalars().all())


async def add(db: AsyncSession, article: KnowledgeArticle) -> KnowledgeArticle:
    """Сохранить статью."""
    db.add(article)
    await db.flush()
    return article


async def add_version(
    db: AsyncSession,
    *,
    article_id: int,
    version: int,
    title: str,
    body: str,
    author_id: UUID | None,
) -> None:
    """Записать снимок статьи в историю."""
    db.add(
        KnowledgeVersion(
            article_id=article_id,
            version=version,
            title=title,
            body=body,
            author_id=author_id,
        )
    )
    await db.flush()


async def versions(db: AsyncSession, article_id: int) -> list[KnowledgeVersion]:
    """История правок статьи, свежие первыми."""
    rows = await db.execute(
        select(KnowledgeVersion)
        .where(KnowledgeVersion.article_id == article_id)
        .order_by(KnowledgeVersion.version.desc())
    )
    return list(rows.scalars().all())


async def version(db: AsyncSession, article_id: int, number: int) -> KnowledgeVersion | None:
    """Один снимок статьи."""
    return await db.get(KnowledgeVersion, (article_id, number))


async def category_exists(db: AsyncSession, category_id: int) -> bool:
    """Проверить, что категория существует."""
    return await db.get(Category, category_id) is not None


async def search_by_vector(
    db: AsyncSession,
    embedding: Sequence[float],
    *,
    is_staff: bool,
    limit: int = SEARCH_LIMIT,
) -> list[KnowledgeArticle]:
    """Найти статьи, близкие по смыслу.

    Косинусное расстояние (``<=>``): тексты разной длины дают векторы разной
    нормы, и евклидово расстояние между ними меряло бы объём, а не смысл.

    Статьи без вектора отсекаются явно: NULL в сравнении даёт NULL, такая
    строка не попала бы в результат и так, — но без условия PostgreSQL не
    сможет воспользоваться индексом HNSW.
    """
    statement = (
        select(KnowledgeArticle)
        .where(KnowledgeArticle.embedding.isnot(None))
        .where(KnowledgeArticle.state.in_(SEARCHABLE_STATES))
        .order_by(KnowledgeArticle.embedding.cosine_distance(list(embedding)))
        .limit(limit)
    )
    if not is_staff:
        statement = statement.where(KnowledgeArticle.visibility == Visibility.PUBLIC)

    rows = await db.execute(statement)
    return list(rows.scalars().all())


async def by_ids(db: AsyncSession, ids: Sequence[int]) -> dict[int, KnowledgeArticle]:
    """Достать статьи по идентификаторам одним запросом.

    Нужна слиянию: оно работает с номерами, а показывать надо статьи, и
    запрашивать их по одной значило бы столько же обращений к базе, сколько
    результатов.
    """
    if not ids:
        return {}
    rows = await db.execute(select(KnowledgeArticle).where(KnowledgeArticle.id.in_(ids)))
    return {item.id: item for item in rows.scalars().all()}


async def without_embedding(db: AsyncSession, limit: int) -> list[KnowledgeArticle]:
    """Статьи, которым нужен вектор: его нет либо он посчитан по другому тексту.

    Устаревание определяется отпечатком, а не отметкой времени: запись самого
    вектора двигает ``updated_at``, и по времени статья вечно выглядела бы
    устаревшей — воркер пересчитывал бы её бесконечно, сжигая лимит
    поставщика.

    Отпечаток считается в базе, а не в приложении: иначе пришлось бы вычитать
    всю таблицу, чтобы узнать, какие строки нужны.
    """
    # Встроенный sha256 PostgreSQL, а не digest из pgcrypto: расширение ради
    # одной функции здесь не нужно. Он принимает bytea, отсюда convert_to.
    fresh = func.encode(
        func.sha256(
            func.convert_to(
                func.concat(KnowledgeArticle.title, "\n\n", KnowledgeArticle.body), "UTF8"
            )
        ),
        "hex",
    )
    rows = await db.execute(
        select(KnowledgeArticle)
        .where(
            (KnowledgeArticle.embedding.is_(None))
            | (KnowledgeArticle.embedded_hash.is_(None))
            | (KnowledgeArticle.embedded_hash != fresh)
        )
        .order_by(KnowledgeArticle.id)
        .limit(limit)
    )
    return list(rows.scalars().all())
