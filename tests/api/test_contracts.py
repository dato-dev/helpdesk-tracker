"""ARCH-08, ARCH-09: формат ошибок, пагинация, стабильность OpenAPI."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.routing import APIRoute

from app.main import app
from tests.factories import STATUS_IDS

if TYPE_CHECKING:
    from httpx import AsyncClient

from app.domain.tickets import TicketStatusCode

NEW_TICKET = {"subject": "Не работает печать", "body": "Принтер не отвечает", "priority_id": 1}


# --- Формат ошибок (RFC 9457) ---------------------------------------------- #


async def test_domain_error_is_problem_json(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Ошибка предметной области возвращается как problem+json."""
    response = await client.get("/api/v1/tickets/999999", headers=as_user)
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"

    body = response.json()
    assert body["status"] == 404
    assert body["instance"] == "/api/v1/tickets/999999"
    assert body["type"].endswith("/not-found")
    assert body["detail"]


async def test_validation_error_lists_fields(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Ошибка валидации сообщает, какое поле не прошло проверку."""
    response = await client.post(
        "/api/v1/tickets/", json={"subject": "кор", "body": "x"}, headers=as_user
    )
    assert response.status_code == 422
    body = response.json()
    assert body["type"].endswith("/validation-error")
    assert body["errors"], "перечень полей должен присутствовать"


async def test_unknown_path_is_problem_json(client: AsyncClient) -> None:
    """Ответы самого фреймворка приведены к тому же формату."""
    response = await client.get("/api/v1/такого-пути-нет")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == 404


# --- Пагинация ------------------------------------------------------------- #


async def test_list_returns_page_envelope(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Списочный эндпоинт возвращает конверт со счётчиком, а не голый массив."""
    for index in range(3):
        payload = {**NEW_TICKET, "subject": f"Заявка номер {index}"}
        assert (
            await client.post("/api/v1/tickets/", json=payload, headers=as_user)
        ).status_code == 201

    page = (await client.get("/api/v1/tickets/?limit=2&offset=0", headers=as_user)).json()
    assert page["total"] == 3
    assert page["limit"] == 2
    assert page["offset"] == 0
    assert len(page["items"]) == 2


async def test_offset_moves_window(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Смещение выдаёт следующую часть той же выборки."""
    for index in range(3):
        await client.post(
            "/api/v1/tickets/",
            json={**NEW_TICKET, "subject": f"Заявка номер {index}"},
            headers=as_user,
        )
    tail = (await client.get("/api/v1/tickets/?limit=2&offset=2", headers=as_user)).json()
    assert tail["total"] == 3
    assert len(tail["items"]) == 1


@pytest.mark.parametrize("query", ["limit=0", "limit=1000", "offset=-1"])
async def test_pagination_bounds_enforced(
    query: str, client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Границы пагинации проверяются: иначе один запрос вытянет всю таблицу."""
    response = await client.get(f"/api/v1/tickets/?{query}", headers=as_user)
    assert response.status_code == 422


# --- Машина состояний через API -------------------------------------------- #


async def test_valid_status_transition_accepted(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Разрешённый переход выполняется и попадает в журнал."""
    ticket = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()
    response = await client.patch(
        f"/api/v1/tickets/{ticket['id']}/status",
        json={"status_id": STATUS_IDS[TicketStatusCode.IN_PROGRESS]},
        headers=as_agent,
    )
    assert response.status_code == 200
    assert response.json()["status_id"] == STATUS_IDS[TicketStatusCode.IN_PROGRESS]


async def test_invalid_status_transition_rejected(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Переход «Новая» → «Решена» минует работу над заявкой и отклоняется.

    Раньше принимался любой ``status_id``, и такой переход проходил.
    """
    ticket = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()
    response = await client.patch(
        f"/api/v1/tickets/{ticket['id']}/status",
        json={"status_id": STATUS_IDS[TicketStatusCode.RESOLVED]},
        headers=as_agent,
    )
    assert response.status_code == 422
    assert "недопустим" in response.json()["detail"]


async def test_unknown_status_rejected(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Несуществующий статус отклоняется до проверки перехода."""
    ticket = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()
    response = await client.patch(
        f"/api/v1/tickets/{ticket['id']}/status", json={"status_id": 999}, headers=as_agent
    )
    assert response.status_code == 422


async def test_full_lifecycle_passes(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Заявка проходит полный путь по разрешённым переходам."""
    ticket = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()
    route = [
        TicketStatusCode.IN_PROGRESS,
        TicketStatusCode.PENDING,
        TicketStatusCode.IN_PROGRESS,
        TicketStatusCode.RESOLVED,
        TicketStatusCode.CLOSED,
    ]
    for code in route:
        response = await client.patch(
            f"/api/v1/tickets/{ticket['id']}/status",
            json={"status_id": STATUS_IDS[code]},
            headers=as_agent,
        )
        assert response.status_code == 200, f"переход в {code}: {response.text}"

    history = (await client.get(f"/api/v1/tickets/{ticket['id']}/history", headers=as_agent)).json()
    assert len([e for e in history if e["field"] == "status_id"]) == len(route)


async def test_sla_deadlines_filled_on_create(client: AsyncClient, as_user: dict[str, str]) -> None:
    """При указании политики SLA сроки рассчитываются на сервере."""
    response = await client.post(
        "/api/v1/tickets/", json={**NEW_TICKET, "sla_policy_id": 1}, headers=as_user
    )
    assert response.status_code == 201
    body = response.json()
    assert body["first_response_due_at"] is not None
    assert body["due_at"] > body["first_response_due_at"]


# --- OpenAPI --------------------------------------------------------------- #


def test_all_routes_have_operation_id() -> None:
    """Стабильные operationId нужны генератору клиента фронтенда (M7)."""
    missing = [
        f"{sorted(route.methods)} {route.path}"
        for route in app.routes
        if isinstance(route, APIRoute) and not route.operation_id
    ]
    assert not missing, f"без operation_id: {missing}"


def test_operation_ids_are_unique() -> None:
    """Совпадающие operationId ломают генерацию клиента."""
    ids = [
        route.operation_id
        for route in app.routes
        if isinstance(route, APIRoute) and route.operation_id
    ]
    assert len(ids) == len(set(ids))


def test_no_router_declares_nested_prefix() -> None:
    """Все пути начинаются с /api/v1 или являются служебными (ARCH-09)."""
    paths = {route.path for route in app.routes if isinstance(route, APIRoute)}
    # Служебные пути версии не имеют намеренно: их адреса зашиты в манифесты
    # Kubernetes и в конфигурацию Prometheus, и менять их с версией API нельзя.
    stray = {p for p in paths if not p.startswith(("/api/v1/", "/health", "/metrics"))}
    assert not stray, f"пути вне /api/v1: {stray}"
