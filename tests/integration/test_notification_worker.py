"""Воркер доставки уведомлений на настоящих PostgreSQL и Valkey (ARCH-06).

Проверяется то, чего SQLite и подменённый Valkey показать не могут: захват
уведомления сравнением-и-заменой при конкурирующих воркерах, перенос отложенных
по времени, возврат зависших и список недоставленных.

Отправитель здесь подменён — но не ради «мока»: поднимать SMTP-сервер, чтобы
проверить порядок смены статусов в очереди, значит проверять чужой код. Сам
SMTP-клиент проверяется отдельно, на уровне разбора его ошибок.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from app.core.clock import utcnow
from app.domain.notifications import NotificationChannel, NotificationStatus
from app.domain.retry import RetryPolicy
from app.integrations.base import Delivery, DeliveryError, PermanentDeliveryError
from app.repositories import notifications as repo
from app.services import queue
from app.workers import notifications as worker
from tests import factories

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import Notification

pytestmark = pytest.mark.integration

# Быстрая политика: три попытки и секундная база — тест не должен ждать минуту,
# чтобы увидеть, как исчерпываются повторы.
POLICY = RetryPolicy(
    max_attempts=3, base_seconds=1.0, factor=2.0, max_seconds=10.0, jitter_ratio=0.0
)


class _Recorder:
    """Отправитель, который ведёт учёт попыток и отвечает по сценарию."""

    def __init__(self, *, error: Exception | None = None, fail_times: int = 0) -> None:
        self.error = error
        self.fail_times = fail_times
        self.delivered: list[Delivery] = []
        self.attempts = 0

    async def send(self, delivery: Delivery) -> None:
        """Записать попытку и, если задано, отказать."""
        self.attempts += 1
        if self.error is not None and self.attempts <= (self.fail_times or self.attempts):
            raise self.error
        self.delivered.append(delivery)

    def resolve(self, channel: NotificationChannel) -> _Recorder:
        """Реестр из одного отправителя: канал в этих тестах всегда один."""
        assert channel is NotificationChannel.EMAIL
        return self


async def _enqueue(db: AsyncSession, valkey: Valkey, **extra: Any) -> Notification:
    """Поставить уведомление и в базу, и в очередь готовых."""
    notification = await factories.create_notification(db, **extra)
    await db.commit()
    await queue.NOTIFICATIONS.push_ready(valkey, [notification.id])
    return notification


# --- Успешная доставка ------------------------------------------------------ #


async def test_notification_delivered_and_marked_sent(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Уведомление уходит получателю и помечается доставленным."""
    notification = await _enqueue(pg_session, pg_valkey)
    senders = _Recorder()

    handled = await worker.dispatch_batch(
        pg_session, pg_valkey, senders, policy=POLICY, batch_size=10
    )

    assert handled == 1
    assert senders.delivered[0].recipient == "agent@example.com"
    await pg_session.refresh(notification)
    assert notification.status is NotificationStatus.SENT
    assert notification.attempts == 1
    assert notification.error is None


async def test_queue_is_emptied_after_delivery(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Доставленное уведомление в очереди не остаётся."""
    await _enqueue(pg_session, pg_valkey)
    await worker.dispatch_batch(pg_session, pg_valkey, _Recorder(), policy=POLICY, batch_size=10)
    assert await queue.NOTIFICATIONS.depth(pg_valkey) == (0, 0)


# --- Захват при конкуренции ------------------------------------------------- #


async def test_second_claim_of_same_notification_is_refused(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Одно уведомление достаётся ровно одному воркеру.

    Идентификатор может попасть в очередь дважды — после восстановления или
    повторной постановки. Отправку от дубля защищает не очередь, а условие на
    текущий статус в UPDATE.
    """
    notification = await _enqueue(pg_session, pg_valkey)

    assert await repo.claim(pg_session, notification.id) is not None
    assert await repo.claim(pg_session, notification.id) is None


async def test_delivered_notification_cannot_be_claimed_again(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Доставленное уведомление повторно в работу не берётся."""
    notification = await _enqueue(pg_session, pg_valkey)
    await worker.dispatch_batch(pg_session, pg_valkey, _Recorder(), policy=POLICY, batch_size=10)

    assert await repo.claim(pg_session, notification.id) is None


# --- Повторы ---------------------------------------------------------------- #


async def test_temporary_failure_schedules_retry(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Временный отказ откладывает повтор, а не теряет уведомление."""
    notification = await _enqueue(pg_session, pg_valkey)
    senders = _Recorder(error=DeliveryError("SMTP недоступен"))

    await worker.dispatch_batch(pg_session, pg_valkey, senders, policy=POLICY, batch_size=10)

    await pg_session.refresh(notification)
    assert notification.status is NotificationStatus.ERROR
    assert notification.attempts == 1
    assert notification.next_attempt_at is not None
    ready, delayed = await queue.NOTIFICATIONS.depth(pg_valkey)
    assert (ready, delayed) == (0, 1)


async def test_due_retry_returns_to_queue(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Наступивший срок повтора возвращает уведомление в очередь готовых."""
    notification = await _enqueue(pg_session, pg_valkey)
    await worker.dispatch_batch(
        pg_session,
        pg_valkey,
        _Recorder(error=DeliveryError("сеть недоступна")),
        policy=POLICY,
        batch_size=10,
    )

    # Момент в будущем: ждать реальную секунду в тесте незачем — важно правило
    # «переносим то, чей срок наступил», а не точность таймера.
    promoted = await queue.NOTIFICATIONS.promote_due(pg_valkey, utcnow().timestamp() + 60, limit=10)
    assert promoted == [notification.id]
    assert await queue.NOTIFICATIONS.depth(pg_valkey) == (1, 0)


async def test_retry_eventually_succeeds(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Уведомление доходит со второй попытки — ради этого и нужны повторы."""
    notification = await _enqueue(pg_session, pg_valkey)
    senders = _Recorder(error=DeliveryError("временный сбой"), fail_times=1)

    await worker.dispatch_batch(pg_session, pg_valkey, senders, policy=POLICY, batch_size=10)
    await queue.NOTIFICATIONS.promote_due(pg_valkey, utcnow().timestamp() + 60, limit=10)
    await worker.dispatch_batch(pg_session, pg_valkey, senders, policy=POLICY, batch_size=10)

    await pg_session.refresh(notification)
    assert notification.status is NotificationStatus.SENT
    assert notification.attempts == 2


async def test_attempts_exhaust_into_dead_letter(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Исчерпав попытки, уведомление попадает в список недоставленных."""
    notification = await _enqueue(pg_session, pg_valkey)
    senders = _Recorder(error=DeliveryError("получатель молчит"))

    for _ in range(POLICY.max_attempts):
        await worker.dispatch_batch(pg_session, pg_valkey, senders, policy=POLICY, batch_size=10)
        await queue.NOTIFICATIONS.promote_due(pg_valkey, utcnow().timestamp() + 600, limit=10)

    await pg_session.refresh(notification)
    assert notification.status is NotificationStatus.DEAD
    assert notification.attempts == POLICY.max_attempts
    assert await queue.NOTIFICATIONS.dead_letters(pg_valkey) == [notification.id]


async def test_permanent_failure_skips_retries(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Окончательный отказ не повторяется.

    Несуществующий адрес не станет существующим через час, а пять попыток лишь
    отложат момент, когда уведомление всё равно окажется недоставленным.
    """
    notification = await _enqueue(pg_session, pg_valkey)
    senders = _Recorder(error=PermanentDeliveryError("Адрес получателя отвергнут"))

    await worker.dispatch_batch(pg_session, pg_valkey, senders, policy=POLICY, batch_size=10)

    await pg_session.refresh(notification)
    assert notification.status is NotificationStatus.DEAD
    assert notification.attempts == 1
    assert await queue.NOTIFICATIONS.depth(pg_valkey) == (0, 0)


async def test_dead_notification_is_kept_for_analysis(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Недоставленное уведомление остаётся в базе вместе с причиной.

    Удалять его — значит скрыть факт, что получатель ничего не узнал.
    """
    notification = await _enqueue(pg_session, pg_valkey)
    await worker.dispatch_batch(
        pg_session,
        pg_valkey,
        _Recorder(error=PermanentDeliveryError("ящик не существует")),
        policy=POLICY,
        batch_size=10,
    )

    stored = await repo.get(pg_session, notification.id)
    assert stored is not None
    assert stored.error is not None
    assert "ящик" in stored.error


# --- Восстановление --------------------------------------------------------- #


async def test_stuck_notification_is_reclaimed(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Уведомление, брошенное умершим воркером, возвращается в очередь.

    Без этого прохода оно осталось бы в состоянии «отправляется» навсегда:
    захват такие записи не выбирает.
    """
    notification = await _enqueue(pg_session, pg_valkey)
    # Воспроизводим ровно то, что делает воркер: вынул идентификатор из очереди,
    # захватил запись — и на этом умер.
    await queue.NOTIFICATIONS.pop_ready(pg_valkey, 10)
    claimed = await repo.claim(pg_session, notification.id)
    assert claimed is not None
    claimed.updated_at = utcnow() - timedelta(hours=1)
    await pg_session.commit()

    moved = await worker.maintain(
        pg_session, pg_valkey, claim_timeout=timedelta(minutes=5), batch_size=10
    )

    assert moved >= 1
    await pg_session.refresh(notification)
    assert notification.status is NotificationStatus.QUEUED
    assert await queue.NOTIFICATIONS.pop_ready(pg_valkey, 10) == [notification.id]


async def test_orphan_row_is_returned_to_queue(pg_session: AsyncSession, pg_valkey: Valkey) -> None:
    """Запись, не попавшая в Valkey, подбирается обслуживанием.

    Между записью в базу и постановкой в очередь нет общей транзакции: Valkey мог
    быть недоступен ровно в этот момент.
    """
    notification = await factories.create_notification(pg_session)
    notification.updated_at = utcnow() - timedelta(hours=1)
    await pg_session.commit()

    await worker.maintain(pg_session, pg_valkey, claim_timeout=timedelta(minutes=5), batch_size=10)

    assert await queue.NOTIFICATIONS.pop_ready(pg_valkey, 10) == [notification.id]


async def test_fresh_notification_is_not_treated_as_orphan(
    pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Только что поставленное уведомление повторно в очередь не добавляется.

    Иначе каждый проход обслуживания удваивал бы содержимое очереди.
    """
    await _enqueue(pg_session, pg_valkey)
    await worker.maintain(pg_session, pg_valkey, claim_timeout=timedelta(minutes=5), batch_size=10)

    ready, _ = await queue.NOTIFICATIONS.depth(pg_valkey)
    assert ready == 1
