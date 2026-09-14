"""Воркер доставки уведомлений (ARCH-06).

Три обязанности, разнесённые по разным проходам:

* **доставка** — забрать готовые уведомления и отправить;
* **обслуживание** — вернуть в очередь отложенные, у которых наступило время
  повтора, и зависшие, чей обработчик умер;
* **учёт** — обновить метрики глубины очереди и числа недоставленных.

Разнесены потому, что частота у них разная: доставка идёт непрерывно,
обслуживание — раз в несколько секунд, и совмещать их означало бы либо
опрашивать базу на каждое письмо, либо задерживать письма ради обслуживания.
"""

from __future__ import annotations

import json
import random
import time
from datetime import timedelta
from typing import TYPE_CHECKING

from loguru import logger

from app.core import metrics
from app.core.clock import utcnow
from app.domain.notifications import NotificationChannel, NotificationStatus
from app.domain.retry import is_exhausted
from app.domain.retry import retry_delay as compute_retry_delay
from app.integrations.base import Delivery, DeliveryError, PermanentDeliveryError
from app.repositories import notifications as repo
from app.repositories import webhooks as webhooks_repo
from app.services import queue

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import Notification
    from app.domain.retry import RetryPolicy
    from app.integrations.base import SenderResolver

# Источник разброса задержек. SystemRandom, а не обычный Random: разброс здесь
# не влияет на безопасность, но общий генератор с фиксированным зерном сделал бы
# повторы всех реплик синхронными — ровно то, от чего разброс и защищает.
_random = random.SystemRandom()

# Текст ошибки, попадающий в базу, обрезается: сообщение внешней системы может
# быть страницей HTML, а в колонке нужен признак причины, а не её копия.
_ERROR_LIMIT = 500


def _decode_email(notification: Notification) -> tuple[str, str]:
    """Достать тему и текст письма из полезной нагрузки."""
    try:
        document = json.loads(notification.payload)
        return str(document["subject"]), str(document["body"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise PermanentDeliveryError("Полезная нагрузка письма испорчена") from exc


async def build_delivery(db: AsyncSession, notification: Notification) -> Delivery:
    """Собрать единицу доставки из строки очереди.

    Отсюда же берётся секрет подписи: он живёт в подписке, а не в уведомлении, —
    иначе ротация секрета не подействовала бы на уже поставленные в очередь
    сообщения.
    """
    if notification.recipient is None:
        raise PermanentDeliveryError("У уведомления не указан получатель")

    if notification.channel is NotificationChannel.EMAIL:
        subject, body = _decode_email(notification)
        return Delivery(
            delivery_id=notification.id,
            channel=notification.channel,
            recipient=notification.recipient,
            subject=subject,
            body=body,
            event=notification.event_type,
        )

    secret: str | None = None
    if notification.channel is NotificationChannel.WEBHOOK:
        if notification.webhook_endpoint_id is None:
            raise PermanentDeliveryError("Уведомление webhook не связано с подпиской")
        endpoint = await webhooks_repo.get(db, notification.webhook_endpoint_id)
        if endpoint is None or not endpoint.is_active:
            raise PermanentDeliveryError("Подписка удалена или отключена")
        secret = endpoint.secret

    return Delivery(
        delivery_id=notification.id,
        channel=notification.channel,
        recipient=notification.recipient,
        subject=str(notification.event_type or ""),
        body=notification.payload,
        event=notification.event_type,
        secret=secret,
    )


async def _fail(
    db: AsyncSession,
    valkey: Valkey,
    notification: Notification,
    *,
    policy: RetryPolicy,
    reason: str,
    retryable: bool,
) -> None:
    """Разобрать неудачную попытку: отложить повтор либо признать недоставленным."""
    channel = str(notification.channel)
    error = reason[:_ERROR_LIMIT]

    if retryable and not is_exhausted(policy, notification.attempts):
        # attempts уже увеличен при захвате, поэтому задержка считается для
        # следующей по счёту попытки.
        delay = compute_retry_delay(policy, notification.attempts + 1, rand=_random.random())
        ready_at = utcnow().timestamp() + delay
        await repo.mark_retry(
            db,
            notification,
            next_attempt_at=utcnow() + timedelta(seconds=delay),
            error=error,
        )
        await queue.NOTIFICATIONS.schedule(valkey, notification.id, ready_at)
        metrics.notifications_failed_total.labels(channel=channel, outcome="retry").inc()
        logger.warning(
            "Уведомление #{id} не доставлено, повтор через {delay:.0f} с: {reason}",
            id=notification.id,
            delay=delay,
            reason=error,
        )
        return

    await repo.mark_dead(db, notification, error=error)
    await queue.NOTIFICATIONS.mark_dead(valkey, notification.id)
    metrics.notifications_failed_total.labels(channel=channel, outcome="dead").inc()
    logger.error(
        "Уведомление #{id} признано недоставляемым после {attempts} попыток: {reason}",
        id=notification.id,
        attempts=notification.attempts,
        reason=error,
    )


async def deliver(
    db: AsyncSession,
    valkey: Valkey,
    senders: SenderResolver,
    notification: Notification,
    *,
    policy: RetryPolicy,
) -> bool:
    """Выполнить одну попытку доставки. Возвращает признак успеха."""
    channel = str(notification.channel)
    started = time.perf_counter()
    try:
        delivery = await build_delivery(db, notification)
        await senders.resolve(notification.channel).send(delivery)
    except PermanentDeliveryError as exc:
        await _fail(db, valkey, notification, policy=policy, reason=str(exc), retryable=False)
        return False
    except DeliveryError as exc:
        await _fail(db, valkey, notification, policy=policy, reason=str(exc), retryable=True)
        return False
    except Exception as exc:
        # Непредусмотренная ошибка отправителя. Повторяем: причина может быть
        # временной, а решение «не повторять» здесь было бы догадкой.
        logger.exception("Уведомление #{id}: непредвиденная ошибка отправки", id=notification.id)
        await _fail(
            db,
            valkey,
            notification,
            policy=policy,
            reason=f"Непредвиденная ошибка: {type(exc).__name__}",
            retryable=True,
        )
        return False
    finally:
        metrics.notification_delivery_seconds.labels(channel=channel).observe(
            time.perf_counter() - started
        )

    await repo.mark_sent(db, notification)
    metrics.notifications_sent_total.labels(channel=channel).inc()
    logger.info(
        "Уведомление #{id} доставлено ({channel}) с попытки {attempts}",
        id=notification.id,
        channel=channel,
        attempts=notification.attempts,
    )
    return True


async def dispatch_batch(
    db: AsyncSession,
    valkey: Valkey,
    senders: SenderResolver,
    *,
    policy: RetryPolicy,
    batch_size: int,
) -> int:
    """Обработать пачку готовых уведомлений. Возвращает число попыток."""
    identifiers = await queue.NOTIFICATIONS.pop_ready(valkey, batch_size)
    handled = 0
    for identifier in identifiers:
        notification = await repo.claim(db, identifier)
        if notification is None:
            # Уже обработано или занято другой репликой — штатный исход при
            # доставке «хотя бы один раз».
            continue
        await deliver(db, valkey, senders, notification, policy=policy)
        handled += 1
    return handled


async def maintain(
    db: AsyncSession,
    valkey: Valkey,
    *,
    claim_timeout: timedelta,
    batch_size: int,
) -> int:
    """Вернуть в очередь отложенные, зависшие и осиротевшие уведомления."""
    promoted = await queue.NOTIFICATIONS.promote_due(valkey, utcnow().timestamp(), batch_size)

    reclaimed = await repo.reclaim_stuck(db, claim_timeout=claim_timeout)
    if reclaimed:
        await queue.NOTIFICATIONS.push_ready(valkey, reclaimed)
        logger.warning("Возвращено в очередь зависших уведомлений: {count}", count=len(reclaimed))

    # Строки, записанные в базу, но не попавшие в Valkey: в момент постановки он
    # был недоступен. Повторная постановка безопасна — захват отсеет дубли.
    orphans = await repo.pending_ids(db, stale_after=claim_timeout, limit=batch_size)
    if orphans:
        await queue.NOTIFICATIONS.push_ready(valkey, orphans)
        logger.warning("Возвращено в очередь потерянных уведомлений: {count}", count=len(orphans))

    return len(promoted) + len(reclaimed) + len(orphans)


async def observe(db: AsyncSession, valkey: Valkey) -> None:
    """Снять метрики очереди.

    Делает это воркер, а не эндпоинт ``/metrics`` приложения: длина списка в
    Valkey — состояние очереди, а не запроса, и опрашивать её на каждый скрейп
    каждой реплики API незачем.
    """
    ready, delayed = await queue.NOTIFICATIONS.depth(valkey)
    metrics.notifications_queue_depth.set(ready + delayed)
    metrics.notifications_dead_total.set(await repo.count_by_status(db, NotificationStatus.DEAD))
