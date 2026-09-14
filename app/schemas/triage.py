"""Схемы автотриажа и поиска дубликатов (M14)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class SimilarTicket(BaseModel):
    """Похожая заявка в ответе.

    Краткое представление, а не ``TicketOut``: подсказка показывает список из
    нескольких строк, и тащить в неё справочники, сроки и участников незачем.
    """

    id: int
    subject: str
    status_id: int
    category_id: int | None
    created_at: datetime
    # Косинусное расстояние: ноль — совпадение, единица — ничего общего.
    # Отдаётся как есть, без превращения в проценты: «похожесть 87%» выглядит
    # точнее, чем есть на самом деле.
    distance: float


class TicketDraft(BaseModel):
    """Текст ещё не созданной заявки — вход поиска дубликатов."""

    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=10_000)


class ClassSuggestion(BaseModel):
    """Предложение классификатора по одному полю.

    ``support`` и ``total`` показываются человеку вместе с уверенностью: «3 из
    5 похожих заявок» объясняет решение лучше, чем «0.62».
    """

    value: int
    confidence: float
    support: int
    total: int


class TriageOut(BaseModel):
    """Разбор заявки классификатором.

    Соседи возвращаются и тогда, когда уверенности не хватило: «архив не знает,
    но вот что нашлось» полезнее пустого ответа.
    """

    category: ClassSuggestion | None = None
    priority: ClassSuggestion | None = None
    neighbours: list[SimilarTicket] = Field(default_factory=list)
    # Настроена ли генеративная модель. Флаг живёт здесь, а не в отдельном
    # эндпоинте: карточка заявки и так спрашивает разбор, а кнопка, которая
    # всегда отвечает отказом, хуже отсутствующей.
    assistant_available: bool = False


class GeneratedOut(BaseModel):
    """Ответ генеративной модели (M14).

    ``text`` — черновик или сводка. Это предложение, а не решение: в заявку оно
    не попадает, пока сотрудник сам его не отправит.

    ``model`` возвращается вместе с текстом намеренно: по нему видно, чем
    порождён ответ, и он же записан в журнал заявки.
    """

    text: str
    model: str
    # Заявки, чьи решения видела модель. Пусты у сводки: она опирается на саму
    # заявку. У черновика сотрудник вправе их проверить — а проверить он может
    # только то, что ему назвали.
    based_on: list[SimilarTicket] = Field(default_factory=list)
