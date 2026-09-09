"""Общие элементы схем: пагинация и описание проблемы."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

# Параметры постраничной выдачи. Верхняя граница не косметическая: без неё
# один запрос вытягивает таблицу целиком.
Limit = Annotated[int, Field(ge=1, le=200)]
Offset = Annotated[int, Field(ge=0)]

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class Page[T](BaseModel):
    """Страница результатов.

    ``total`` возвращается всегда: без него клиент не может показать
    навигацию и не знает, есть ли ещё данные. Раньше списочные эндпоинты
    отдавали голый массив, а часть из них — вообще всю таблицу (ARCH-08).
    """

    items: list[T]
    total: int = Field(description="Общее число записей, удовлетворяющих фильтру")
    limit: int
    offset: int


class ProblemDetail(BaseModel):
    """Ответ об ошибке в формате RFC 9457.

    Объявлена ради документации: FastAPI показывает её в OpenAPI как схему
    ответов с кодами 4xx и 5xx.
    """

    type: str
    title: str
    status: int
    detail: str
    instance: str
