"""Автотриаж заявок и поиск дубликатов (M14).

Классификатор — это архив: категория и приоритет предлагаются голосованием
ближайших по смыслу закрытых заявок. Обоснование выбора —
[ADR-0014](../../docs/adr/0014-triage-by-archive.md); правила голосования —
``domain.triage``, здесь только доступ к данным и применение решения.

Автоматическое решение применяется в одном-единственном случае: поле пустое и
уверенности хватило. Заполненную человеком категорию система не переписывает —
тот, кто её выбрал, знает о своей заявке больше, чем архив.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from app.core import metrics
from app.core.clock import utcnow
from app.core.config import settings
from app.domain import audit
from app.domain.knowledge import content_hash
from app.domain.triage import Neighbour, Quality, Suggestion, evaluate, vote
from app.repositories import tickets as tickets_repo
from app.repositories import triage as repo
from app.services import events
from app.services import tickets as tickets_service

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.core.deps import CurrentUser
    from app.db.models import Ticket
    from app.integrations.embeddings import Embedder

# Сколько закрытых заявок брать в оценку качества по умолчанию. Скользящий
# контроль стоит один запрос на заявку, и выборка ограничена осознанно:
# оценка — операция для человека за консолью, а не фоновая задача.
EVAL_SAMPLE = 500


@dataclass(frozen=True, slots=True)
class Similar:
    """Похожая заявка вместе с расстоянием до неё.

    Расстояние выносится наружу вместе с заявкой: сотруднику показывают не
    голый список, а «насколько похоже», и без этого числа сортировка выглядит
    произвольной.
    """

    ticket: Ticket
    distance: float


@dataclass(frozen=True, slots=True)
class TriageResult:
    """Предложение классификатора вместе с основанием.

    ``neighbours`` — те самые заявки, по которым сделано предложение. Они
    входят в ответ всегда, в том числе когда уверенности не хватило: «архив не
    знает, но вот что нашлось» полезнее пустого ответа.
    """

    category: Suggestion[int] | None
    priority: Suggestion[int] | None
    neighbours: list[Similar]


def _scope_for(user: CurrentUser) -> uuid.UUID | None:
    """Ограничение выборки по заявителю: ``None`` — без ограничения."""
    return None if user.is_staff else user.id


async def classify(
    db: AsyncSession, embedding: Sequence[float], *, exclude_id: int | None
) -> TriageResult:
    """Предложить категорию и приоритет по ближайшим закрытым заявкам.

    Соседи дальше порога отбрасываются до голосования: поиск по k ближайшим
    всегда возвращает k штук, как бы далеко они ни были, и на небольшом архиве
    «ближайшая» заявка может не иметь к запросу никакого отношения.
    """
    rows = await repo.labelled_neighbours(
        db, embedding, exclude_id=exclude_id, limit=settings.TRIAGE_NEIGHBOURS
    )
    near = [(item, distance) for item, distance in rows if distance <= settings.TRIAGE_MAX_DISTANCE]

    threshold = settings.TRIAGE_CONFIDENCE_THRESHOLD
    category = vote(
        [
            Neighbour(item.category_id, distance)
            for item, distance in near
            if item.category_id is not None
        ],
        threshold=threshold,
    )
    priority = vote(
        [Neighbour(item.priority_id, distance) for item, distance in near], threshold=threshold
    )
    return TriageResult(
        category=category,
        priority=priority,
        neighbours=[Similar(ticket=item, distance=distance) for item, distance in near],
    )


async def suggest(db: AsyncSession, ticket_id: int, user: CurrentUser) -> TriageResult:
    """Предложение классификатора для существующей заявки.

    Заявка без вектора даёт пустое предложение, а не отказ: вектор считается
    фоном, и «ещё не посчитан» — обычное состояние первых секунд жизни заявки.
    """
    ticket = await tickets_service.get_visible(db, ticket_id, user)
    if ticket.embedding is None:
        return TriageResult(category=None, priority=None, neighbours=[])
    return await classify(db, ticket.embedding, exclude_id=ticket.id)


async def duplicates(
    db: AsyncSession,
    embedding: Sequence[float],
    user: CurrentUser,
    *,
    exclude_id: int | None = None,
) -> list[Similar]:
    """Найти похожие незакрытые заявки, доступные спрашивающему.

    Заявитель ищет среди своих, сотрудник — среди всех. Иначе подсказка о
    дубликате стала бы способом читать чужие обращения: достаточно подобрать
    формулировку и посмотреть, что предложат объединить.
    """
    rows = await repo.similar_open(
        db,
        embedding,
        exclude_id=exclude_id,
        requester_id=_scope_for(user),
        max_distance=settings.DUPLICATE_MAX_DISTANCE,
        limit=settings.DUPLICATE_LIMIT,
    )
    return [Similar(ticket=item, distance=distance) for item, distance in rows]


async def duplicates_for_text(
    db: AsyncSession,
    subject: str,
    body: str,
    user: CurrentUser,
    *,
    embedder: Embedder | None,
) -> list[Similar]:
    """Найти похожие заявки по ещё не сохранённому тексту.

    Без поставщика эмбеддингов возвращается пустой список, а не ошибка: форма
    создания заявки обязана работать и тогда, когда модель не настроена или
    недоступна. Запасного пути здесь нет — совпадение слов не отвечает на
    вопрос «та же ли это проблема», — но и мешать человеку отказ модели не
    должен.
    """
    text = f"{subject}\n\n{body}".strip()
    if embedder is None or not text:
        return []

    from app.integrations.embeddings import EmbeddingError  # noqa: PLC0415 — цикл импорта

    try:
        vectors = await embedder.embed([text])
    except EmbeddingError as exc:
        logger.warning("Поиск дубликатов пропущен: {reason}", reason=exc)
        return []

    return await duplicates(db, vectors[0], user)


async def duplicates_for_ticket(
    db: AsyncSession, ticket_id: int, user: CurrentUser
) -> list[Similar]:
    """Найти похожие незакрытые заявки для уже созданной."""
    ticket = await tickets_service.get_visible(db, ticket_id, user)
    if ticket.embedding is None:
        return []
    return await duplicates(db, ticket.embedding, user, exclude_id=ticket.id)


async def _apply(db: AsyncSession, valkey: Valkey, ticket: Ticket) -> bool:
    """Проставить предложенную категорию, если её некому было проставить.

    Возвращает ``True``, если заявка изменилась. Приоритет не применяется
    никогда: он у заявки есть всегда, а заполненное поле система не
    переписывает — предложение по нему показывается сотруднику и остаётся
    предложением.
    """
    if ticket.category_id is not None or ticket.embedding is None:
        return False

    result = await classify(db, ticket.embedding, exclude_id=ticket.id)
    if result.category is None:
        metrics.triage_suggestions_total.labels(outcome="declined").inc()
        return False

    ticket.category_id = result.category.value
    changes = [audit.FieldChange("category_id", None, audit.render(ticket.category_id))]

    # Маршрутизация зависит от категории: без пересчёта заявка осталась бы в
    # общей очереди, то есть автотриаж не дал бы ровно того, ради чего нужен.
    # Уже назначенную заявку не трогаем — назначение мог сделать человек.
    assignee: uuid.UUID | None = None
    unrouted = ticket.team_id is None and ticket.assignee_id is None
    if unrouted:
        assignee = await tickets_service.route(db, ticket)
        ticket.assignee_id = assignee
        # Команда проставляется внутри `route`, если у категории она задана;
        # пустая означает «категория ни к кому не привязана» — заявка остаётся
        # в общей очереди, и записывать в журнал нечего.
        team_id = ticket.team_id
        if team_id is not None:
            changes += [
                audit.FieldChange("team_id", None, audit.render(team_id)),
                audit.FieldChange("assignee_id", None, audit.render(assignee)),
            ]

    await tickets_repo.record_history(
        db,
        tickets_repo.build_history(
            ticket.id,
            # Автором значится система: предложение, записанное от имени
            # человека, невозможно отличить от его решения.
            actor_id=None,
            action=audit.AuditAction.TRIAGED,
            changes=changes,
            changeset_id=uuid.uuid4(),
        ),
    )
    metrics.triage_suggestions_total.labels(outcome="applied").inc()
    logger.info(
        "Заявка #{ticket_id}: категория {category_id} проставлена классификатором",
        ticket_id=ticket.id,
        category_id=ticket.category_id,
        confidence=round(result.category.confidence, 2),
        support=f"{result.category.support}/{result.category.total}",
    )

    if assignee is not None:
        # Уведомление о создании ушло раньше, когда исполнителя ещё не было:
        # без этого сотрудник узнал бы о поручении, только открыв список.
        # Заявка перечитывается со связями: получателей письма собирают из них,
        # а связи объявлены с lazy="raise". Сессия создана с autoflush=False,
        # поэтому изменения сбрасываются явно — иначе перечитанная заявка
        # пришла бы без только что проставленной категории.
        await db.flush()
        loaded = await tickets_repo.get(db, ticket.id)
        if loaded is not None:
            await tickets_service.notify_event(
                db,
                valkey,
                loaded,
                event=events.TICKET_ASSIGNED,
                actor_id=None,
                assignee_id=str(assignee),
            )
    return True


async def embed_pending(
    db: AsyncSession, valkey: Valkey, embedder: Embedder, *, batch_size: int
) -> int:
    """Посчитать векторы заявкам и разобрать те, у которых нет категории.

    Триаж идёт следом за расчётом вектора, в том же проходе: вектор уже на
    руках, заявка уже создана. Повторных попыток нет намеренно — заявка,
    которую классификатор не разобрал, ждёт человека, а не следующего прохода с
    тем же результатом.

    Возвращает число обработанных заявок.
    """
    pending = await repo.without_embedding(db, batch_size)
    if not pending:
        return 0

    vectors = await embedder.embed([f"{item.subject}\n\n{item.body}" for item in pending])

    now = utcnow()
    first_time: list[Ticket] = []
    for ticket, vector in zip(pending, vectors, strict=True):
        if ticket.embedded_hash is None:
            first_time.append(ticket)
        ticket.embedding = vector
        ticket.embedded_hash = content_hash(ticket.subject, ticket.body)
        ticket.embedded_at = now
    # Вектора должны быть видны запросу соседей: он идёт в ту же транзакцию, и
    # без сброса свежие заявки не нашли бы сами себя даже как соседей.
    await db.flush()

    for ticket in first_time:
        await _apply(db, valkey, ticket)
    await db.commit()

    logger.info("Эмбеддинги: посчитано векторов заявок — {count}", count=len(pending))
    return len(pending)


async def assess(db: AsyncSession, *, sample: int = EVAL_SAMPLE) -> Quality:
    """Оценить качество классификатора скользящим контролем по архиву.

    Каждая закрытая заявка по очереди исключается из архива, категория
    предсказывается по остальным и сравнивается с итоговой. Исключение
    обязательно: иначе заявка проголосует сама за себя, и качество окажется
    вымышленным — ровно та ошибка, из-за которой отчётная точность не совпадает
    с наблюдаемой.
    """
    archive = await repo.labelled_archive(db, sample)

    cases: list[tuple[int, int | None]] = []
    for ticket in archive:
        if ticket.category_id is None or ticket.embedding is None:  # pragma: no cover — отсечено
            continue
        result = await classify(db, ticket.embedding, exclude_id=ticket.id)
        cases.append((ticket.category_id, result.category.value if result.category else None))

    return evaluate(cases)
