"""Запуск и надзор за фоновыми циклами.

Отдельный процесс, а не задачи внутри веб-приложения. Причины три: реплик API
несколько, и каждая запускала бы свой экземпляр воркера; долгая отправка письма
конкурировала бы за событийный цикл с обработкой запросов; масштабируются они
по-разному — воркеру нужен один экземпляр на очередь, API — по нагрузке.

Сбой одного цикла не останавливает остальные: исключение считается и
протоколируется, после чего цикл продолжает работу со следующего прохода.
Падение процесса целиком означало бы, что временная недоступность SMTP-сервера
останавливает ещё и контроль сроков.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

from loguru import logger
from prometheus_client import start_http_server

from app.core import metrics
from app.core.config import settings
from app.core.logging import configure_logging
from app.core.valkey import get_valkey
from app.db.session import SessionLocal
from app.integrations.registry import SenderRegistry
from app.integrations.trackers.registry import SupportedTrackers
from app.workers import automation as automation_worker
from app.workers import embeddings as embeddings_worker
from app.workers import inbox as inbox_worker
from app.workers import ldap_sync as ldap_worker
from app.workers import notifications as notifications_worker
from app.workers import sla as sla_worker
from app.workers import telegram as telegram_worker
from app.workers import trackers as trackers_worker

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


@dataclass(frozen=True, slots=True)
class Loop:
    """Периодическая задача.

    ``step`` возвращает объём выполненной работы. Ненулевой результат означает,
    что очередь не пуста и следующий проход нужно начать немедленно, — иначе
    разбор накопившейся пачки растянулся бы на интервал за уведомление.
    """

    name: str
    interval: float
    step: Callable[[], Awaitable[int]]


async def _sleep_or_stop(stop: asyncio.Event, seconds: float) -> bool:
    """Подождать или прерваться по сигналу остановки. ``True`` — пора выходить.

    Ожидание именно на событии, а не ``asyncio.sleep``: иначе SIGTERM от
    Kubernetes ждал бы окончания паузы, и под уходил бы по таймауту принудительной
    остановки вместо штатного завершения.
    """
    if seconds <= 0:
        # Отдать управление другим циклам, не засыпая: работа ещё есть.
        await asyncio.sleep(0)
        return stop.is_set()
    try:
        async with asyncio.timeout(seconds):
            await stop.wait()
    except TimeoutError:
        return False
    return True


async def run_loop(loop: Loop, stop: asyncio.Event) -> None:
    """Выполнять задачу до сигнала остановки."""
    logger.info(
        "Цикл {name} запущен, интервал {interval} с", name=loop.name, interval=loop.interval
    )
    while not stop.is_set():
        try:
            done = await loop.step()
        except asyncio.CancelledError:
            raise
        except Exception:
            metrics.worker_errors_total.labels(loop=loop.name).inc()
            logger.exception("Цикл {name}: проход завершился ошибкой", name=loop.name)
            # Пауза на полный интервал: при устойчивом отказе — недоступной базе
            # или Valkey — цикл без неё крутился бы вхолостую на полной скорости.
            if await _sleep_or_stop(stop, loop.interval):
                break
            continue

        metrics.worker_iterations_total.labels(loop=loop.name).inc()
        metrics.worker_last_success_timestamp.labels(loop=loop.name).set(time.time())
        if await _sleep_or_stop(stop, 0 if done else loop.interval):
            break

    logger.info("Цикл {name} остановлен", name=loop.name)


async def build_loops(senders: SenderRegistry) -> list[Loop]:
    """Собрать расписание фоновых задач."""
    valkey = get_valkey()
    policy = settings.retry_policy
    # Срок, после которого взятое в работу уведомление считается брошенным.
    claim_timeout = timedelta(seconds=settings.NOTIFY_CLAIM_TIMEOUT_SECONDS)

    async def dispatch() -> int:
        async with SessionLocal() as db:
            return await notifications_worker.dispatch_batch(
                db, valkey, senders, policy=policy, batch_size=settings.NOTIFY_BATCH_SIZE
            )

    async def maintenance() -> int:
        async with SessionLocal() as db:
            await notifications_worker.maintain(
                db, valkey, claim_timeout=claim_timeout, batch_size=settings.NOTIFY_BATCH_SIZE
            )
            await notifications_worker.observe(db, valkey)
        # Всегда ноль: обслуживание идёт строго по расписанию. Ненулевой ответ
        # означал бы «сразу следующий проход», и обслуживание вытеснило бы
        # доставку, ради которой возвращает уведомления в очередь.
        return 0

    async def automation() -> int:
        async with SessionLocal() as db:
            return await automation_worker.run_once(
                db, valkey, batch_size=settings.AUTOMATION_BATCH_SIZE
            )

    async def escalation() -> int:
        async with SessionLocal() as db:
            return await sla_worker.escalate(db, valkey, batch_size=settings.NOTIFY_BATCH_SIZE)

    async def directory_sync() -> int:
        async with SessionLocal() as db:
            await ldap_worker.sync_all(db)
        # Всегда ноль: обход идёт строго по расписанию. Ненулевой ответ означал
        # бы «сразу следующий проход», и синхронизация непрерывно опрашивала бы
        # контроллер домена.
        return 0

    async def inbox() -> int:
        async with SessionLocal() as db:
            report = await inbox_worker.fetch_once(db, valkey)
        # Ненулевой ответ означает «в ящике ещё письма»: пачка ограничена, и
        # ждать минуту ради следующей незачем.
        return report.tickets + report.comments

    trackers = SupportedTrackers(settings)

    async def tracker_operations() -> int:
        async with SessionLocal() as db:
            handled = await trackers_worker.run_batch(
                db, valkey, trackers, policy=policy, batch_size=settings.TRACKER_BATCH_SIZE
            )
            handled += await trackers_worker.maintain(
                db, valkey, batch_size=settings.TRACKER_BATCH_SIZE
            )
        return handled

    loops = [
        Loop("notifications", settings.WORKER_POLL_INTERVAL_SECONDS, dispatch),
        Loop("maintenance", settings.WORKER_MAINTENANCE_INTERVAL_SECONDS, maintenance),
        Loop("sla", settings.WORKER_SLA_INTERVAL_SECONDS, escalation),
        # Рядом с контролем сроков и с тем же интервалом: оба цикла ищут
        # заявки, до которых никто не дотронулся.
        Loop("automation", settings.AUTOMATION_INTERVAL_SECONDS, automation),
        Loop("ldap", settings.LDAP_SYNC_INTERVAL_SECONDS, directory_sync),
        Loop("trackers", settings.TRACKER_POLL_INTERVAL_SECONDS, tracker_operations),
    ]

    # Векторы считаются только при настроенном поставщике: цикл, каждый проход
    # упирающийся в «не настроено», — не работа, а шум в журнале.
    if settings.embeddings_enabled:

        async def embeddings() -> int:
            async with SessionLocal() as db:
                return await embeddings_worker.embed_once(db, valkey)

        loops.append(Loop("embeddings", settings.EMBEDDING_POLL_INTERVAL_SECONDS, embeddings))

    if settings.inbox_enabled:
        loops.append(Loop("inbox", settings.INBOX_POLL_INTERVAL_SECONDS, inbox))

    # Бот поднимается только при настроенном токене: опрашивать несуществующий
    # адрес и писать об этом в журнал каждую секунду — не работа.
    bot = await telegram_worker.build_client()
    if bot is not None:

        async def telegram() -> int:
            async with SessionLocal() as db:
                return await telegram_worker.poll_once(db, valkey, bot)

        # Интервал нулевой: длинный опрос сам держит запрос открытым столько,
        # сколько нужно, и собственная пауза поверх него только добавила бы
        # задержку ответа.
        loops.append(Loop("telegram", 0.05, telegram))

    return loops


def _claim_timeout() -> object:
    """Срок, после которого взятое в работу уведомление считается брошенным."""
    from datetime import timedelta  # noqa: PLC0415

    return timedelta(seconds=settings.NOTIFY_CLAIM_TIMEOUT_SECONDS)


def _install_signal_handlers(stop: asyncio.Event) -> None:
    """Переводить SIGTERM и SIGINT в штатную остановку.

    Без этого Kubernetes завершал бы процесс принудительно, обрывая отправку на
    середине: уведомление осталось бы в состоянии «отправляется» до истечения
    срока и ушло бы повторно.
    """
    loop = asyncio.get_running_loop()
    for received in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(received, stop.set)


async def main() -> None:
    """Запустить все фоновые циклы и дождаться сигнала остановки."""
    configure_logging()
    if settings.METRICS_ENABLED:
        # Собственный порт: воркер не обслуживает HTTP-API, но без /metrics его
        # отказ незаметен — приём заявок продолжает работать, а письма молча
        # перестают уходить.
        start_http_server(settings.WORKER_METRICS_PORT, registry=metrics.REGISTRY)
        logger.info("Метрики воркера на порту {port}", port=settings.WORKER_METRICS_PORT)

    stop = asyncio.Event()
    _install_signal_handlers(stop)

    senders = SenderRegistry(settings)
    try:
        async with asyncio.TaskGroup() as group:
            for loop in await build_loops(senders):
                group.create_task(run_loop(loop, stop), name=f"worker:{loop.name}")
    finally:
        await senders.aclose()
        logger.info("Воркер завершил работу")


def run() -> int:
    """Точка входа команды ``helpdesk worker``."""
    asyncio.run(main())
    return 0
