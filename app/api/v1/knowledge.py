"""База знаний: статьи и поиск по ним (M14).

Чтение доступно любому вошедшему — заявителю в том числе: в этом и смысл базы
знаний, ответ должен находиться до создания заявки. Видимость ограничивает не
эндпоинт, а запрос: заявитель видит только опубликованные публичные статьи.

Изменение — сотруднику поддержки: статья это ответ от имени службы, и писать
его вправе тот, кто за него отвечает.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Query, status

from app.core.deps import CurrentUserDep, DbDep, EmbeddingDep, PaginationDep, StaffDep
from app.domain.knowledge import snippet
from app.schemas.common import Page
from app.schemas.knowledge import (
    ArticleBrief,
    ArticleCreate,
    ArticleOut,
    ArticleUpdate,
    VersionOut,
)
from app.services import knowledge as service

if TYPE_CHECKING:
    from app.db.models import KnowledgeArticle

router = APIRouter()

# Сколько статей отдаёт поиск по умолчанию.
SEARCH_LIMIT = 10

# Сколько подсказок показывать, пока пользователь печатает. Больше пяти
# перестают читаться и начинают мешать полю ввода.
SUGGEST_LIMIT = 5


def _brief(article: KnowledgeArticle) -> ArticleBrief:
    """Собрать краткое представление статьи."""
    return ArticleBrief(
        id=article.id,
        slug=article.slug,
        title=article.title,
        category_id=article.category_id,
        visibility=article.visibility,
        state=article.state,
        snippet=snippet(article.body),
        updated_at=article.updated_at,
    )


@router.get(
    "/",
    response_model=Page[ArticleBrief],
    operation_id="listArticles",
    summary="Список статей",
)
async def list_articles(
    db: DbDep,
    page: PaginationDep,
    user: CurrentUserDep,
    category_id: int | None = None,
) -> Page[ArticleBrief]:
    """Вернуть страницу статей, доступных читателю."""
    items, total = await service.listing(
        db, limit=page.limit, offset=page.offset, user=user, category_id=category_id
    )
    return Page[ArticleBrief](
        items=[_brief(item) for item in items],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/search",
    response_model=list[ArticleBrief],
    operation_id="searchArticles",
    summary="Поиск по базе знаний",
)
async def search_articles(
    db: DbDep,
    user: CurrentUserDep,
    embedder: EmbeddingDep,
    q: Annotated[str, Query(max_length=200, description="Поисковый запрос")] = "",
    limit: Annotated[int, Query(ge=1, le=50)] = SEARCH_LIMIT,
) -> list[ArticleBrief]:
    """Найти статьи по тексту.

    Поиск гибридный: полнотекстовый с русской морфологией плюс смысловой, если
    настроен поставщик эмбеддингов. Результаты сводятся обратной суммой рангов.

    Синтаксис лексической части — как в поисковике: кавычки для точной фразы,
    минус для исключения. Смысловая часть синтаксиса не знает и работает с
    запросом как с текстом.
    """
    found = await service.hybrid_search(db, q, user, embedder=embedder, limit=limit)
    return [_brief(item) for item in found]


@router.get(
    "/suggest",
    response_model=list[ArticleBrief],
    operation_id="suggestArticles",
    summary="Подсказки к тексту заявки",
)
async def suggest_articles(
    db: DbDep,
    user: CurrentUserDep,
    embedder: EmbeddingDep,
    q: Annotated[str, Query(max_length=500, description="Тема или текст обращения")] = "",
) -> list[ArticleBrief]:
    """Подсказать статьи по тому, что пользователь уже написал.

    Отдельный эндпоинт, а не поиск с другим пределом: подсказка вызывается на
    каждое изменение поля и обязана оставаться дешёвой, а её предел — решение
    системы, а не клиента.
    """
    found = await service.hybrid_search(db, q, user, embedder=embedder, limit=SUGGEST_LIMIT)
    return [_brief(item) for item in found]


@router.get(
    "/{article_id}",
    response_model=ArticleOut,
    operation_id="getArticle",
    summary="Статья целиком",
)
async def get_article(article_id: int, db: DbDep, user: CurrentUserDep) -> ArticleOut:
    """Вернуть статью.

    Недоступная отвечает «не найдена», а не «нет прав»: иначе перебором можно
    выяснить, о чём пишет поддержка внутри.
    """
    return ArticleOut.model_validate(await service.visible(db, article_id, user))


@router.post(
    "/",
    response_model=ArticleOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createArticle",
    summary="Написать статью",
)
async def create_article(payload: ArticleCreate, db: DbDep, user: StaffDep) -> ArticleOut:
    """Завести статью. Без явного состояния — черновик."""
    return ArticleOut.model_validate(await service.create(db, payload, user))


@router.patch(
    "/{article_id}",
    response_model=ArticleOut,
    operation_id="updateArticle",
    summary="Изменить статью",
)
async def update_article(
    article_id: int, payload: ArticleUpdate, db: DbDep, user: StaffDep
) -> ArticleOut:
    """Изменить статью.

    Переданная версия сверяется с текущей: расхождение означает, что статью
    успели изменить, и сохранение отклоняется.
    """
    return ArticleOut.model_validate(await service.update(db, article_id, payload, user))


@router.delete(
    "/{article_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteArticle",
    summary="Удалить статью",
)
async def delete_article(article_id: int, db: DbDep, _: StaffDep) -> None:
    """Удалить статью вместе с историей правок."""
    await service.delete(db, article_id)


@router.get(
    "/{article_id}/versions",
    response_model=list[VersionOut],
    operation_id="listArticleVersions",
    summary="История правок",
)
async def list_versions(article_id: int, db: DbDep, user: StaffDep) -> list[VersionOut]:
    """Вернуть снимки статьи, свежие первыми."""
    return [
        VersionOut(
            version=item.version,
            title=item.title,
            body=item.body,
            author_id=str(item.author_id) if item.author_id else None,
            created_at=item.created_at,
        )
        for item in await service.history(db, article_id, user)
    ]


@router.post(
    "/{article_id}/versions/{number}/restore",
    response_model=ArticleOut,
    operation_id="restoreArticleVersion",
    summary="Вернуть прежнюю версию",
)
async def restore_version(article_id: int, number: int, db: DbDep, user: StaffDep) -> ArticleOut:
    """Скопировать прежнюю версию в новую.

    История append-only: прежний текст не «откатывается», а копируется вперёд,
    и промежуточная правка остаётся видна.
    """
    return ArticleOut.model_validate(await service.restore(db, article_id, number, user))
