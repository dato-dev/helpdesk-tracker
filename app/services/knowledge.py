"""База знаний: статьи, версии, поиск (M14).

Правка статьи всегда порождает версию. Это не «на всякий случай»: ответ в базе
знаний бывает испорчен неудачной правкой, и восстанавливать его по памяти —
дороже, чем хранить снимки.

Номер версии участвует в сохранении как признак свежести: редактор присылает
тот, который видел, и расхождение означает, что статью успели изменить. Без
этого двое, открывшие статью одновременно, молча затирали бы работу друг друга.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from app.core.clock import utcnow
from app.core.deps import STAFF_ROLES
from app.core.errors import ConflictError, NotFoundError, RuleViolationError
from app.db.models import KnowledgeArticle
from app.domain.knowledge import (
    ArticleState,
    Visibility,
    content_hash,
    fuse,
    is_readable,
    slugify,
)
from app.integrations.embeddings import EmbeddingError
from app.repositories import knowledge as repo

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.deps import CurrentUser
    from app.db.models import KnowledgeVersion
    from app.integrations.embeddings import Embedder
    from app.schemas.knowledge import ArticleCreate, ArticleUpdate

# Сколько суффиксов перебрать, подбирая свободный адрес. Больше десяти статей с
# одним заголовком — повод задуматься редактору, а не системе.
_SLUG_ATTEMPTS = 10


def _is_staff(user: CurrentUser) -> bool:
    """Сотрудник ли читатель."""
    return bool(user.roles & STAFF_ROLES)


async def _free_slug(db: AsyncSession, title: str, *, excluding: int | None = None) -> str:
    """Подобрать свободный адрес для заголовка.

    Заголовок из одних знаков препинания даёт пустой адрес — тогда за основу
    берётся слово «статья»: адрес обязан быть, и пустым он быть не может.
    """
    base = slugify(title) or "statya"
    for attempt in range(_SLUG_ATTEMPTS):
        candidate = base if attempt == 0 else f"{base}-{attempt + 1}"
        if not await repo.slug_taken(db, candidate, excluding=excluding):
            return candidate
    raise ConflictError("Не удалось подобрать свободный адрес: измените заголовок")


async def _check_category(db: AsyncSession, category_id: int | None) -> None:
    """Убедиться, что категория существует."""
    if category_id is not None and not await repo.category_exists(db, category_id):
        raise RuleViolationError("Указана несуществующая категория")


async def visible(db: AsyncSession, article_id: int, user: CurrentUser) -> KnowledgeArticle:
    """Найти статью, доступную читателю.

    Недоступная отвечает «не найдена», а не «нет прав»: 403 на внутреннюю
    статью подтвердил бы её существование и позволил бы перебором выяснить, о
    чём пишет поддержка.
    """
    article = await repo.get(db, article_id)
    if article is None or not is_readable(
        article.state, article.visibility, is_staff=_is_staff(user)
    ):
        raise NotFoundError("Статья не найдена")
    return article


async def by_slug(db: AsyncSession, slug: str, user: CurrentUser) -> KnowledgeArticle:
    """Найти статью по адресу с теми же правилами видимости."""
    article = await repo.by_slug(db, slug)
    if article is None or not is_readable(
        article.state, article.visibility, is_staff=_is_staff(user)
    ):
        raise NotFoundError("Статья не найдена")
    return article


async def create(db: AsyncSession, payload: ArticleCreate, user: CurrentUser) -> KnowledgeArticle:
    """Завести статью.

    Создаётся черновиком, если не сказано иное: опубликовать написанное
    наполовину проще, чем отозвать опубликованное.
    """
    await _check_category(db, payload.category_id)

    state = payload.state or ArticleState.DRAFT
    article = KnowledgeArticle(
        slug=payload.slug or await _free_slug(db, payload.title),
        title=payload.title,
        body=payload.body,
        category_id=payload.category_id,
        visibility=payload.visibility or Visibility.PUBLIC,
        state=state,
        version=1,
        author_id=user.id,
        published_at=utcnow() if state is ArticleState.PUBLISHED else None,
    )
    await repo.add(db, article)
    await repo.add_version(
        db,
        article_id=article.id,
        version=1,
        title=article.title,
        body=article.body,
        author_id=user.id,
    )
    await db.commit()

    logger.info("База знаний: заведена статья {slug}", slug=article.slug)
    return article


async def update(
    db: AsyncSession, article_id: int, payload: ArticleUpdate, user: CurrentUser
) -> KnowledgeArticle:
    """Изменить статью, записав новую версию.

    Снимок сохраняется только при изменении содержимого: смена видимости или
    категории текста не меняет, и плодить одинаковые версии незачем.
    """
    article = await repo.get(db, article_id)
    if article is None:
        raise NotFoundError("Статья не найдена")

    if payload.version is not None and payload.version != article.version:
        raise ConflictError(
            f"Статью изменили: у вас версия {payload.version}, актуальна {article.version}"
        )

    await _check_category(db, payload.category_id)

    fields = payload.model_dump(exclude_unset=True, exclude={"version"})
    content_changed = any(
        name in fields and fields[name] is not None and fields[name] != getattr(article, name)
        for name in ("title", "body")
    )

    for name, value in fields.items():
        if value is not None:
            setattr(article, name, value)

    if article.state is ArticleState.PUBLISHED and article.published_at is None:
        article.published_at = utcnow()

    if content_changed:
        article.version += 1
        await repo.add_version(
            db,
            article_id=article.id,
            version=article.version,
            title=article.title,
            body=article.body,
            author_id=user.id,
        )

    await db.commit()
    return article


async def restore(
    db: AsyncSession, article_id: int, number: int, user: CurrentUser
) -> KnowledgeArticle:
    """Вернуть текст статьи к прежней версии.

    Прежняя версия не «откатывается», а копируется в новую: история
    append-only, и стереть промежуточную правку нельзя даже так.
    """
    article = await repo.get(db, article_id)
    if article is None:
        raise NotFoundError("Статья не найдена")

    snapshot = await repo.version(db, article_id, number)
    if snapshot is None:
        raise NotFoundError("Версия не найдена")

    article.title = snapshot.title
    article.body = snapshot.body
    article.version += 1
    await repo.add_version(
        db,
        article_id=article.id,
        version=article.version,
        title=article.title,
        body=article.body,
        author_id=user.id,
    )
    await db.commit()

    logger.info(
        "База знаний: статья {slug} возвращена к версии {number}",
        slug=article.slug,
        number=number,
    )
    return article


async def history(db: AsyncSession, article_id: int, user: CurrentUser) -> list[KnowledgeVersion]:
    """История правок статьи.

    Доступна только сотрудникам: заявителю важен ответ, а не то, сколько раз
    его переписывали.
    """
    await visible(db, article_id, user)
    return await repo.versions(db, article_id)


async def delete(db: AsyncSession, article_id: int) -> None:
    """Удалить статью вместе с историей."""
    article = await repo.get(db, article_id)
    if article is None:
        raise NotFoundError("Статья не найдена")
    await db.delete(article)
    await db.commit()


async def listing(
    db: AsyncSession,
    *,
    limit: int,
    offset: int,
    user: CurrentUser,
    category_id: int | None = None,
) -> tuple[list[KnowledgeArticle], int]:
    """Страница статей, доступных читателю."""
    return await repo.paginate(
        db,
        limit=limit,
        offset=offset,
        is_staff=_is_staff(user),
        category_id=category_id,
    )


async def search(
    db: AsyncSession, query: str, user: CurrentUser, *, limit: int = repo.SEARCH_LIMIT
) -> list[KnowledgeArticle]:
    """Найти статьи по тексту запроса.

    Пустой запрос не идёт в базу: ``websearch_to_tsquery`` вернёт на него
    пустое условие, которое не совпадёт ни с чем, — но сходить за этим в СУБД
    всё равно придётся.
    """
    cleaned = query.strip()
    if not cleaned:
        return []
    return await repo.search(db, cleaned, is_staff=_is_staff(user), limit=limit)


async def hybrid_search(
    db: AsyncSession,
    query: str,
    user: CurrentUser,
    *,
    embedder: Embedder | None,
    limit: int = repo.SEARCH_LIMIT,
) -> list[KnowledgeArticle]:
    """Найти статьи полнотекстовым и векторным поиском, сведя результаты.

    Без настроенного поставщика остаётся полнотекстовый: отказ внешней модели
    не должен выключать функцию, которая и без неё работает.

    Отказ поставщика в рантайме тоже не выключает поиск — он записывается в
    журнал и выдача остаётся лексической. Иначе недоступность чужого сервиса
    превращалась бы в пустую страницу у пользователя.
    """
    cleaned = query.strip()
    if not cleaned:
        return []

    staff = _is_staff(user)
    # Оба поиска берут запас: слияние переставляет результаты, и обрезать до
    # предела надо после него, а не до.
    depth = limit * 2

    lexical = await repo.search(db, cleaned, is_staff=staff, limit=depth)
    if embedder is None:
        return lexical[:limit]

    try:
        vectors = await embedder.embed([cleaned])
    except EmbeddingError as exc:
        logger.warning("Векторный поиск пропущен: {reason}", reason=exc)
        return lexical[:limit]

    semantic = await repo.search_by_vector(db, vectors[0], is_staff=staff, limit=depth)

    order = fuse([item.id for item in lexical], [item.id for item in semantic])
    found = {item.id: item for item in (*lexical, *semantic)}
    return [found[key] for key in order[:limit] if key in found]


async def embed_pending(db: AsyncSession, embedder: Embedder, *, batch_size: int) -> int:
    """Посчитать векторы статьям, у которых их нет или они устарели.

    Считает фоновый воркер, а не обработчик запроса: это обращение к чужой
    модели по сети, и статья не должна сохраняться дольше, чем отвечает
    поставщик.

    Возвращает число обработанных статей. Ненулевое означает, что работа не
    кончилась и следующий проход можно начать сразу.
    """
    pending = await repo.without_embedding(db, batch_size)
    if not pending:
        return 0

    vectors = await embedder.embed([f"{item.title}\n\n{item.body}" for item in pending])

    now = utcnow()
    for article, vector in zip(pending, vectors, strict=True):
        article.embedding = vector
        article.embedded_hash = content_hash(article.title, article.body)
        article.embedded_at = now
    await db.commit()

    logger.info("Эмбеддинги: посчитано векторов статей — {count}", count=len(pending))
    return len(pending)
