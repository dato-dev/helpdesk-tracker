"""M8: журнал, идентификатор запроса, метрики и пробы состояния."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from loguru import logger

from app.core import metrics
from app.core.context import get_request_id
from app.core.logging import mask_sensitive
from app.middleware import REQUEST_ID_HEADER

if TYPE_CHECKING:
    from collections.abc import Iterator

    from httpx import AsyncClient

NEW_TICKET = {"subject": "Не работает печать", "body": "Принтер молчит", "priority_id": 1}


@pytest.fixture
def captured_logs() -> Iterator[list[dict[str, Any]]]:
    """Перехватить записи журнала в том же виде, в каком они уходят в stdout."""
    from app.core.logging import _serialize  # noqa: PLC0415

    records: list[dict[str, Any]] = []
    sink_id = logger.add(
        lambda message: records.append(json.loads(_serialize(message.record))),
        level="DEBUG",
    )
    try:
        yield records
    finally:
        logger.remove(sink_id)


# --- Идентификатор запроса --------------------------------------------------- #


async def test_response_carries_request_id(client: AsyncClient) -> None:
    """Каждый ответ несёт идентификатор запроса."""
    response = await client.get("/health/live")
    assert response.headers[REQUEST_ID_HEADER]


async def test_incoming_request_id_is_preserved(client: AsyncClient) -> None:
    """Идентификатор вызывающего сохраняется: цепочка вызовов остаётся сшитой."""
    # Значение ASCII: HTTP-заголовки не допускают иных символов.
    response = await client.get("/health/live", headers={REQUEST_ID_HEADER: "upstream-trace-42"})
    assert response.headers[REQUEST_ID_HEADER] == "upstream-trace-42"


async def test_overlong_request_id_is_truncated(client: AsyncClient) -> None:
    """Чужое значение обрезается: в журнал не должна попадать строка любой длины."""
    response = await client.get("/health/live", headers={REQUEST_ID_HEADER: "x" * 500})
    assert len(response.headers[REQUEST_ID_HEADER]) == 64


async def test_request_ids_differ_between_requests(client: AsyncClient) -> None:
    """Без входящего заголовка идентификатор генерируется заново."""
    first = (await client.get("/health/live")).headers[REQUEST_ID_HEADER]
    second = (await client.get("/health/live")).headers[REQUEST_ID_HEADER]
    assert first != second


async def test_log_record_links_to_request(
    client: AsyncClient, as_user: dict[str, str], captured_logs: list[dict[str, Any]]
) -> None:
    """Запись журнала несёт request_id из ответа — по нему находится цепочка.

    Это и есть критерий готовности M8: по идентификатору из ответа API
    отыскивается лог, а из него — трасса и метрика.
    """
    response = await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)
    assert response.status_code == 201

    request_id = response.headers[REQUEST_ID_HEADER]
    matching = [item for item in captured_logs if item.get("request_id") == request_id]
    assert matching, "ни одна запись журнала не связана с запросом"
    assert any("Создана заявка" in item["message"] for item in matching)


async def test_log_carries_user_id_after_authentication(
    client: AsyncClient, as_user: dict[str, str], captured_logs: list[dict[str, Any]]
) -> None:
    """После проверки токена записи журнала несут владельца запроса."""
    await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)
    assert any(item.get("user_id") for item in captured_logs)


async def test_request_context_does_not_leak_between_requests(client: AsyncClient) -> None:
    """Контекст не протекает: после обработки идентификатор чужого запроса не виден."""
    await client.get("/health/live", headers={REQUEST_ID_HEADER: "first-request"})
    assert get_request_id() != "first-request"


# --- Маскирование секретов --------------------------------------------------- #


@pytest.mark.parametrize(
    "field",
    ["password", "new_password", "JWT_SECRET", "authorization", "api_key", "refresh_token"],
)
def test_sensitive_fields_are_masked(field: str) -> None:
    """Значения чувствительных полей не попадают в журнал."""
    masked = mask_sensitive({field: "секретное-значение"})
    assert masked[field] == "***"


def test_masking_walks_nested_structures() -> None:
    """Секрет маскируется на любой глубине вложенности."""
    masked = mask_sensitive({"user": {"profile": {"password": "тайна"}}, "items": [{"token": "t"}]})
    assert masked["user"]["profile"]["password"] == "***"
    assert masked["items"][0]["token"] == "***"


def test_masking_keeps_harmless_values() -> None:
    """Обычные поля остаются как есть, иначе журнал бесполезен."""
    masked = mask_sensitive({"email": "user@example.com", "ticket_id": 7})
    assert masked == {"email": "user@example.com", "ticket_id": 7}


def test_masking_survives_recursive_structure() -> None:
    """Циклическая структура не подвешивает обработчик журнала."""
    node: dict[str, Any] = {"name": "узел"}
    node["self"] = node
    assert mask_sensitive(node) is not None


def test_url_logging_libraries_are_quieted() -> None:
    """Библиотеки, печатающие адрес запроса, не пишут на уровне INFO.

    Маскирование полей здесь бессильно: секрет находится внутри строки
    сообщения, а не в отдельном поле. У Bot API токен стоит прямо в пути
    (``/bot<token>/getUpdates``), и ``httpx`` логировал бы его при каждом
    опросе — примерно раз в полминуты.
    """
    import logging  # noqa: PLC0415

    from app.core.logging import configure_logging  # noqa: PLC0415

    configure_logging()

    for name in ("httpx", "httpcore"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


async def test_password_not_leaked_on_failed_login(
    client: AsyncClient, captured_logs: list[dict[str, Any]]
) -> None:
    """Пароль не попадает в журнал при неудачном входе."""
    await client.post(
        "/api/v1/auth/login",
        json={"email": "user@example.com", "password": "очень-секретный-пароль"},
    )
    assert not any(
        "очень-секретный-пароль" in json.dumps(item, ensure_ascii=False) for item in captured_logs
    )


# --- Метрики ----------------------------------------------------------------- #


async def test_metrics_endpoint_exposes_prometheus_format(client: AsyncClient) -> None:
    """Эндпоинт отдаёт метрики в формате Prometheus."""
    response = await client.get("/metrics")
    assert response.status_code == 200
    assert "text/plain" in response.headers["content-type"]
    assert "helpdesk_http_requests_total" in response.text


async def test_request_is_counted(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Обработанный запрос увеличивает счётчик RED."""
    before = metrics.http_requests_total.labels(
        method="GET", endpoint="/api/v1/tickets/", status="200"
    )._value.get()
    await client.get("/api/v1/tickets/", headers=as_user)
    after = metrics.http_requests_total.labels(
        method="GET", endpoint="/api/v1/tickets/", status="200"
    )._value.get()
    assert after == before + 1


async def test_endpoint_label_uses_route_template(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Меткой служит шаблон маршрута, а не фактический путь.

    Иначе каждая заявка заводила бы отдельный временной ряд, и хранилище
    метрик росло бы линейно числу заявок.
    """
    ticket_id = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()[
        "id"
    ]
    await client.get(f"/api/v1/tickets/{ticket_id}", headers=as_user)

    body = (await client.get("/metrics")).text
    assert 'endpoint="/api/v1/tickets/{ticket_id}"' in body
    assert f'endpoint="/api/v1/tickets/{ticket_id}"' not in body


async def test_unmatched_path_collapses_to_single_label(client: AsyncClient) -> None:
    """Несуществующие пути сводятся в одну метку: иначе сканер разнесёт метрики."""
    await client.get("/такого-пути-нет")
    assert 'endpoint="unmatched"' in (await client.get("/metrics")).text


async def test_ticket_creation_counted(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Создание заявки учитывается доменным счётчиком."""
    before = metrics.tickets_created_total.labels(priority="1")._value.get()
    await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)
    assert metrics.tickets_created_total.labels(priority="1")._value.get() == before + 1


async def test_failed_login_counted(client: AsyncClient) -> None:
    """Неудачный вход учитывается с указанием причины."""
    before = metrics.auth_failures_total.labels(reason="bad_password")._value.get()
    await client.post(
        "/api/v1/auth/login", json={"email": "user@example.com", "password": "неверный"}
    )
    assert metrics.auth_failures_total.labels(reason="bad_password")._value.get() == before + 1


# --- Пробы состояния (ARCH-05) ----------------------------------------------- #


async def test_liveness_does_not_touch_dependencies(client: AsyncClient) -> None:
    """Проба живости отвечает без обращения к базе.

    Перезапуск пода не восстановит упавшую базу, а лишь оборвёт обработку.
    """
    response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readiness_reports_each_dependency(client: AsyncClient) -> None:
    """Проба готовности разбирает состояние по зависимостям."""
    response = await client.get("/health/ready")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"] == {"postgresql": "ok", "valkey": "ok"}
