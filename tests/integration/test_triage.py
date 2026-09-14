"""Поиск дубликатов и автотриаж (M14).

Векторы задаются вручную, а не считаются моделью: проверяется отбор соседей,
границы видимости и применение решения, а не качество эмбеддингов. Качество
меряется на корпусе командой ``helpdesk triage-eval``, а не тестом.

Всё остальное настоящее: косинусное расстояние, индекс, статусы из справочника
и журнал изменений.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from app.core.clock import utcnow
from app.core.config import settings
from app.core.deps import ROLE_AGENT, ROLE_USER, CurrentUser
from app.db.models import EMBEDDING_DIMENSIONS, Category, TicketHistory
from app.domain.audit import AuditAction
from app.domain.knowledge import content_hash
from app.domain.tickets import TicketStatusCode
from app.repositories import triage as repo
from app.services import triage as service
from tests import factories

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import Ticket, User

pytestmark = pytest.mark.integration

# Категории из справочника: заполнены data-миграцией.
INCIDENT = 1
REQUEST = 2

STATUS = factories.STATUS_IDS


def _vector(*leading: float) -> list[float]:
    """Вектор нужной размерности с заданным началом."""
    return [*leading, *([0.0] * (EMBEDDING_DIMENSIONS - len(leading)))]


class TextEmbedder:
    """Модель, отвечающая заранее заданным вектором на каждый известный текст.

    Ключом служит начало текста: тесты задают тему заявки, а на вход модели
    уходит «тема\n\nописание».
    """

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self._vectors = vectors
        self.calls = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        result: list[list[float]] = []
        for text in texts:
            match = next((key for key in self._vectors if text.startswith(key)), None)
            assert match is not None, f"тест не задал вектор для текста {text!r}"
            result.append(self._vectors[match])
        return result


def _actor(user: User, *, staff: bool) -> CurrentUser:
    """Актор с нужной ролью поверх существующей учётной записи."""
    return CurrentUser(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        roles=frozenset({ROLE_AGENT if staff else ROLE_USER}),
        session_id="",
        token_id="",
        token_expires_at=0.0,
    )


async def _ticket(
    db: AsyncSession,
    *,
    requester_id: UUID,
    subject: str,
    vector: list[float] | None = None,
    status: TicketStatusCode = TicketStatusCode.NEW,
    **extra: Any,
) -> Ticket:
    """Завести заявку с заданным вектором."""
    ticket = await factories.create_ticket(
        db, requester_id=requester_id, subject=subject, status_id=STATUS[status], **extra
    )
    if vector is not None:
        ticket.embedding = vector
        # Вместе с вектором проставляется отпечаток: по нему воркер понимает,
        # что заявка уже посчитана. Без него готовый архив на первом же проходе
        # ушёл бы на пересчёт и заодно на разбор.
        ticket.embedded_hash = content_hash(ticket.subject, ticket.body)
        ticket.embedded_at = utcnow()
    await db.flush()
    return ticket


# --- Поиск дубликатов ------------------------------------------------------------- #


async def test_nearest_open_ticket_comes_first(pg_session: AsyncSession) -> None:
    """Ближайшая по смыслу открытая заявка идёт первой."""
    user = await factories.create_user(pg_session)
    await _ticket(pg_session, requester_id=user.id, subject="Не печатает", vector=_vector(1.0))
    await _ticket(
        pg_session, requester_id=user.id, subject="Забыл пароль", vector=_vector(0.0, 1.0)
    )

    found = await service.duplicates(pg_session, _vector(0.97, 0.05), _actor(user, staff=True))

    assert [item.ticket.subject for item in found][:1] == ["Не печатает"]


async def test_closed_ticket_is_not_a_duplicate(pg_session: AsyncSession) -> None:
    """Закрытая заявка дублем не предлагается.

    Объединять с ней нечего: работа по ней окончена, и предложение «это дубль»
    означало бы вернуть человека к решённому вопросу.
    """
    user = await factories.create_user(pg_session)
    await _ticket(
        pg_session,
        requester_id=user.id,
        subject="Не печатает",
        vector=_vector(1.0),
        status=TicketStatusCode.CLOSED,
    )

    found = await service.duplicates(pg_session, _vector(1.0), _actor(user, staff=True))

    assert found == []


async def test_distant_ticket_is_not_offered(pg_session: AsyncSession) -> None:
    """Непохожая заявка не предлагается, даже если она единственная.

    Поиск по ближайшим всегда что-нибудь возвращает: без порога на архиве из
    одной заявки дублем объявлялась бы она.
    """
    user = await factories.create_user(pg_session)
    await _ticket(
        pg_session, requester_id=user.id, subject="Забыл пароль", vector=_vector(0.0, 1.0)
    )

    found = await service.duplicates(pg_session, _vector(1.0), _actor(user, staff=True))

    assert found == []


async def test_requester_does_not_see_foreign_tickets(pg_session: AsyncSession) -> None:
    """Заявителю предлагаются только его собственные заявки.

    Иначе подсказка о дубликате стала бы способом читать чужие обращения:
    достаточно подобрать формулировку и посмотреть, что предложат объединить.
    """
    mine = await factories.create_user(pg_session)
    stranger = await factories.create_user(pg_session)
    await _ticket(
        pg_session, requester_id=stranger.id, subject="Чужая про принтер", vector=_vector(1.0)
    )

    as_requester = await service.duplicates(pg_session, _vector(1.0), _actor(mine, staff=False))
    as_agent = await service.duplicates(pg_session, _vector(1.0), _actor(mine, staff=True))

    assert as_requester == []
    assert [item.ticket.subject for item in as_agent] == ["Чужая про принтер"]


async def test_ticket_does_not_duplicate_itself(pg_session: AsyncSession) -> None:
    """Заявка не предлагается дублем самой себя."""
    user = await factories.create_user(pg_session)
    ticket = await _ticket(
        pg_session, requester_id=user.id, subject="Не печатает", vector=_vector(1.0)
    )
    await pg_session.commit()

    found = await service.duplicates_for_ticket(pg_session, ticket.id, _actor(user, staff=True))

    assert found == []


async def test_draft_without_provider_finds_nothing(pg_session: AsyncSession) -> None:
    """Без поставщика эмбеддингов поиск по черновику молчит, но не падает."""
    user = await factories.create_user(pg_session)
    await _ticket(pg_session, requester_id=user.id, subject="Не печатает", vector=_vector(1.0))

    found = await service.duplicates_for_text(
        pg_session, "Не печатает", "", _actor(user, staff=True), embedder=None
    )

    assert found == []


# --- Классификатор ----------------------------------------------------------------- #


async def _archive(db: AsyncSession, user: User) -> None:
    """Закрытый архив: три заявки про печать и одна про доступ."""
    for index in range(3):
        await _ticket(
            db,
            requester_id=user.id,
            subject=f"Не печатает {index}",
            vector=_vector(1.0, index / 100),
            status=TicketStatusCode.CLOSED,
            category_id=INCIDENT,
        )
    await _ticket(
        db,
        requester_id=user.id,
        subject="Нужен доступ к папке",
        vector=_vector(0.0, 1.0),
        status=TicketStatusCode.CLOSED,
        category_id=REQUEST,
    )


async def test_archive_suggests_category(pg_session: AsyncSession) -> None:
    """Категория предлагается голосованием ближайших закрытых заявок."""
    user = await factories.create_user(pg_session)
    await _archive(pg_session, user)

    result = await service.classify(pg_session, _vector(1.0, 0.01), exclude_id=None)

    assert result.category is not None
    assert result.category.value == INCIDENT
    assert result.category.support == 3


async def test_suggestion_carries_its_grounds(pg_session: AsyncSession) -> None:
    """Вместе с предложением возвращаются заявки, по которым оно сделано.

    Сотрудник принимает решение сам, и «система так считает» без основания ему
    для этого не хватит.
    """
    user = await factories.create_user(pg_session)
    await _archive(pg_session, user)

    result = await service.classify(pg_session, _vector(1.0), exclude_id=None)

    assert next(item.ticket.subject for item in result.neighbours).startswith("Не печатает")


async def test_open_tickets_do_not_vote(pg_session: AsyncSession) -> None:
    """Незакрытая заявка в голосовании не участвует.

    Её категория ещё может измениться: верить разметке можно, только когда
    работа по заявке окончена.
    """
    user = await factories.create_user(pg_session)
    for index in range(5):
        await _ticket(
            pg_session,
            requester_id=user.id,
            subject=f"Не печатает {index}",
            vector=_vector(1.0, index / 100),
            status=TicketStatusCode.IN_PROGRESS,
            category_id=INCIDENT,
        )

    result = await service.classify(pg_session, _vector(1.0), exclude_id=None)

    assert result.category is None
    assert result.neighbours == []


async def test_unlabelled_tickets_do_not_vote(pg_session: AsyncSession) -> None:
    """Закрытая заявка без категории не голосует: голосовать ей нечем."""
    user = await factories.create_user(pg_session)
    for index in range(5):
        await _ticket(
            pg_session,
            requester_id=user.id,
            subject=f"Без категории {index}",
            vector=_vector(1.0, index / 100),
            status=TicketStatusCode.CLOSED,
        )

    result = await service.classify(pg_session, _vector(1.0), exclude_id=None)

    assert result.category is None


async def test_distant_archive_decides_nothing(pg_session: AsyncSession) -> None:
    """Далёкие соседи до голосования не допускаются.

    Иначе на небольшом архиве категорию проставляла бы заявка, не имеющая к
    новой никакого отношения.
    """
    user = await factories.create_user(pg_session)
    for index in range(5):
        await _ticket(
            pg_session,
            requester_id=user.id,
            subject=f"Совсем про другое {index}",
            vector=_vector(0.0, 1.0, index / 100),
            status=TicketStatusCode.CLOSED,
            category_id=REQUEST,
        )

    result = await service.classify(pg_session, _vector(1.0), exclude_id=None)

    assert result.category is None


# --- Автотриаж --------------------------------------------------------------------- #


async def test_new_ticket_gets_category_from_archive(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Заявка без категории получает её от классификатора.

    Ради этого автотриаж и нужен: у заявки из почты или чата категорию некому
    проставить, а без неё она не попадает ни в одну команду.
    """
    user = await factories.create_user(pg_session)
    await _archive(pg_session, user)
    fresh = await _ticket(pg_session, requester_id=user.id, subject="Не печатает снова")
    embedder = TextEmbedder({"Не печатает снова": _vector(1.0, 0.005)})

    handled = await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)

    assert handled == 1
    await pg_session.refresh(fresh)
    assert fresh.category_id == INCIDENT


async def test_human_category_is_not_overwritten(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Проставленную категорию система не меняет.

    Тот, кто её выбрал, знает о своей заявке больше, чем архив.
    """
    user = await factories.create_user(pg_session)
    await _archive(pg_session, user)
    fresh = await _ticket(
        pg_session, requester_id=user.id, subject="Не печатает снова", category_id=REQUEST
    )
    embedder = TextEmbedder({"Не печатает снова": _vector(1.0, 0.005)})

    await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)

    await pg_session.refresh(fresh)
    assert fresh.category_id == REQUEST


async def test_automatic_decision_is_recorded(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Решение классификатора попадает в журнал заявки отдельным действием.

    Автором значится система: предложение, записанное от имени человека,
    невозможно отличить от его решения, и агент поверил бы ему как коллеге.
    """
    user = await factories.create_user(pg_session)
    await _archive(pg_session, user)
    fresh = await _ticket(pg_session, requester_id=user.id, subject="Не печатает снова")
    embedder = TextEmbedder({"Не печатает снова": _vector(1.0, 0.005)})

    await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)

    rows = await pg_session.execute(
        select(TicketHistory).where(TicketHistory.ticket_id == fresh.id)
    )
    entries = [item for item in rows.scalars().all() if item.action is AuditAction.TRIAGED]
    assert [item.field for item in entries] == ["category_id"]
    assert entries[0].actor_id is None
    assert entries[0].new_value == str(INCIDENT)


async def test_unsure_classifier_leaves_ticket_alone(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Без похожих заявок категория не проставляется.

    На пустом архиве классификатор молчит — это правильное поведение, а не
    деградация: предлагать категорию не из чего.
    """
    user = await factories.create_user(pg_session)
    fresh = await _ticket(pg_session, requester_id=user.id, subject="Неизвестная проблема")
    embedder = TextEmbedder({"Неизвестная проблема": _vector(1.0)})

    await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)

    await pg_session.refresh(fresh)
    assert fresh.category_id is None


async def test_triage_routes_to_the_team(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Проставленная категория отправляет заявку в свою команду.

    Без пересчёта маршрутизации заявка осталась бы в общей очереди, то есть
    автотриаж не дал бы ровно того, ради чего нужен.
    """
    user = await factories.create_user(pg_session)
    team = await factories.create_team(pg_session)
    incident = await pg_session.get(Category, INCIDENT)
    assert incident is not None
    incident.team_id = team.id

    await _archive(pg_session, user)
    fresh = await _ticket(pg_session, requester_id=user.id, subject="Не печатает снова")
    embedder = TextEmbedder({"Не печатает снова": _vector(1.0, 0.005)})

    await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)

    await pg_session.refresh(fresh)
    assert fresh.team_id == team.id


async def test_already_triaged_ticket_is_not_reconsidered(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Пересчёт вектора после правки текста не запускает разбор заново.

    Разбор — решение о новой заявке. Заявка, у которой категорию поправил
    человек, не должна получать её обратно при следующей правке темы.
    """
    user = await factories.create_user(pg_session)
    await _archive(pg_session, user)
    fresh = await _ticket(pg_session, requester_id=user.id, subject="Не печатает снова")
    embedder = TextEmbedder(
        {"Не печатает снова": _vector(1.0, 0.005), "Изменённая тема": _vector(1.0, 0.004)}
    )
    await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)

    fresh.category_id = None
    fresh.subject = "Изменённая тема"
    await pg_session.commit()
    handled = await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)

    assert handled == 1
    await pg_session.refresh(fresh)
    assert fresh.category_id is None


# --- Расчёт векторов заявок --------------------------------------------------------- #


async def test_recomputed_ticket_settles(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """После пересчёта заявка уходит из очереди и не возвращается.

    Устаревание определяется отпечатком текста: сравнение отметок времени
    оставляло бы заявку в очереди навсегда — запись вектора двигает
    ``updated_at``.
    """
    user = await factories.create_user(pg_session)
    await _ticket(pg_session, requester_id=user.id, subject="Заявка")
    embedder = TextEmbedder({"Заявка": _vector(0.5)})

    first = await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)
    second = await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)

    assert first == 1
    assert second == 0


async def test_edited_ticket_is_recomputed(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Правка текста заявки возвращает её в очередь на пересчёт."""
    user = await factories.create_user(pg_session)
    ticket = await _ticket(pg_session, requester_id=user.id, subject="Заявка")
    embedder = TextEmbedder({"Заявка": _vector(0.5), "Другая тема": _vector(0.6)})
    await service.embed_pending(pg_session, pg_valkey, embedder, batch_size=10)

    ticket.subject = "Другая тема"
    await pg_session.commit()

    assert [item.id for item in await repo.without_embedding(pg_session, 10)] == [ticket.id]


# --- Оценка качества ---------------------------------------------------------------- #


async def test_evaluation_excludes_the_ticket_itself(pg_session: AsyncSession) -> None:
    """Заявка не голосует за собственную категорию.

    Иначе точность оказалась бы вымышленной: каждая заявка нашла бы сама себя
    ближайшим соседом и совпала бы с собой.
    """
    user = await factories.create_user(pg_session)
    # Один-единственный закрытый образец: с собой он совпал бы всегда, а без
    # себя соседей у него нет вовсе.
    await _ticket(
        pg_session,
        requester_id=user.id,
        subject="Одинокая заявка",
        vector=_vector(1.0),
        status=TicketStatusCode.CLOSED,
        category_id=INCIDENT,
    )

    quality = await service.assess(pg_session, sample=100)

    assert quality.total == 1
    assert quality.answered == 0


async def test_evaluation_measures_agreement_with_the_archive(
    pg_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Оценка считает долю совпадений с итоговой категорией.

    Архив из четырёх согласованных заявок одной категории: исключение любой из
    них оставляет три остальные, и предсказание обязано совпасть.
    """
    monkeypatch.setattr(settings, "TRIAGE_CONFIDENCE_THRESHOLD", 0.6)
    user = await factories.create_user(pg_session)
    for index in range(4):
        await _ticket(
            pg_session,
            requester_id=user.id,
            subject=f"Не печатает {index}",
            vector=_vector(1.0, index / 100),
            status=TicketStatusCode.CLOSED,
            category_id=INCIDENT,
        )

    quality = await service.assess(pg_session, sample=100)

    assert quality.total == 4
    assert quality.coverage == pytest.approx(1.0)
    assert quality.accuracy == pytest.approx(1.0)
    assert quality.per_class[INCIDENT].recall == pytest.approx(1.0)
