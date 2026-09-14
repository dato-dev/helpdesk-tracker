"""Метрики Prometheus (ARCH-04).

Набор построен по методике RED: для каждого эндпоинта — частота запросов
(Rate), доля ошибок (Errors) и распределение длительности (Duration). Их
достаточно, чтобы увидеть деградацию сервиса; счётчики предметной области
отвечают уже на вопрос «что именно происходит с заявками».

Метки выбраны так, чтобы не порождать неограниченное число временных рядов:
берётся шаблон маршрута (``/api/v1/tickets/{ticket_id}``), а не фактический
путь. Иначе каждая заявка заводила бы отдельный ряд, и хранилище метрик
разрослось бы линейно числу заявок.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, multiprocess

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

# Границы гистограммы в секундах. Плотные значения до секунды: там лежит
# основная масса запросов и там же видна деградация; дальше — грубее.
_LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)

REGISTRY = CollectorRegistry()

# --- RED --------------------------------------------------------------------- #

http_requests_total = Counter(
    "helpdesk_http_requests_total",
    "Число обработанных HTTP-запросов",
    labelnames=("method", "endpoint", "status"),
    registry=REGISTRY,
)

http_request_duration_seconds = Histogram(
    "helpdesk_http_request_duration_seconds",
    "Длительность обработки HTTP-запроса",
    labelnames=("method", "endpoint"),
    buckets=_LATENCY_BUCKETS,
    registry=REGISTRY,
)

http_requests_in_progress = Gauge(
    "helpdesk_http_requests_in_progress",
    "Число запросов, обрабатываемых прямо сейчас",
    labelnames=("method", "endpoint"),
    registry=REGISTRY,
)

# --- Пул подключений к базе -------------------------------------------------- #
# Исчерпание пула проявляется как рост задержек без роста нагрузки — по одним
# только RED-метрикам причину не отличить от медленной базы.

db_pool_connections = Gauge(
    "helpdesk_db_pool_connections",
    "Состояние пула подключений к PostgreSQL",
    labelnames=("state",),
    registry=REGISTRY,
)

# --- Предметная область ------------------------------------------------------ #

tickets_created_total = Counter(
    "helpdesk_tickets_created_total",
    "Число созданных заявок",
    labelnames=("priority",),
    registry=REGISTRY,
)

tickets_from_channel_total = Counter(
    "helpdesk_tickets_from_channel_total",
    "Число заявок, заведённых внешним каналом приёма",
    labelnames=("source",),
    registry=REGISTRY,
)

tracker_events_total = Counter(
    "helpdesk_tracker_events_total",
    "Число разобранных вебхуков трекеров задач",
    labelnames=("kind", "outcome"),
    registry=REGISTRY,
)

tracker_operations_total = Counter(
    "helpdesk_tracker_operations_total",
    "Число выполненных операций в трекерах задач",
    labelnames=("kind", "result"),
    registry=REGISTRY,
)

triage_suggestions_total = Counter(
    "helpdesk_triage_suggestions_total",
    "Число решений классификатора при разборе новой заявки",
    # `applied` — категория проставлена, `declined` — уверенности не хватило и
    # решение оставлено человеку. Их отношение и есть покрытие классификатора:
    # доля applied, упавшая после смены справочника категорий, видна сразу.
    labelnames=("outcome",),
    registry=REGISTRY,
)

llm_requests_total = Counter(
    "helpdesk_llm_requests_total",
    "Число обращений к генеративной модели",
    # `kind` — черновик или сводка, `outcome` — получилось, отказ поставщика
    # или упёрлись в лимит сотрудника. По этой метрике считают расход: модель
    # вызывается только нажатием кнопки, и её рост — это рост счёта.
    labelnames=("kind", "outcome"),
    registry=REGISTRY,
)

automation_runs_total = Counter(
    "helpdesk_automation_runs_total",
    "Число срабатываний правил автоматизации",
    # Метка — вид триггера, а не название правила: правил заводят десятки, и
    # каждое завело бы отдельный временной ряд.
    labelnames=("trigger",),
    registry=REGISTRY,
)

ticket_status_transitions_total = Counter(
    "helpdesk_ticket_status_transitions_total",
    "Число переходов заявки между статусами",
    labelnames=("from_status", "to_status"),
    registry=REGISTRY,
)

sla_breaches_total = Counter(
    "helpdesk_sla_breaches_total",
    "Число зафиксированных нарушений срока SLA",
    labelnames=("kind",),
    registry=REGISTRY,
)

notifications_queue_depth = Gauge(
    "helpdesk_notifications_queue_depth",
    "Число уведомлений, ожидающих отправки",
    registry=REGISTRY,
)

# --- Доставка уведомлений (M10) ---------------------------------------------- #
# Канал в метке, а не получатель: получателей столько же, сколько
# пользователей, и каждый завёл бы отдельный временной ряд.

notifications_sent_total = Counter(
    "helpdesk_notifications_sent_total",
    "Число доставленных уведомлений",
    labelnames=("channel",),
    registry=REGISTRY,
)

notifications_failed_total = Counter(
    "helpdesk_notifications_failed_total",
    "Число неудачных попыток доставки",
    labelnames=("channel", "outcome"),
    registry=REGISTRY,
)

notification_delivery_seconds = Histogram(
    "helpdesk_notification_delivery_seconds",
    "Длительность попытки доставки уведомления",
    labelnames=("channel",),
    buckets=_LATENCY_BUCKETS,
    registry=REGISTRY,
)

# Очередь недоставленных. Растущее значение означает, что внешняя система
# недоступна дольше, чем рассчитана политика повторов, и сообщения потеряны для
# получателя — их придётся разбирать вручную.
notifications_dead_total = Gauge(
    "helpdesk_notifications_dead_total",
    "Число уведомлений, исчерпавших попытки доставки",
    registry=REGISTRY,
)

sla_escalations_total = Counter(
    "helpdesk_sla_escalations_total",
    "Число эскалаций по нарушенным срокам SLA",
    labelnames=("kind",),
    registry=REGISTRY,
)

# --- Фоновые задачи ---------------------------------------------------------- #
# Воркер не обслуживает HTTP, поэтому по RED-метрикам его отказ не виден:
# приём заявок продолжает работать, а письма просто перестают уходить.

worker_iterations_total = Counter(
    "helpdesk_worker_iterations_total",
    "Число проходов фонового цикла",
    labelnames=("loop",),
    registry=REGISTRY,
)

worker_errors_total = Counter(
    "helpdesk_worker_errors_total",
    "Число проходов фонового цикла, завершившихся ошибкой",
    labelnames=("loop",),
    registry=REGISTRY,
)

# Отметка времени последнего успешного прохода. Именно она отвечает на вопрос
# «воркер жив?»: счётчик проходов растёт и при цикле, который падает на каждой
# итерации, а эта метрика в такой ситуации замирает.
worker_last_success_timestamp = Gauge(
    "helpdesk_worker_last_success_timestamp",
    "Время последнего успешного прохода фонового цикла (unix)",
    labelnames=("loop",),
    registry=REGISTRY,
)

auth_failures_total = Counter(
    "helpdesk_auth_failures_total",
    "Число неуспешных попыток аутентификации",
    labelnames=("reason",),
    registry=REGISTRY,
)


def observe_db_pool(engine: AsyncEngine) -> None:
    """Снять текущее состояние пула подключений.

    Вызывается при сборе метрик: держать отдельный таймер ради значения,
    доступного мгновенно, незачем.
    """
    pool = engine.pool
    # QueuePool отдаёт эти счётчики; у NullPool в тестах их нет.
    for state, getter in (
        ("in_use", getattr(pool, "checkedout", None)),
        ("idle", getattr(pool, "checkedin", None)),
        ("overflow", getattr(pool, "overflow", None)),
    ):
        if not callable(getter):
            continue
        value = getter()
        # QueuePool.overflow() отсчитывается от -pool_size и до исчерпания пула
        # отрицателен. На графике это читается как ошибка, поэтому наружу
        # отдаётся число фактически созданных сверх пула подключений.
        db_pool_connections.labels(state=state).set(max(0, value) if state == "overflow" else value)


def build_registry() -> CollectorRegistry:
    """Вернуть реестр для отдачи метрик.

    В многопроцессном режиме (несколько воркеров uvicorn) значения собираются
    из общих файлов: иначе Prometheus получал бы данные случайного воркера, а
    счётчики скакали бы вниз при каждом опросе.
    """
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        # MultiProcessCollector в prometheus-client не аннотирован.
        multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
        return registry
    return REGISTRY
