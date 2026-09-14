"""Схемы базы знаний (M14)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.domain.knowledge import ArticleState, Visibility

Slug = Annotated[
    str,
    StringConstraints(min_length=2, max_length=100, pattern=r"^[a-z0-9][a-z0-9-]*$"),
]
Title = Annotated[str, StringConstraints(min_length=3, max_length=255)]
Body = Annotated[str, StringConstraints(min_length=1)]


class ArticleCreate(BaseModel):
    """Новая статья."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "title": "Как подключить сетевой принтер",
                    "body": "1. Откройте «Параметры» → «Принтеры»…",
                    "visibility": "public",
                    "state": "draft",
                }
            ]
        }
    )

    title: Title
    body: Body
    category_id: int | None = None
    # Пусто — адрес соберётся из заголовка транслитерацией.
    slug: Slug | None = None
    visibility: Visibility | None = None
    # Пусто — черновик: опубликовать написанное наполовину проще, чем отозвать
    # опубликованное.
    state: ArticleState | None = None


class ArticleUpdate(BaseModel):
    """Изменение статьи.

    Отдельная схема, а не переиспользование ``ArticleCreate``: иначе правка
    названия позволяла бы заодно подменить автора и историю (SEC-11).
    """

    title: Title | None = None
    body: Body | None = None
    category_id: int | None = None
    slug: Slug | None = None
    visibility: Visibility | None = None
    state: ArticleState | None = None
    # Номер версии, которую редактор видел. Расхождение означает, что статью
    # успели изменить, и сохранение отклоняется — иначе двое, открывшие её
    # одновременно, молча затирали бы работу друг друга.
    version: int | None = Field(default=None, description="Версия, которую видел редактор")


class ArticleOut(BaseModel):
    """Статья целиком."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    slug: str
    title: str
    body: str
    category_id: int | None
    visibility: Visibility
    state: ArticleState
    version: int
    published_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ArticleBrief(BaseModel):
    """Статья в списке и в подсказке: без полного текста."""

    id: int
    slug: str
    title: str
    category_id: int | None
    visibility: Visibility
    state: ArticleState
    # Выдержка из начала текста: по одному заголовку не всегда понятно, та ли
    # это статья.
    snippet: str
    updated_at: datetime


class VersionOut(BaseModel):
    """Снимок статьи в истории."""

    model_config = ConfigDict(from_attributes=True)

    version: int
    title: str
    body: str
    author_id: str | None = None
    created_at: datetime
