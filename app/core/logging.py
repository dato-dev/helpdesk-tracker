"""Структурное логирование (ARCH-04).

До M8 в приложении не было ни одной строки логирования: необработанное
исключение отдавало стектрейс в stdout, и связать его с конкретным запросом
было нечем.

Логи пишутся в stdout в формате JSON — так их читает сборщик в Kubernetes.
Каждая запись несёт ``request_id`` и, если известен, ``user_id`` и
идентификаторы трассы: по ним лог связывается с трассой и метрикой, чего
требует критерий готовности M8.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.core.config import settings
from app.core.context import get_request_id, get_user_id

if TYPE_CHECKING:
    from loguru import Record

# Ключи, значения которых не должны попадать в лог ни при каких условиях.
# Проверяется вхождение подстроки: поле может называться `password`,
# `new_password` или `user.password` — маскируются все.
_SENSITIVE_KEYS = (
    "password",
    "secret",
    "token",
    "authorization",
    "cookie",
    "api_key",
    "apikey",
    "credential",
)

_MASK = "***"

# Логгеры сторонних библиотек, которые дублировали бы наш журнал доступа.
_MUTED_LOGGERS = ("uvicorn.access",)

# Логгеры, пишущие в сообщение адрес запроса целиком. Маскирование полей их не
# закрывает: секрет находится внутри строки, а не в отдельном поле. У Bot API
# токен стоит прямо в пути (``/bot<token>/getUpdates``), и на уровне INFO он
# уходил бы в журнал при каждом опросе — то есть примерно раз в полминуты.
# Предупреждения и ошибки от них остаются: они нужны при разборе неполадок и
# адреса не содержат.
_URL_LOGGING_LOGGERS = ("httpx", "httpcore")


def _is_sensitive(key: str) -> bool:
    """Проверить, относится ли поле к чувствительным."""
    lowered = key.lower()
    return any(marker in lowered for marker in _SENSITIVE_KEYS)


def mask_sensitive(value: Any, _depth: int = 0) -> Any:
    """Заменить значения чувствительных полей на маску.

    Обходит вложенные структуры: секрет может лежать в теле запроса на любом
    уровне. Глубина ограничена — лог не место для рекурсивных структур, а
    бесконечный обход подвесил бы обработчик.
    """
    max_depth = 6
    if _depth >= max_depth:
        return value
    if isinstance(value, dict):
        return {
            key: _MASK if _is_sensitive(str(key)) else mask_sensitive(item, _depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [mask_sensitive(item, _depth + 1) for item in value]
    return value


def _serialize(record: Record) -> str:
    """Собрать запись лога в JSON.

    Формат стабилен и плоский: сборщик логов индексирует поля верхнего уровня,
    и произвольная вложенность усложнила бы запросы.
    """
    payload: dict[str, Any] = {
        "timestamp": record["time"].isoformat(),
        "level": record["level"].name,
        "message": record["message"],
        "logger": record["name"],
        "service": settings.SERVICE_NAME,
        "environment": settings.ENVIRONMENT,
    }

    request_id = get_request_id()
    if request_id:
        payload["request_id"] = request_id
    user_id = get_user_id()
    if user_id:
        payload["user_id"] = user_id

    # Идентификаторы трассы добавляются, только если трассировка включена:
    # иначе в каждой записи лежали бы нулевые значения.
    span = _current_span_ids()
    if span is not None:
        payload["trace_id"], payload["span_id"] = span

    extra = {key: value for key, value in record["extra"].items() if key != "serialized"}
    if extra:
        payload["extra"] = mask_sensitive(extra)

    if record["exception"] is not None:
        exception = record["exception"]
        payload["exception"] = {
            "type": exception.type.__name__ if exception.type else None,
            "value": str(exception.value) if exception.value else None,
        }

    return json.dumps(payload, ensure_ascii=False, default=str)


def _current_span_ids() -> tuple[str, str] | None:
    """Вернуть идентификаторы текущей трассы и спана, если они есть."""
    from opentelemetry import trace  # noqa: PLC0415

    context = trace.get_current_span().get_span_context()
    if not context.is_valid:
        return None
    return format(context.trace_id, "032x"), format(context.span_id, "016x")


class InterceptHandler(logging.Handler):
    """Перенаправить стандартный logging в loguru.

    Uvicorn, SQLAlchemy и библиотеки пишут через ``logging``. Без перехвата их
    записи шли бы мимо JSON-формата, и в сборщике оказалось бы два разных
    формата в одном потоке.
    """

    def emit(self, record: logging.LogRecord) -> None:
        """Передать запись в loguru, сохранив уровень и место вызова."""
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        # Пропускаем кадры самого logging, иначе источником всех записей
        # окажется этот файл.
        frame, depth = logging.currentframe(), 2
        while frame.f_back and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def _json_sink(message: Any) -> None:
    """Записать событие в stdout одной строкой JSON."""
    sys.stdout.write(_serialize(message.record) + "\n")


def configure_logging() -> None:
    """Настроить логирование приложения.

    Вызывается один раз при старте. Повторный вызов безопасен: обработчики
    снимаются перед добавлением, а не накапливаются.
    """
    logger.remove()

    if settings.LOG_JSON:
        # Собственный сериализатор вместо встроенного serialize=True: тот не
        # даёт добавить request_id и идентификаторы трассы, ради которых всё и
        # затевалось.
        logger.add(_json_sink, level=settings.LOG_LEVEL, catch=True)
    else:
        logger.add(
            sys.stdout,
            level=settings.LOG_LEVEL,
            # diagnose=False: иначе loguru печатает значения локальных
            # переменных, среди которых могут оказаться пароли и токены.
            diagnose=False,
            backtrace=True,
        )

    # Записи стандартного logging уходят в тот же формат: иначе в одном потоке
    # оказалось бы два разных формата.
    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)
    for name in _MUTED_LOGGERS:
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = False
    for name in _URL_LOGGING_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
