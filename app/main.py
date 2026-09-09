"""Точка входа приложения."""

from __future__ import annotations

from fastapi import Depends, FastAPI

from app.api.v1 import auth, comments, events, notifications, reference, tickets, users
from app.core.config import settings
from app.core.deps import get_current_user, get_current_user_for_stream
from app.core.errors import register_exception_handlers
from app.middleware import register_middleware
from app.schemas.common import ProblemDetail

# Ответы об ошибках описаны один раз и подставляются во все маршруты: без этого
# OpenAPI обещает клиенту `{"detail": ...}`, чего API больше не возвращает.
_ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    "4XX": {"model": ProblemDetail, "description": "Ошибка запроса (RFC 9457)"},
    "5XX": {"model": ProblemDetail, "description": "Внутренняя ошибка (RFC 9457)"},
}

app = FastAPI(
    title="HelpDesk API",
    version="0.3.0",
    summary="API системы автоматизации службы технической поддержки",
    responses=_ERROR_RESPONSES,
)

register_middleware(app)
register_exception_handlers(app)

# Аутентификация обязательна по умолчанию: зависимость навешивается на роутер
# целиком, а не на отдельные эндпоинты. Забыть её при добавлении нового
# маршрута невозможно — раньше её не было ни на одном (SEC-01).
_authenticated = [Depends(get_current_user)]

# Единственный роутер без обязательной аутентификации. Внутри него открыты
# только /register, /login и /refresh; /me и /logout требуют токен сами.
app.include_router(auth.router, prefix="/api/v1/auth", tags=["auth"])

# Каждый роутер монтируется с полным префиксом; путей вида "/tickets/..." внутри
# роутера, подключённого к "/api/v1", больше нет (ARCH-09).
app.include_router(
    tickets.router, prefix="/api/v1/tickets", tags=["tickets"], dependencies=_authenticated
)
app.include_router(
    comments.router, prefix="/api/v1/comments", tags=["comments"], dependencies=_authenticated
)
app.include_router(
    users.router, prefix="/api/v1/users", tags=["users"], dependencies=_authenticated
)
app.include_router(users.roles, prefix="/api/v1/roles", tags=["users"], dependencies=_authenticated)

# Единственный роутер с собственной проверкой токена вместо общей. Причина не в
# послаблении: SSE-ответ живёт часами, а общая зависимость всё это время держала
# бы открытой сессию БД (см. `get_current_user_for_stream`).
app.include_router(
    events.router,
    prefix="/api/v1/events",
    tags=["events"],
    dependencies=[Depends(get_current_user_for_stream)],
)
app.include_router(
    reference.categories,
    prefix="/api/v1/categories",
    tags=["reference"],
    dependencies=_authenticated,
)
app.include_router(
    reference.statuses,
    prefix="/api/v1/statuses",
    tags=["reference"],
    dependencies=_authenticated,
)
app.include_router(
    reference.priorities,
    prefix="/api/v1/priorities",
    tags=["reference"],
    dependencies=_authenticated,
)
app.include_router(
    reference.sla,
    prefix="/api/v1/sla-policies",
    tags=["reference"],
    dependencies=_authenticated,
)
app.include_router(
    notifications.router,
    prefix="/api/v1/notifications",
    tags=["notifications"],
    dependencies=_authenticated,
)


@app.get("/health", tags=["service"], operation_id="health", summary="Проверка живости")
async def health() -> dict[str, str]:
    """Проверка живости процесса.

    Готовность зависимостей (PostgreSQL, Valkey) здесь не проверяется —
    разделение на ``/health/live`` и ``/health/ready`` относится к M8 (ARCH-05).
    """
    return {"status": "ok"}


__all__ = ["app", "settings"]
