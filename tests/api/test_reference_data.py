"""Справочники: права на изменение, правила целостности, инвалидация кэша."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.domain.tickets import TicketStatusCode
from app.services import reference as cache
from tests.factories import STATUS_IDS

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey
    from httpx import AsyncClient


# --- Права ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    ("method", "path", "payload"),
    [
        ("post", "/api/v1/categories/", {"name": "Сеть"}),
        ("patch", "/api/v1/categories/1", {"name": "Инциденты"}),
        ("delete", "/api/v1/categories/1", None),
        (
            "post",
            "/api/v1/sla-policies/",
            {"name": "Быстрый", "first_response_mins": 10, "resolution_mins": 60},
        ),
        (
            "patch",
            "/api/v1/sla-policies/1",
            {"name": "Стандарт", "first_response_mins": 30, "resolution_mins": 60},
        ),
        ("delete", "/api/v1/sla-policies/1", None),
        ("post", "/api/v1/statuses/", {"code": "pending", "name": "Ожидание"}),
        ("patch", "/api/v1/statuses/1", {"code": "new", "name": "Новая"}),
    ],
)
async def test_reference_writes_require_admin(
    method: str,
    path: str,
    payload: dict[str, object] | None,
    client: AsyncClient,
    as_agent: dict[str, str],
) -> None:
    """Изменять справочники может только администратор, не сотрудник."""
    response = await client.request(method, path, json=payload, headers=as_agent)
    assert response.status_code == 403


@pytest.mark.parametrize(
    "path",
    ["/api/v1/categories/", "/api/v1/statuses/", "/api/v1/priorities/", "/api/v1/sla-policies/"],
)
async def test_reference_reads_available_to_any_user(
    path: str, client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Читать справочники может любой аутентифицированный пользователь."""
    assert (await client.get(path, headers=as_user)).status_code == 200


# --- Категории -------------------------------------------------------------- #


async def test_category_crud(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Полный цикл: создание, переименование, удаление."""
    created = await client.post("/api/v1/categories/", json={"name": "Сеть"}, headers=as_admin)
    assert created.status_code == 201
    category_id = created.json()["id"]

    renamed = await client.patch(
        f"/api/v1/categories/{category_id}", json={"name": "Сетевые проблемы"}, headers=as_admin
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Сетевые проблемы"

    assert (
        await client.delete(f"/api/v1/categories/{category_id}", headers=as_admin)
    ).status_code == 204
    remaining = (await client.get("/api/v1/categories/", headers=as_admin)).json()
    assert "Сетевые проблемы" not in [item["name"] for item in remaining]


async def test_duplicate_category_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Имя категории уникально."""
    await client.post("/api/v1/categories/", json={"name": "Сеть"}, headers=as_admin)
    duplicate = await client.post("/api/v1/categories/", json={"name": "Сеть"}, headers=as_admin)
    assert duplicate.status_code == 409


async def test_category_cannot_be_its_own_parent(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Категория не может быть родителем самой себе: это цикл в дереве."""
    created = (
        await client.post("/api/v1/categories/", json={"name": "Сеть"}, headers=as_admin)
    ).json()
    response = await client.patch(
        f"/api/v1/categories/{created['id']}",
        json={"name": "Сеть", "parent_id": created["id"]},
        headers=as_admin,
    )
    assert response.status_code == 422


async def test_unknown_parent_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Ссылка на несуществующего родителя отклоняется."""
    response = await client.post(
        "/api/v1/categories/", json={"name": "Сеть", "parent_id": 9999}, headers=as_admin
    )
    assert response.status_code == 422


async def test_missing_category_returns_not_found(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Обращение к несуществующей категории даёт 404."""
    assert (await client.delete("/api/v1/categories/9999", headers=as_admin)).status_code == 404
    assert (
        await client.patch("/api/v1/categories/9999", json={"name": "Нет"}, headers=as_admin)
    ).status_code == 404


# --- Политики SLA ----------------------------------------------------------- #


async def test_sla_policy_crud(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Полный цикл политики SLA."""
    created = await client.post(
        "/api/v1/sla-policies/",
        json={"name": "Ускоренный", "first_response_mins": 15, "resolution_mins": 120},
        headers=as_admin,
    )
    assert created.status_code == 201
    policy_id = created.json()["id"]

    updated = await client.patch(
        f"/api/v1/sla-policies/{policy_id}",
        json={"name": "Ускоренный", "first_response_mins": 10, "resolution_mins": 120},
        headers=as_admin,
    )
    assert updated.status_code == 200
    assert updated.json()["first_response_mins"] == 10

    assert (
        await client.delete(f"/api/v1/sla-policies/{policy_id}", headers=as_admin)
    ).status_code == 204


async def test_sla_resolution_cannot_precede_response(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Политика, требующая решить раньше, чем ответить, противоречива."""
    response = await client.post(
        "/api/v1/sla-policies/",
        json={"name": "Противоречивая", "first_response_mins": 120, "resolution_mins": 60},
        headers=as_admin,
    )
    assert response.status_code == 422


async def test_duplicate_sla_name_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Имя политики уникально."""
    payload = {"name": "Стандарт", "first_response_mins": 60, "resolution_mins": 1440}
    response = await client.post("/api/v1/sla-policies/", json=payload, headers=as_admin)
    assert response.status_code == 409


async def test_missing_sla_returns_not_found(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Обращение к несуществующей политике даёт 404."""
    assert (await client.delete("/api/v1/sla-policies/9999", headers=as_admin)).status_code == 404
    assert (
        await client.patch(
            "/api/v1/sla-policies/9999",
            json={"name": "Нет", "first_response_mins": 10, "resolution_mins": 20},
            headers=as_admin,
        )
    ).status_code == 404


# --- Статусы ---------------------------------------------------------------- #


async def test_status_code_must_be_known_to_transition_model(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Код статуса обязан быть описан в модели переходов.

    Иначе заявка, попавшая в такой статус, из него не выйдет.
    """
    response = await client.post(
        "/api/v1/statuses/", json={"code": "выдуманный", "name": "Выдуманный"}, headers=as_admin
    )
    assert response.status_code == 422


async def test_existing_status_code_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Код статуса уникален."""
    response = await client.post(
        "/api/v1/statuses/",
        json={"code": TicketStatusCode.NEW, "name": "Ещё один новый"},
        headers=as_admin,
    )
    assert response.status_code == 409


async def test_status_code_is_immutable(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Код статуса менять нельзя: на него опираются заявки и модель переходов."""
    response = await client.patch(
        f"/api/v1/statuses/{STATUS_IDS[TicketStatusCode.NEW]}",
        json={"code": TicketStatusCode.CLOSED, "name": "Новый"},
        headers=as_admin,
    )
    assert response.status_code == 422


async def test_status_can_be_renamed(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Название статуса изменяемо, в отличие от кода."""
    response = await client.patch(
        f"/api/v1/statuses/{STATUS_IDS[TicketStatusCode.NEW]}",
        json={"code": TicketStatusCode.NEW, "name": "Только что поступила"},
        headers=as_admin,
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Только что поступила"


async def test_missing_status_returns_not_found(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Обращение к несуществующему статусу даёт 404."""
    response = await client.patch(
        "/api/v1/statuses/9999", json={"code": "new", "name": "Нет"}, headers=as_admin
    )
    assert response.status_code == 404


# --- Кэш -------------------------------------------------------------------- #


async def test_sla_write_invalidates_only_sla_cache(
    client: AsyncClient, valkey: FakeAsyncValkey, as_admin: dict[str, str]
) -> None:
    """Запись сбрасывает кэш изменённого справочника, не задевая соседние."""
    await client.get("/api/v1/sla-policies/", headers=as_admin)
    await client.get("/api/v1/categories/", headers=as_admin)
    assert await valkey.get(cache.KEY_SLA) is not None

    await client.post(
        "/api/v1/sla-policies/",
        json={"name": "Ночной", "first_response_mins": 30, "resolution_mins": 600},
        headers=as_admin,
    )
    assert await valkey.get(cache.KEY_SLA) is None
    assert await valkey.get(cache.KEY_CATEGORIES) is not None
