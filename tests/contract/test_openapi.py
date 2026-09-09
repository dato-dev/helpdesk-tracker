"""Контракт API: структура схемы и соответствие ей реальных ответов.

Схема OpenAPI — не документация, а исходник: из неё генерируется клиент
фронтенда. Расхождение между схемой и поведением обнаружится не здесь, а в
рантайме у пользователя, поэтому проверяется и сама схема, и ответы.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.routing import APIRoute
from jsonschema import Draft202012Validator

from app.main import app

if TYPE_CHECKING:
    from httpx import AsyncClient

# Схема, лежащая в репозитории и служащая входом генератора клиента.
PUBLISHED_SCHEMA = Path("web/openapi.json")


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    """Схема, которую отдаёт приложение."""
    return app.openapi()


def _validator(schema: dict[str, Any], node: dict[str, Any]) -> Draft202012Validator:
    """Собрать валидатор для фрагмента схемы.

    Ссылки внутри OpenAPI записаны как ``#/components/schemas/…`` и
    разрешаются относительно документа, который проверяется. Поэтому к узлу
    подмешивается раздел components корневой схемы — иначе валидатор ищет
    ссылку внутри самого узла и не находит.
    """
    return Draft202012Validator({**node, "components": schema["components"]})


# --- Структура схемы -------------------------------------------------------- #


def test_published_schema_matches_application(schema: dict[str, Any]) -> None:
    """Схема в репозитории не отстала от кода.

    Из web/openapi.json генерируется клиент фронтенда. Если она устарела,
    сборка фронтенда пройдёт, а запросы в рантайме уйдут не туда.
    """
    assert PUBLISHED_SCHEMA.exists(), "выгрузите схему: uv run helpdesk export-openapi"
    published = json.loads(PUBLISHED_SCHEMA.read_text(encoding="utf-8"))
    assert published == schema, (
        "web/openapi.json разошёлся с кодом — выполните "
        "`uv run helpdesk export-openapi web/openapi.json` и перегенерируйте клиент"
    )


def test_every_operation_has_unique_operation_id(schema: dict[str, Any]) -> None:
    """operationId задан у всех операций и уникален.

    Имена методов сгенерированного клиента берутся из него: пропуск даёт
    нечитаемый автоименованный метод, дубликат — молчаливую потерю операции.
    """
    ids = [
        operation["operationId"]
        for path in schema["paths"].values()
        for method, operation in path.items()
        if method in {"get", "post", "put", "patch", "delete"}
    ]
    assert len(ids) == len(set(ids)), "дублирующиеся operationId"
    assert all(ids)


def test_error_responses_documented(schema: dict[str, Any]) -> None:
    """У каждой операции описан ответ об ошибке в формате RFC 9457.

    Без этого сгенерированный клиент типизирует только успешный путь, и разбор
    ошибки на фронтенде оказывается нетипизированным.
    """
    missing = [
        f"{method.upper()} {path}"
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if method in {"get", "post", "put", "patch", "delete"}
        and not {"4XX", "422"} & set(operation.get("responses", {}))
    ]
    assert not missing, f"без описания ошибок: {missing}"


def test_all_paths_are_versioned(schema: dict[str, Any]) -> None:
    """Все прикладные пути лежат под /api/v1 (ARCH-09)."""
    stray = [p for p in schema["paths"] if not p.startswith(("/api/v1/", "/health"))]
    assert not stray, f"пути вне /api/v1: {stray}"


def test_routes_and_schema_agree() -> None:
    """Число операций в схеме совпадает с числом маршрутов приложения.

    Ловит эндпоинт, случайно исключённый из схемы: такой маршрут работает, но в
    сгенерированном клиенте его нет.
    """
    schema = app.openapi()
    documented = sum(
        1
        for item in schema["paths"].values()
        for method in item
        if method in {"get", "post", "put", "patch", "delete"}
    )
    declared = sum(
        len({m for m in route.methods if m not in {"HEAD", "OPTIONS"}})
        for route in app.routes
        if isinstance(route, APIRoute) and route.include_in_schema
    )
    assert documented == declared


# --- Соответствие ответов схеме --------------------------------------------- #


async def _assert_matches(
    schema: dict[str, Any], path: str, method: str, status: int, payload: Any
) -> None:
    """Проверить тело ответа по схеме соответствующей операции."""
    node = schema["paths"][path][method]["responses"][str(status)]["content"]
    media = next(iter(node))
    _validator(schema, node[media]["schema"]).validate(payload)


async def test_ticket_page_matches_schema(
    schema: dict[str, Any], client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Страница заявок соответствует объявленному конверту Page."""
    await client.post(
        "/api/v1/tickets/",
        json={"subject": "Не работает печать", "body": "Принтер молчит", "priority_id": 1},
        headers=as_user,
    )
    response = await client.get("/api/v1/tickets/", headers=as_user)
    assert response.status_code == 200
    await _assert_matches(schema, "/api/v1/tickets/", "get", 200, response.json())


async def test_profile_matches_schema(
    schema: dict[str, Any], client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Профиль пользователя соответствует схеме."""
    response = await client.get("/api/v1/auth/me", headers=as_user)
    assert response.status_code == 200
    await _assert_matches(schema, "/api/v1/auth/me", "get", 200, response.json())


async def test_problem_response_matches_schema(
    schema: dict[str, Any], client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Ответ об ошибке соответствует описанию RFC 9457 в схеме."""
    response = await client.get("/api/v1/tickets/999999", headers=as_user)
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    node = schema["paths"]["/api/v1/tickets/{ticket_id}"]["get"]["responses"]["4XX"]
    media = next(iter(node["content"]))
    _validator(schema, node["content"][media]["schema"]).validate(response.json())
