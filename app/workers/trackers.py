"""Воркер операций в трекерах задач (M12).

Расписание и разбор отказов; что именно делать с заявкой — в
``services.trackers``, а как говорить с конкретным трекером — в
``integrations.trackers``.

Отличие от воркера уведомлений одно, но существенное: повторно отправленное
письмо — безобидный дубль, повторно созданная задача — вторая задача. Поэтому
создание идёт по якорю-связи и через поиск уже существующей задачи, а не просто
«попробуем ещё раз» (ADR-0012).
"""

from __future__ import annotations

import json
import random
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.core import metrics
from app.core.clock import utcnow
from app.domain import trackers as domain
from app.domain.retry import is_exhausted
from app.domain.retry import retry_delay as compute_retry_delay
from app.domain.trackers import OperationKind, OperationStatus
from app.integrations.trackers.base import PermanentTrackerError, TrackerError
from app.repositories import trackers as repo
from app.services import queue
from app.services import trackers as service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import TicketLink, TrackerConnection, TrackerOperation
    from app.domain.retry import RetryPolicy
    from app.integrations.trackers.base import IssueTracker, TrackerResolver

# Системный источник случайности: разброс повторов не должен быть
# предсказуемым по времени старта процесса.
_random = random.SystemRandom()

_ERROR_LIMIT = 500

# Сколько операция может провисеть в работе, прежде чем считать её брошенной.
# Воркер мог умереть между захватом и записью исхода.
CLAIM_TIMEOUT = timedelta(minutes=10)


async def _create_issue(
    db: AsyncSession,
    tracker: IssueTracker,
    link: TicketLink,
    payload: dict[str, Any],
) -> None:
    """Завести задачу по заявке.

    Три рубежа против второй задачи, и каждый нужен: связь уже могла получить
    идентификатор при прошлой попытке; задача могла быть создана, а ответ —
    потеряться (её находит поиск по ссылке); и только если не нашлось ничего,
    задача создаётся.
    """
    if link.external_id is not None:
        return

    reference = domain.search_query(link.ticket_id)
    issue = await tracker.find_issue(reference)
    if issue is None:
        issue = await tracker.create_issue(
            title=domain.issue_title(link.ticket_id, str(payload.get("subject", ""))),
            body=domain.issue_body(
                link.ticket_id,
                str(payload.get("body", "")),
                str(payload.get("url", "")),
            ),
        )
    else:
        logger.warning(
            "Трекер: задача по заявке #{ticket_id} уже существует, связь восстановлена",
            ticket_id=link.ticket_id,
        )

    await repo.attach_issue(
        db,
        link,
        external_id=issue.external_id,
        url=issue.url,
        title=issue.title,
        state=issue.state,
    )


async def _add_comment(
    db: AsyncSession,
    tracker: IssueTracker,
    connection: TrackerConnection,
    link: TicketLink,
    payload: dict[str, Any],
) -> None:
    """Отправить комментарий в задачу."""
    if link.external_id is None:
        raise PermanentTrackerError("Задача ещё не создана")

    comment_id = await tracker.add_comment(link.external_id, str(payload.get("body", "")))
    # Запоминаем до того, как трекер успеет прислать вебхук о нашем же
    # комментарии: иначе он вернётся и заведётся у нас вторично.
    await service.remember_comment(db, connection.id, comment_id)


async def _close_issue(
    db: AsyncSession,
    tracker: IssueTracker,
    link: TicketLink,
    payload: dict[str, Any],
) -> None:
    """Закрыть задачу."""
    if link.external_id is None:
        raise PermanentTrackerError("Задача ещё не создана")

    comment = payload.get("comment")
    issue = await tracker.close_issue(link.external_id, str(comment) if comment else None)
    await repo.update_state(db, link, issue.state)


async def execute(
    db: AsyncSession,
    valkey: Valkey,
    trackers: TrackerResolver,
    operation: TrackerOperation,
    *,
    policy: RetryPolicy,
) -> None:
    """Выполнить одну операцию, разобрав исход."""
    link = await repo.get_link(db, operation.link_id)
    if link is None:
        await repo.finish(db, operation, OperationStatus.DEAD, error="Связь удалена")
        return

    connection = await repo.get_connection(db, link.connection_id)
    if connection is None or not connection.is_active:
        await repo.finish(db, operation, OperationStatus.DEAD, error="Трекер отключён")
        return

    payload: dict[str, Any] = json.loads(operation.payload)
    kind = str(connection.kind)

    try:
        tracker = trackers.resolve(connection)
        if operation.kind is OperationKind.CREATE_ISSUE:
            await _create_issue(db, tracker, link, payload)
        elif operation.kind is OperationKind.ADD_COMMENT:
            await _add_comment(db, tracker, connection, link, payload)
        else:
            await _close_issue(db, tracker, link, payload)
    except TrackerError as exc:
        retryable = not isinstance(exc, PermanentTrackerError)
        await _fail(db, valkey, operation, policy=policy, reason=str(exc), retryable=retryable)
        metrics.tracker_operations_total.labels(kind=kind, result="error").inc()
        return

    await repo.finish(db, operation, OperationStatus.DONE)
    metrics.tracker_operations_total.labels(kind=kind, result="done").inc()


async def _fail(
    db: AsyncSession,
    valkey: Valkey,
    operation: TrackerOperation,
    *,
    policy: RetryPolicy,
    reason: str,
    retryable: bool,
) -> None:
    """Отложить повтор либо признать операцию невыполнимой."""
    error = reason[:_ERROR_LIMIT]

    if retryable and not is_exhausted(policy, operation.attempts):
        # attempts уже увеличен при захвате, поэтому задержка считается для
        # следующей по счёту попытки.
        delay = compute_retry_delay(policy, operation.attempts + 1, rand=_random.random())
        await repo.finish(
            db,
            operation,
            OperationStatus.ERROR,
            error=error,
            next_attempt_at=utcnow() + timedelta(seconds=delay),
        )
        await queue.TRACKERS.schedule(valkey, operation.id, utcnow().timestamp() + delay)
        logger.warning(
            "Операция #{id} не выполнена, повтор через {delay:.0f} с: {reason}",
            id=operation.id,
            delay=delay,
            reason=error,
        )
        return

    await repo.finish(db, operation, OperationStatus.DEAD, error=error)
    await queue.TRACKERS.mark_dead(valkey, operation.id)
    logger.error(
        "Операция #{id} признана невыполнимой после {attempts} попыток: {reason}",
        id=operation.id,
        attempts=operation.attempts,
        reason=error,
    )


async def run_batch(
    db: AsyncSession,
    valkey: Valkey,
    trackers: TrackerResolver,
    *,
    policy: RetryPolicy,
    batch_size: int,
) -> int:
    """Обработать пачку готовых операций. Возвращает число попыток."""
    identifiers = await queue.TRACKERS.pop_ready(valkey, batch_size)
    handled = 0
    for identifier in identifiers:
        operation = await repo.claim(db, identifier)
        if operation is None:
            # Уже выполнено или занято другой репликой — штатный исход.
            continue
        await execute(db, valkey, trackers, operation, policy=policy)
        handled += 1
    return handled


async def maintain(db: AsyncSession, valkey: Valkey, *, batch_size: int) -> int:
    """Вернуть в очередь отложенные и зависшие операции."""
    promoted = await queue.TRACKERS.promote_due(valkey, utcnow().timestamp(), batch_size)

    stale = await repo.stale_running(db, utcnow() - CLAIM_TIMEOUT)
    if stale:
        await repo.reset_to_queued(db, stale)
        await queue.TRACKERS.push_ready(valkey, stale)
        logger.warning("Возвращено в очередь зависших операций: {count}", count=len(stale))

    return len(promoted) + len(stale)


__all__ = ["CLAIM_TIMEOUT", "execute", "maintain", "run_batch"]
