"""Доступ к данным автотриажа и поиска дубликатов (M14).

Все запросы здесь возвращают расстояние вместе со строкой: без него вызывающий
не отличит близкого соседа от дальнего, а решение принимается именно по этому.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.db.models import Ticket, TicketStatus
from app.domain.tickets import TERMINAL_STATUSES, TicketStatusCode

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy import Select
    from sqlalchemy.ext.asyncio import AsyncSession

# Статусы, в которых заявка считается закрытой настолько, что её разметке можно
# верить. `resolved` сюда не входит намеренно: решение ещё не подтверждено
# заявителем, и заявка может вернуться в работу с другой категорией.
LABELLED_STATUSES = frozenset({TicketStatusCode.CLOSED})


def _status_codes(codes: frozenset[TicketStatusCode]) -> Select[tuple[int]]:
    """Подзапрос с идентификаторами статусов по их кодам.

    Подзапрос, а не два обращения к базе: идентификаторы статусов зависят от
    порядка строк справочника, и тащить их в приложение ради одного условия
    незачем.
    """
    return select(TicketStatus.id).where(TicketStatus.code.in_([str(code) for code in codes]))


async def without_embedding(db: AsyncSession, limit: int) -> list[Ticket]:
    """Заявки, которым нужен вектор: его нет либо он посчитан по другому тексту.

    Отпечаток, а не отметка времени, — по той же причине, что у статей: запись
    вектора двигает ``updated_at``, и заявка вечно выглядела бы устаревшей.
    """
    fresh = func.encode(
        func.sha256(func.convert_to(func.concat(Ticket.subject, "\n\n", Ticket.body), "UTF8")),
        "hex",
    )
    rows = await db.execute(
        select(Ticket)
        .where(
            (Ticket.embedding.is_(None))
            | (Ticket.embedded_hash.is_(None))
            | (Ticket.embedded_hash != fresh)
        )
        .order_by(Ticket.id)
        .limit(limit)
    )
    return list(rows.scalars().all())


async def similar_open(
    db: AsyncSession,
    embedding: Sequence[float],
    *,
    exclude_id: int | None,
    requester_id: UUID | None,
    max_distance: float,
    limit: int,
) -> list[tuple[Ticket, float]]:
    """Найти похожие незакрытые заявки.

    ``requester_id`` ограничивает выборку своими заявками; ``None`` означает
    «без ограничения» — так ищет сотрудник. Ограничение накладывается запросом,
    а не отбором в приложении: подсказка о дубликате иначе стала бы способом
    читать чужие обращения подбором формулировки.

    Заявки без вектора отсекаются явно — иначе PostgreSQL не воспользуется
    индексом HNSW.
    """
    distance = Ticket.embedding.cosine_distance(list(embedding)).label("distance")
    statement = (
        select(Ticket, distance)
        .where(Ticket.embedding.isnot(None))
        .where(Ticket.status_id.notin_(_status_codes(TERMINAL_STATUSES)))
        .order_by(distance)
        .limit(limit)
        .options(
            selectinload(Ticket.status),
            selectinload(Ticket.priority),
            selectinload(Ticket.category),
        )
    )
    if exclude_id is not None:
        statement = statement.where(Ticket.id != exclude_id)
    if requester_id is not None:
        statement = statement.where(Ticket.requester_id == requester_id)

    rows = await db.execute(statement)
    # Порог применяется после сортировки, а не условием: условие на выражение
    # расстояния мешает индексу HNSW отдавать строки по возрастанию, а
    # отбросить хвост списка из пяти строк ничего не стоит.
    return [(ticket, float(value)) for ticket, value in rows.all() if value <= max_distance]


async def labelled_neighbours(
    db: AsyncSession,
    embedding: Sequence[float],
    *,
    exclude_id: int | None,
    limit: int,
) -> list[tuple[Ticket, float]]:
    """Найти ближайшие закрытые заявки с проставленной категорией.

    Заявки без категории не участвуют: они и есть те, ради которых всё
    затевалось, и голосовать пустотой нельзя.

    ``exclude_id`` нужен скользящему контролю: оценивая предсказание для
    заявки, её саму из архива надо убрать, иначе она проголосует за себя и
    качество окажется вымышленным.
    """
    distance = Ticket.embedding.cosine_distance(list(embedding)).label("distance")
    statement = (
        select(Ticket, distance)
        .where(Ticket.embedding.isnot(None))
        .where(Ticket.category_id.isnot(None))
        .where(Ticket.status_id.in_(_status_codes(LABELLED_STATUSES)))
        .order_by(distance)
        .limit(limit)
    )
    if exclude_id is not None:
        statement = statement.where(Ticket.id != exclude_id)

    rows = await db.execute(statement)
    return [(ticket, float(value)) for ticket, value in rows.all()]


async def labelled_archive(db: AsyncSession, limit: int) -> list[Ticket]:
    """Закрытые размеченные заявки с векторами — выборка для оценки качества.

    Порядок по идентификатору, а не случайный: оценка должна повторяться, иначе
    сравнить две настройки классификатора нельзя.
    """
    rows = await db.execute(
        select(Ticket)
        .where(Ticket.embedding.isnot(None))
        .where(Ticket.category_id.isnot(None))
        .where(Ticket.status_id.in_(_status_codes(LABELLED_STATUSES)))
        .order_by(Ticket.id)
        .limit(limit)
    )
    return list(rows.scalars().all())
