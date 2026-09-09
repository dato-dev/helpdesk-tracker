"""Доменные ошибки и их представление в HTTP (ARCH-08).

Слои ниже HTTP не должны знать о FastAPI, поэтому бизнес-правила поднимают
доменные исключения, а превращает их в ответы единственный набор обработчиков
здесь.

Формат ответа — RFC 9457 (``application/problem+json``). Раньше ошибки
возвращались как ``{"detail": ...}``, где ``detail`` был то строкой, то
объектом валидации, а ``raise HTTPException(404)`` вовсе не давал текста.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

PROBLEM_MEDIA_TYPE = "application/problem+json"

# Базовый URI для типов проблем. Ссылка на раздел документации делает ответ
# самодостаточным: по `type` клиент находит описание, не гадая по тексту.
PROBLEM_TYPE_BASE = "https://helpdesk.example/problems"


class DomainError(Exception):
    """Нарушение бизнес-правила.

    Подклассы задают код ответа и заголовок; текст передаётся при возбуждении.
    """

    status_code: int = status.HTTP_400_BAD_REQUEST
    title: str = "Ошибка запроса"
    problem_type: str = "bad-request"

    def __init__(
        self,
        detail: str,
        *,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.headers = headers or {}
        self.extra = extra or {}


class NotFoundError(DomainError):
    """Объект не существует либо недоступен запрашивающему.

    Намеренно объединяет оба случая: 403 на чужой объект подтвердил бы его
    существование и позволил бы перебором оценить объём системы.
    """

    status_code = status.HTTP_404_NOT_FOUND
    title = "Объект не найден"
    problem_type = "not-found"


class ConflictError(DomainError):
    """Действие противоречит текущему состоянию данных."""

    status_code = status.HTTP_409_CONFLICT
    title = "Конфликт состояния"
    problem_type = "conflict"


class RuleViolationError(DomainError):
    """Запрос синтаксически корректен, но нарушает правило предметной области."""

    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    title = "Нарушено правило предметной области"
    problem_type = "rule-violation"


class AuthenticationError(DomainError):
    """Учётные данные отсутствуют, недействительны или отозваны."""

    status_code = status.HTTP_401_UNAUTHORIZED
    title = "Требуется аутентификация"
    problem_type = "unauthenticated"

    def __init__(self, detail: str, *, extra: dict[str, Any] | None = None) -> None:
        # RFC 9110 требует WWW-Authenticate при 401.
        super().__init__(detail, headers={"WWW-Authenticate": "Bearer"}, extra=extra)


class PermissionDeniedError(DomainError):
    """Пользователь опознан, но действие ему не разрешено."""

    status_code = status.HTTP_403_FORBIDDEN
    title = "Недостаточно прав"
    problem_type = "forbidden"


class RateLimitedError(DomainError):
    """Превышена допустимая частота обращений."""

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    title = "Слишком много запросов"
    problem_type = "rate-limited"


def _problem(
    request: Request,
    *,
    status_code: int,
    title: str,
    detail: str,
    problem_type: str,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> JSONResponse:
    """Собрать ответ в формате RFC 9457."""
    body: dict[str, Any] = {
        "type": f"{PROBLEM_TYPE_BASE}/{problem_type}",
        "title": title,
        "status": status_code,
        "detail": detail,
        "instance": request.url.path,
    }
    if extra:
        body.update(extra)
    return JSONResponse(
        body, status_code=status_code, headers=headers, media_type=PROBLEM_MEDIA_TYPE
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Подключить обработчики, приводящие все ошибки к единому формату."""

    @app.exception_handler(DomainError)
    async def _domain(request: Request, exc: DomainError) -> JSONResponse:
        return _problem(
            request,
            status_code=exc.status_code,
            title=exc.title,
            detail=exc.detail,
            problem_type=exc.problem_type,
            headers=exc.headers,
            extra=exc.extra,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Ошибки полей выносятся в отдельный ключ: RFC 9457 разрешает
        # расширения, а клиенту нужно знать, какое поле не прошло проверку.
        return _problem(
            request,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            title="Ошибка валидации запроса",
            detail="Тело или параметры запроса не прошли проверку",
            problem_type="validation-error",
            extra={"errors": jsonable_encoder(exc.errors())},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Сюда попадают ответы самого фреймворка: 404 на неизвестный путь,
        # 405 на неверный метод. Приводим их к тому же формату.
        return _problem(
            request,
            status_code=exc.status_code,
            title=str(exc.detail),
            detail=str(exc.detail),
            problem_type="http-error",
            headers=dict(exc.headers) if exc.headers else None,
        )
