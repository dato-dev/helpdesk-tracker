"""Служебные эндпоинты: пробы состояния и метрики.

Раньше существовал единственный ``/health``, возвращавший ``{"status": "ok"}``
безусловно. При недоступной базе проба оставалась зелёной, и Kubernetes
продолжал слать трафик в неработающий под (ARCH-05).
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Literal

from fastapi import APIRouter, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel
from sqlalchemy import text

from app.core import metrics
from app.core.config import settings
from app.core.deps import DbDep, ValkeyDep
from app.db.session import engine
from app.repositories import reference as reference_repo

router = APIRouter()

# Проба не должна висеть: Kubernetes ждёт ответа ограниченное время, и
# зависшая проверка эквивалентна отказу, но диагностируется хуже.
_PROBE_TIMEOUT_SECONDS = 2.0


class LivenessOut(BaseModel):
    """Ответ пробы живости."""

    status: Literal["ok"]


class ReadinessOut(BaseModel):
    """Ответ пробы готовности с разбивкой по зависимостям."""

    status: Literal["ok", "degraded"]
    checks: dict[str, str]


@router.get(
    "/health/live",
    response_model=LivenessOut,
    operation_id="healthLive",
    summary="Проба живости",
    tags=["service"],
)
async def liveness() -> LivenessOut:
    """Проверить, что процесс жив и обслуживает запросы.

    Зависимости здесь намеренно не проверяются: перезапуск пода не восстановит
    упавшую базу, а лишь оборвёт обработку текущих запросов.
    """
    return LivenessOut(status="ok")


async def _check_database(db: DbDep) -> str:
    """Выполнить простейший запрос к базе."""
    await asyncio.wait_for(db.execute(text("SELECT 1")), timeout=_PROBE_TIMEOUT_SECONDS)
    return "ok"


async def _check_valkey(valkey: ValkeyDep) -> str:
    """Проверить отклик Valkey."""
    await asyncio.wait_for(valkey.ping(), timeout=_PROBE_TIMEOUT_SECONDS)
    return "ok"


@router.get(
    "/health/ready",
    response_model=ReadinessOut,
    operation_id="healthReady",
    summary="Проба готовности",
    tags=["service"],
    responses={503: {"model": ReadinessOut, "description": "Зависимости недоступны"}},
)
async def readiness(db: DbDep, valkey: ValkeyDep, response: Response) -> ReadinessOut:
    """Проверить готовность обслуживать запросы.

    Проверяются обе зависимости, даже если первая уже отказала: инженеру нужна
    полная картина, а не первая же ошибка. При отказе возвращается 503 —
    Kubernetes выводит под из балансировки, не перезапуская его.
    """
    checks: dict[str, str] = {}

    for name, probe in (("postgresql", _check_database(db)), ("valkey", _check_valkey(valkey))):
        try:
            checks[name] = await probe
        except (TimeoutError, Exception) as exc:
            # Текст исключения обрезается: наружу не должны уходить строки
            # подключения и внутренние адреса.
            checks[name] = f"error: {type(exc).__name__}"

    healthy = all(value == "ok" for value in checks.values())
    if not healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return ReadinessOut(status="ok" if healthy else "degraded", checks=checks)


@router.get(
    settings.METRICS_PATH,
    operation_id="metrics",
    summary="Метрики Prometheus",
    tags=["service"],
    include_in_schema=False,
)
async def prometheus_metrics(db: DbDep) -> Response:
    """Отдать метрики в формате Prometheus.

    Эндпоинт исключён из схемы OpenAPI: он не часть прикладного API, и клиенту
    фронтенда метод для него не нужен.

    Значения, доступные мгновенно — состояние пула и глубина очереди, — снимаются
    здесь же: отдельный таймер ради них не нужен.
    """
    metrics.observe_db_pool(engine)
    with contextlib.suppress(Exception):
        # Сбор метрик не должен падать из-за недоступной базы: остальные
        # значения по-прежнему нужны, а отказ базы виден по /health/ready.
        metrics.notifications_queue_depth.set(await reference_repo.count_queued_notifications(db))
    return Response(generate_latest(metrics.build_registry()), media_type=CONTENT_TYPE_LATEST)
