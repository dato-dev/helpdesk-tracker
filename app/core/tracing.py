"""Распределённая трассировка через OpenTelemetry (ARCH-04).

Трасса отвечает на вопрос, которого не покрывают ни логи, ни метрики: на что
именно ушло время конкретного запроса. Метрика показывает, что 95-й перцентиль
вырос; трасса — что вырос он из-за одного запроса к базе.

Экспорт включается только при заданном адресе коллектора. Иначе приложение
пыталось бы отправлять пакеты в никуда и ждать таймаута на каждом запросе — на
машине разработчика коллектора обычно нет.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from app.core.config import settings

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.ext.asyncio import AsyncEngine


def is_enabled() -> bool:
    """Проверить, настроен ли экспорт трасс."""
    return bool(settings.OTEL_EXPORTER_OTLP_ENDPOINT)


def configure_tracing(app: FastAPI, engine: AsyncEngine) -> None:
    """Подключить трассировку HTTP-запросов и обращений к базе.

    ``ParentBased``: решение о записи принимает первый сервис в цепочке, а
    остальные ему следуют. Без этого трасса рвалась бы — часть спанов
    записалась бы, часть нет, и восстановить полный путь запроса стало бы
    невозможно.
    """
    if not is_enabled():
        logger.info("Трассировка отключена: OTEL_EXPORTER_OTLP_ENDPOINT не задан")
        return

    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": settings.SERVICE_NAME,
                "deployment.environment": settings.ENVIRONMENT,
            }
        ),
        sampler=ParentBased(TraceIdRatioBased(settings.OTEL_TRACES_SAMPLER_RATIO)),
    )
    # Пакетная отправка: спаны копятся в буфере и уходят фоном, поэтому
    # недоступность коллектора не задерживает обработку запроса.
    provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.OTEL_EXPORTER_OTLP_ENDPOINT))
    )
    trace.set_tracer_provider(provider)

    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor  # noqa: PLC0415
    from opentelemetry.instrumentation.sqlalchemy import (  # noqa: PLC0415
        SQLAlchemyInstrumentor,
    )

    FastAPIInstrumentor.instrument_app(
        app,
        # Метрики и пробы опрашиваются постоянно и трассы не несут смысла, а
        # объём создают заметный.
        excluded_urls=f"{settings.METRICS_PATH},/health.*",
    )
    # Инструментируется синхронный движок под асинхронным: обёртка перехватывает
    # выполнение запроса на уровне, общем для обоих режимов.
    SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)

    logger.info(
        "Трассировка включена",
        endpoint=settings.OTEL_EXPORTER_OTLP_ENDPOINT,
        ratio=settings.OTEL_TRACES_SAMPLER_RATIO,
    )
