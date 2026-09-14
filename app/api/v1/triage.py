"""Подсказки по заявке: дубликаты, разбор классификатором, помощь модели (M14).

Пути живут под ``/tickets``, но вынесены в свой модуль: это не работа с
заявкой, а подсказки о ней, и смешивать их с созданием и сменой статуса значит
складывать в один файл два разных повода для правок.

Всё, кроме поиска дубликатов, доступно только сотруднику: заявителю разбор
ничего не даёт — категорию и приоритет он всё равно не меняет, — а перечень
похожих закрытых заявок показал бы ему чужие обращения.

Черновик и сводку порождает внешняя модель, и оба остаются предложением: в
заявку они не попадают, пока сотрудник сам их не отправит
([ADR-0015](../../../docs/adr/0015-generative-assistance.md)).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter

from app.core.config import settings
from app.core.deps import (
    CompleterDep,
    CurrentUserDep,
    DbDep,
    EmbeddingDep,
    StaffDep,
    ValkeyDep,
)
from app.schemas.triage import (
    ClassSuggestion,
    GeneratedOut,
    SimilarTicket,
    TicketDraft,
    TriageOut,
)
from app.services import assistant as assistant_service
from app.services import triage as service

if TYPE_CHECKING:
    from app.domain.triage import Suggestion
    from app.services.assistant import Generated
    from app.services.triage import Similar, TriageResult

router = APIRouter()


def _similar(item: Similar) -> SimilarTicket:
    """Собрать краткое представление похожей заявки."""
    return SimilarTicket(
        id=item.ticket.id,
        subject=item.ticket.subject,
        status_id=item.ticket.status_id,
        category_id=item.ticket.category_id,
        created_at=item.ticket.created_at,
        distance=round(item.distance, 4),
    )


def _suggestion(value: Suggestion[int] | None) -> ClassSuggestion | None:
    """Перевести предложение классификатора в схему ответа."""
    if value is None:
        return None
    return ClassSuggestion(
        value=value.value,
        confidence=round(value.confidence, 4),
        support=value.support,
        total=value.total,
    )


def _triage(result: TriageResult) -> TriageOut:
    """Собрать ответ разбора вместе с основанием."""
    return TriageOut(
        category=_suggestion(result.category),
        priority=_suggestion(result.priority),
        neighbours=[_similar(item) for item in result.neighbours],
        assistant_available=settings.llm_enabled,
    )


@router.post(
    "/duplicates",
    response_model=list[SimilarTicket],
    operation_id="findDuplicateTickets",
    summary="Похожие открытые заявки по черновику",
)
async def find_duplicates(
    payload: TicketDraft,
    db: DbDep,
    user: CurrentUserDep,
    embedder: EmbeddingDep,
) -> list[SimilarTicket]:
    """Найти открытые заявки, похожие на то, что человек уже написал.

    Ищет среди заявок, которые спрашивающий и так вправе видеть: заявитель —
    среди своих, сотрудник — среди всех.

    Без настроенного поставщика эмбеддингов отвечает пустым списком, а не
    ошибкой: форма создания заявки обязана работать и без модели.
    """
    found = await service.duplicates_for_text(
        db, payload.subject, payload.body, user, embedder=embedder
    )
    return [_similar(item) for item in found]


@router.get(
    "/{ticket_id}/duplicates",
    response_model=list[SimilarTicket],
    operation_id="listTicketDuplicates",
    summary="Похожие открытые заявки",
)
async def list_duplicates(ticket_id: int, db: DbDep, user: CurrentUserDep) -> list[SimilarTicket]:
    """Найти открытые заявки, похожие на уже созданную.

    Заявка без посчитанного вектора отвечает пустым списком: вектор считается
    фоном, и первые секунды жизни заявки — обычное состояние, а не ошибка.
    """
    found = await service.duplicates_for_ticket(db, ticket_id, user)
    return [_similar(item) for item in found]


@router.get(
    "/{ticket_id}/triage",
    response_model=TriageOut,
    operation_id="getTicketTriage",
    summary="Разбор заявки классификатором",
)
async def get_triage(ticket_id: int, db: DbDep, user: StaffDep) -> TriageOut:
    """Предложить категорию и приоритет по похожим закрытым заявкам.

    Предложение всегда сопровождается списком заявок, по которым сделано:
    сотрудник принимает решение сам, и «система так считает» без основания ему
    для этого не хватит.
    """
    return _triage(await service.suggest(db, ticket_id, user))


def _generated(result: Generated) -> GeneratedOut:
    """Собрать ответ модели вместе с его основанием."""
    return GeneratedOut(
        text=result.text,
        model=result.model,
        based_on=[_similar(item) for item in result.based_on],
    )


@router.post(
    "/{ticket_id}/draft",
    response_model=GeneratedOut,
    operation_id="draftTicketReply",
    summary="Черновик ответа заявителю",
)
async def draft_reply(
    ticket_id: int,
    db: DbDep,
    valkey: ValkeyDep,
    user: StaffDep,
    completer: CompleterDep,
) -> GeneratedOut:
    """Составить черновик ответа по похожим решённым заявкам.

    POST, хотя ничего не создаёт: обращение к модели стоит денег и попадает в
    журнал заявки, а GET браузер вправе повторить сам — по ссылке в истории,
    предзагрузкой, кнопкой «обновить».

    Возвращается текст для поля ввода. Заявителю от системы не уходит ничего:
    отправляет ответ сотрудник, и отвечает за него он.
    """
    return _generated(
        await assistant_service.draft_reply(db, valkey, ticket_id, user, completer=completer)
    )


@router.post(
    "/{ticket_id}/summary",
    response_model=GeneratedOut,
    operation_id="summarizeTicket",
    summary="Сводка переписки",
)
async def summarize(
    ticket_id: int,
    db: DbDep,
    valkey: ValkeyDep,
    user: StaffDep,
    completer: CompleterDep,
) -> GeneratedOut:
    """Составить сводку переписки для сотрудника, принимающего заявку.

    Внутренние заметки в неё входят: сводку читает тот, кто и так вправе их
    видеть.
    """
    return _generated(
        await assistant_service.summarize(db, valkey, ticket_id, user, completer=completer)
    )
