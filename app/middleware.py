"""HTTP-middleware приложения."""

from __future__ import annotations

import time
import uuid
from functools import lru_cache
from typing import TYPE_CHECKING

from fastapi.middleware.cors import CORSMiddleware
from loguru import logger
from starlette.middleware.base import BaseHTTPMiddleware

from app.core import metrics
from app.core.config import settings
from app.core.context import request_context
from app.core.routing import build_endpoint_index, match_endpoint

if TYPE_CHECKING:
    import re
    from collections.abc import Awaitable, Callable

    from fastapi import FastAPI
    from starlette.requests import Request
    from starlette.responses import Response

REQUEST_ID_HEADER = "X-Request-ID"

# Пути, для которых журнал доступа не ведётся: их опрашивают Prometheus и
# Kubernetes несколько раз в секунду, и записи о них вытеснили бы полезные.
_QUIET_PATHS = frozenset({"/health/live", "/health/ready"})


def _endpoint_label(request: Request) -> str:
    """Вернуть шаблон маршрута для метки метрики.

    Именно шаблон, а не фактический путь: ``/api/v1/tickets/{ticket_id}`` даёт
    один временной ряд, тогда как ``/api/v1/tickets/17`` заводил бы отдельный
    ряд на каждую заявку и разносил бы хранилище метрик.

    ``scope["route"].path`` для этого не годится: с FastAPI 0.141 он содержит
    путь внутри роутера, без префикса включения, поэтому все списочные
    эндпоинты получили бы общую метку ``/``. Соответствие берётся из индекса,
    собранного обходом дерева маршрутов (см. app.core.routing).
    """
    matched = match_endpoint(_endpoint_index(request.app), request.url.path)
    if matched is not None:
        return matched
    # Запрос не совпал ни с одним маршрутом: сводим все такие в одну метку,
    # иначе сканер путей создаст ряд на каждый несуществующий URL.
    return "unmatched"


@lru_cache(maxsize=4)
def _endpoint_index(app: FastAPI) -> list[tuple[re.Pattern[str], str]]:
    """Индекс шаблонов маршрутов; строится один раз на приложение."""
    return build_endpoint_index(app)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Присвоить запросу идентификатор, записать журнал доступа и метрики.

    Идентификатор берётся из заголовка, если его прислал вызывающий: так
    цепочка вызовов между сервисами остаётся сшитой. Возвращается в ответе,
    чтобы пользователь мог назвать его в обращении в поддержку, а инженер — по
    нему найти лог, трассу и метрику.
    """

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Обработать запрос, обвязав его контекстом и измерениями."""
        incoming = request.headers.get(REQUEST_ID_HEADER, "").strip()
        # Чужое значение не должно попадать в логи неограниченной длины и с
        # произвольным содержимым, поэтому принимается только разумный размер.
        request_id = incoming[:64] if incoming else uuid.uuid4().hex

        with request_context(request_id):
            return await self._handle(request, call_next, request_id)

    async def _handle(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
        request_id: str,
    ) -> Response:
        """Обработать запрос внутри установленного контекста."""
        method = request.method
        started = time.perf_counter()
        status_code = 500

        try:
            response = await call_next(request)
            status_code = response.status_code
        except Exception:
            # Исключение до обработчика ошибок: фиксируем и пробрасываем, иначе
            # запрос исчезнет из метрик, а причина — из логов.
            elapsed = time.perf_counter() - started
            endpoint = _endpoint_label(request)
            self._record(method, endpoint, status_code, elapsed)
            logger.exception(
                "Необработанная ошибка при обработке запроса",
                method=method,
                path=request.url.path,
                endpoint=endpoint,
            )
            raise

        elapsed = time.perf_counter() - started
        endpoint = _endpoint_label(request)
        self._record(method, endpoint, status_code, elapsed)
        response.headers[REQUEST_ID_HEADER] = request_id

        if request.url.path not in _QUIET_PATHS:
            logger.info(
                "{method} {path} -> {status} за {duration_ms:.1f} мс",
                method=method,
                path=request.url.path,
                status=status_code,
                duration_ms=elapsed * 1000,
            )

        return response

    @staticmethod
    def _record(method: str, endpoint: str, status: int, elapsed: float) -> None:
        """Учесть запрос в метриках RED."""
        if not settings.METRICS_ENABLED:
            return
        metrics.http_requests_total.labels(
            method=method, endpoint=endpoint, status=str(status)
        ).inc()
        metrics.http_request_duration_seconds.labels(method=method, endpoint=endpoint).observe(
            elapsed
        )


def register_middleware(app: FastAPI) -> None:
    """Подключить middleware приложения.

    Порядок обратный порядку регистрации: CORS добавляется последним и
    оказывается снаружи, чтобы браузер получил заголовки даже на ответе,
    сформированном обработчиком ошибок.
    """
    app.add_middleware(RequestContextMiddleware)

    # Origin'ы задаются явным списком. Прежняя конфигурация подставляла "*" при
    # пустом значении, что вместе с allow_credentials=True открывало API любому
    # источнику и одновременно нарушало спецификацию CORS (SEC-04).
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", REQUEST_ID_HEADER],
        # Заголовок бесполезен, если браузерный код не может его прочитать.
        expose_headers=[REQUEST_ID_HEADER],
        max_age=600,
    )
