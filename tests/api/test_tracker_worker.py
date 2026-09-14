"""Очередь операций в трекерах задач (M12).

Проверяется то, из-за чего очередь здесь устроена не так, как у уведомлений:
повторно отправленное письмо — безобидный дубль, повторно созданная задача —
вторая задача. Плюс обычное для воркера: недоступность внешней системы не
должна ни ронять проход, ни терять работу.

Трекер заменён заглушкой: поднять GitLab рядом с быстрыми тестами нельзя, а
проверяется здесь наш код, а не его.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from app.db.models import TicketLink, TrackerOperation
from app.domain.retry import RetryPolicy
from app.domain.trackers import (
    LinkKind,
    LinkState,
    OperationKind,
    OperationStatus,
    TrackerKind,
)
from app.integrations.trackers.base import (
    PermanentTrackerError,
    RemoteIssue,
    TrackerAccount,
    TrackerError,
)
from app.repositories import trackers as repo
from app.repositories import users as users_repo
from app.services import queue
from app.services import trackers as service
from app.workers import trackers as worker
from tests import factories

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db.models import TrackerConnection

POLICY = RetryPolicy(
    max_attempts=3, base_seconds=10.0, factor=3.0, max_seconds=600.0, jitter_ratio=0.0
)

ISSUE = RemoteIssue(
    external_id="17",
    url="https://gitlab.example.com/team/backend/-/issues/17",
    title="HD-1 Не печатает принтер",
    state=LinkState.OPEN,
)


class FakeTracker:
    """Трекер, отвечающий заранее заданным образом."""

    def __init__(
        self,
        *,
        existing: RemoteIssue | None = None,
        error: Exception | None = None,
    ) -> None:
        self._existing = existing
        self._error = error
        self.created: list[tuple[str, str]] = []
        self.comments: list[tuple[str, str]] = []
        self.closed: list[str] = []

    def resolve(self, connection: TrackerConnection) -> FakeTracker:
        """Реестр и клиент в одном лице: в тесте различать их незачем."""
        return self

    async def check(self) -> TrackerAccount:
        return TrackerAccount(account_id="bot-1", login="helpdesk-bot", project="team/backend")

    async def find_issue(self, query: str) -> RemoteIssue | None:
        return self._existing

    async def create_issue(self, *, title: str, body: str) -> RemoteIssue:
        if self._error is not None:
            raise self._error
        self.created.append((title, body))
        return ISSUE

    async def add_comment(self, external_id: str, body: str) -> str:
        if self._error is not None:
            raise self._error
        self.comments.append((external_id, body))
        return f"c-{len(self.comments)}"

    async def close_issue(self, external_id: str, comment: str | None) -> RemoteIssue:
        if self._error is not None:
            raise self._error
        self.closed.append(external_id)
        return RemoteIssue(
            external_id=external_id, url=ISSUE.url, title=ISSUE.title, state=LinkState.CLOSED
        )

    async def aclose(self) -> None:
        return


async def _queued(
    db: AsyncSession, valkey: FakeAsyncValkey, **connection: object
) -> tuple[TrackerConnection, TicketLink]:
    """Заявка, поставленная в очередь на создание задачи."""
    user = await users_repo.get_by_email(db, "agent@example.com")
    assert user is not None
    ticket = await factories.create_ticket(db, requester_id=user.id, subject="Не печатает принтер")
    tracker = await factories.create_tracker(db, **connection)  # type: ignore[arg-type]
    await db.commit()

    link = await repo.create_link(
        db,
        ticket_id=ticket.id,
        connection_id=tracker.id,
        kind=LinkKind.ISSUE,
        created_by=None,
    )
    operation = await repo.enqueue(
        db,
        link_id=link.id,
        kind=OperationKind.CREATE_ISSUE,
        payload='{"subject": "Не печатает принтер", "body": "Не печатает с утра", "url": "u"}',
    )
    await db.commit()
    await queue.TRACKERS.push_ready(valkey, [operation.id])
    return tracker, link


async def _operations(db: AsyncSession) -> list[TrackerOperation]:
    """Все операции в порядке постановки."""
    rows = await db.execute(select(TrackerOperation).order_by(TrackerOperation.id))
    return list(rows.scalars().all())


async def _run(
    db: AsyncSession, valkey: FakeAsyncValkey, tracker: FakeTracker, *, batch: int = 10
) -> int:
    """Один проход воркера."""
    return await worker.run_batch(
        db,
        valkey,
        tracker,
        policy=POLICY,
        batch_size=batch,
    )


# --- Создание задачи ---------------------------------------------------------- #


async def test_queued_operation_creates_issue(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Операция из очереди заводит задачу и заполняет связь."""
    _, link = await _queued(seeded_db, valkey)
    fake = FakeTracker()

    handled = await _run(seeded_db, valkey, fake)

    assert handled == 1
    assert len(fake.created) == 1
    await seeded_db.refresh(link)
    assert link.external_id == "17"
    assert link.state is LinkState.OPEN
    assert link.last_synced_at is not None


async def test_created_issue_carries_reference(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """В заголовке задачи стоит ссылка на заявку.

    По ней разработчик понимает, откуда задача, а мы находим её поиском, когда
    связь потерялась.
    """
    _, link = await _queued(seeded_db, valkey)
    fake = FakeTracker()

    await _run(seeded_db, valkey, fake)

    title, body = fake.created[0]
    assert title.startswith(f"HD-{link.ticket_id} ")
    assert f"HD-{link.ticket_id}" in body


async def test_existing_issue_is_reused_instead_of_created(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Найденная по ссылке задача не создаётся заново.

    Последний рубеж идемпотентности: операция могла выполниться, а ответ —
    потеряться, и повтор без поиска завёл бы вторую задачу.
    """
    _, link = await _queued(seeded_db, valkey)
    fake = FakeTracker(existing=ISSUE)

    await _run(seeded_db, valkey, fake)

    assert fake.created == []
    await seeded_db.refresh(link)
    assert link.external_id == "17"


async def test_second_attempt_does_not_create_second_issue(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Повтор операции по заполненной связи ничего не создаёт.

    Первый рубеж: идентификатор уже записан, и обращаться к трекеру незачем.
    """
    _, link = await _queued(seeded_db, valkey)
    fake = FakeTracker()
    await _run(seeded_db, valkey, fake)

    operation = await repo.enqueue(
        seeded_db, link_id=link.id, kind=OperationKind.CREATE_ISSUE, payload="{}"
    )
    await seeded_db.commit()
    await queue.TRACKERS.push_ready(valkey, [operation.id])
    await _run(seeded_db, valkey, fake)

    assert len(fake.created) == 1


# --- Комментарии и закрытие ------------------------------------------------------ #


async def test_comment_is_remembered_to_break_the_loop(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Отправленный комментарий запоминается до прихода вебхука о нём.

    Иначе трекер вернёт его нам, и он заведётся в заявке вторично.
    """
    tracker, link = await _queued(seeded_db, valkey)
    fake = FakeTracker()
    await _run(seeded_db, valkey, fake)

    await service.push_comment(seeded_db, valkey, link=link, body="Взяли в работу")
    await _run(seeded_db, valkey, fake)

    assert fake.comments == [("17", "Взяли в работу")]
    # Запись в журнале уже есть, поэтому повторная попытка её создать
    # отвечает «уже видели».
    assert not await repo.record_event(
        seeded_db,
        connection_id=tracker.id,
        delivery_id=service.COMMENT_REF.format(external_id="c-1"),
        event="inbound",
        skipped_reason=None,
    )


async def test_comment_before_issue_is_not_retried(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Комментарий в несозданную задачу — постоянная ошибка, а не повод для повторов."""
    _, link = await _queued(seeded_db, valkey)
    operation = await repo.enqueue(
        seeded_db, link_id=link.id, kind=OperationKind.ADD_COMMENT, payload='{"body": "текст"}'
    )
    await seeded_db.commit()
    await queue.TRACKERS.push_ready(valkey, [operation.id])
    # Очередь отдаёт сначала создание, потом комментарий; берём только второй.
    await queue.TRACKERS.pop_ready(valkey, 1)

    await _run(seeded_db, valkey, FakeTracker())

    await seeded_db.refresh(operation)
    assert operation.status is OperationStatus.DEAD


# --- Отказы ------------------------------------------------------------------------ #


async def test_temporary_failure_is_retried(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Временный отказ откладывает повтор, а не хоронит операцию."""
    await _queued(seeded_db, valkey)

    await _run(seeded_db, valkey, FakeTracker(error=TrackerError("шлюз недоступен")))

    operation = (await _operations(seeded_db))[0]
    assert operation.status is OperationStatus.ERROR
    assert operation.attempts == 1
    assert operation.next_attempt_at is not None
    # Отложенное лежит в своём множестве, а не потеряно.
    assert await queue.TRACKERS.depth(valkey) == (0, 1)


async def test_permanent_failure_is_not_retried(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Постоянный отказ сразу попадает в невыполненные.

    Нет доступа к проекту — и через час его не будет; шесть попыток лишь
    отложат момент и скроют настоящую причину.
    """
    await _queued(seeded_db, valkey)

    await _run(seeded_db, valkey, FakeTracker(error=PermanentTrackerError("нет доступа")))

    operation = (await _operations(seeded_db))[0]
    assert operation.status is OperationStatus.DEAD
    assert operation.attempts == 1
    assert await queue.TRACKERS.dead_letters(valkey) == [operation.id]


async def test_attempts_are_exhausted(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> None:
    """После исчерпания попыток операция признаётся невыполнимой."""
    await _queued(seeded_db, valkey)
    fake = FakeTracker(error=TrackerError("шлюз недоступен"))

    for _ in range(POLICY.max_attempts):
        await queue.TRACKERS.promote_due(valkey, 2**31, 10)
        await _run(seeded_db, valkey, fake)

    operation = (await _operations(seeded_db))[0]
    assert operation.status is OperationStatus.DEAD
    assert operation.attempts == POLICY.max_attempts


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (TrackerKind.GITHUB, "GitHub App"),
        (TrackerKind.GITLAB, "токен проекта GitLab"),
        (TrackerKind.JIRA, "доступа к Jira"),
    ],
)
async def test_missing_credentials_report_permanently(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, kind: TrackerKind, expected: str
) -> None:
    """Соединение без параметров доступа не повторяется, а внятно отказывает.

    Заполнить их некому, кроме администратора: шесть попыток лишь отложат
    момент, когда операция всё равно окажется невыполненной, и скроют причину.
    """
    from app.core.config import settings  # noqa: PLC0415
    from app.integrations.trackers.registry import SupportedTrackers  # noqa: PLC0415

    # Фабрика заводит соединение без дочерней записи с учётными данными.
    await _queued(seeded_db, valkey, kind=kind)

    handled = await worker.run_batch(
        seeded_db, valkey, SupportedTrackers(settings), policy=POLICY, batch_size=10
    )

    assert handled == 1
    operation = (await _operations(seeded_db))[0]
    assert operation.status is OperationStatus.DEAD
    assert expected in (operation.error or "")


async def test_disabled_connection_stops_operation(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Операция по отключённому трекеру не выполняется."""
    await _queued(seeded_db, valkey, is_active=False)

    await _run(seeded_db, valkey, FakeTracker())

    operation = (await _operations(seeded_db))[0]
    assert operation.status is OperationStatus.DEAD


# --- Устойчивость очереди ---------------------------------------------------------- #


async def test_claim_prevents_double_execution(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Захваченную операцию вторая реплика не подхватывает.

    Идентификатор может попасть в очередь дважды после восстановления, и от
    второго выполнения защищает только захват одним UPDATE.
    """
    await _queued(seeded_db, valkey)
    operation = (await _operations(seeded_db))[0]

    assert await repo.claim(seeded_db, operation.id) is not None
    assert await repo.claim(seeded_db, operation.id) is None


async def test_stalled_operation_returns_to_queue(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey
) -> None:
    """Операция, зависшая в работе, возвращается в очередь.

    Воркер мог умереть между захватом и записью исхода; без возврата она
    осталась бы в «выполняется» навсегда.
    """
    from datetime import timedelta  # noqa: PLC0415

    from app.core.clock import utcnow  # noqa: PLC0415

    await _queued(seeded_db, valkey)
    operation = (await _operations(seeded_db))[0]
    await repo.claim(seeded_db, operation.id)
    operation.updated_at = utcnow() - worker.CLAIM_TIMEOUT - timedelta(minutes=1)
    await seeded_db.commit()

    returned = await worker.maintain(seeded_db, valkey, batch_size=10)

    assert returned == 1
    await seeded_db.refresh(operation)
    assert operation.status is OperationStatus.QUEUED


@pytest.mark.parametrize("kind", [OperationKind.ADD_COMMENT, OperationKind.CLOSE_ISSUE])
async def test_operation_without_link_dies(
    seeded_db: AsyncSession, valkey: FakeAsyncValkey, kind: OperationKind
) -> None:
    """Операция, потерявшая связь, не роняет проход.

    В production связь удаляется каскадом вместе с операцией — это проверяется
    на настоящей СУБД. Здесь проверяется ветка воркера на случай, когда строка
    всё же осталась одна.
    """
    _, link = await _queued(seeded_db, valkey)
    operation = await repo.enqueue(seeded_db, link_id=link.id, kind=kind, payload="{}")
    await seeded_db.commit()

    rows = await seeded_db.execute(select(TicketLink).where(TicketLink.id == link.id))
    await seeded_db.delete(rows.scalars().one())
    await seeded_db.commit()

    claimed = await repo.claim(seeded_db, operation.id)
    assert claimed is not None
    await worker.execute(seeded_db, valkey, FakeTracker(), claimed, policy=POLICY)

    await seeded_db.refresh(operation)
    assert operation.status is OperationStatus.DEAD
    assert operation.error == "Связь удалена"
