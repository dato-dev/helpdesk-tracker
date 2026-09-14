"""SEC-01: закрытость API по умолчанию.

Главная проверка milestone M2. До него ни один эндпоинт не проверял токен, и
весь API — включая выдачу роли ``admin`` — был доступен анониму.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.core.deps import get_current_user, get_current_user_for_stream
from app.core.routing import http_methods, iter_api_routes
from app.main import app

if TYPE_CHECKING:
    from httpx import AsyncClient

# Единственные маршруты, которым разрешено отвечать без токена. Список
# намеренно короткий и проверяется тестом: новый публичный эндпоинт нельзя
# добавить незаметно.
# Способы опознать пользователя. Их ровно два, и оба проверяют токен целиком:
# `get_current_user_for_stream` отличается лишь тем, что не держит сессию БД
# открытой на всё время ответа (SSE). Новый способ добавляется сюда осознанно.
AUTHENTICATION_DEPENDENCIES = frozenset({get_current_user, get_current_user_for_stream})

PUBLIC_ROUTES = {
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/refresh"),
    # Вход через внешнего провайдера — это тоже вход, и токена на него ещё нет.
    # Список провайдеров нужен экрану входа, чтобы нарисовать кнопки; адрес
    # авторизации и обмен кода — сами шаги входа (M11).
    ("GET", "/api/v1/auth/sso/providers"),
    ("POST", "/api/v1/auth/sso/{code}/authorize"),
    ("POST", "/api/v1/auth/sso/callback"),
    # Входящие интеграции проверяют собственный общий секрет: наш токен ни
    # Alertmanager, ни Mattermost предъявить не могут — они о нём не знают.
    # Секрет настраивают вместе с самой интеграцией (M13).
    ("POST", "/api/v1/integrations/alertmanager"),
    ("POST", "/api/v1/integrations/mattermost/command"),
    # Вебхук трекера подписан общим секретом, который выдаётся при создании
    # интеграции: GitHub о наших токенах не знает и предъявить их не может
    # (M12).
    ("POST", "/api/v1/integrations/trackers/{code}"),
    # Служебные эндпоинты: пробы опрашивает Kubernetes, метрики — Prometheus,
    # и ни тот, ни другой не умеют предъявлять токен. Доступ к ним
    # ограничивается на уровне сети (NetworkPolicy, M9).
    ("GET", "/health/live"),
    ("GET", "/health/ready"),
    ("GET", "/metrics"),
}


def _all_routes() -> list[tuple[str, str]]:
    """Собрать пары «метод, путь» по всем маршрутам приложения."""
    routes: list[tuple[str, str]] = []
    for path, route in iter_api_routes(app):
        routes.extend((method, path) for method in sorted(http_methods(route)))
    return routes


def _protected_routes() -> list[tuple[str, str]]:
    """Маршруты, которые обязаны требовать аутентификацию."""
    return [route for route in _all_routes() if route not in PUBLIC_ROUTES]


async def test_protected_routes_discovered() -> None:
    """Страховка от тавтологии: список защищаемых маршрутов не должен опустеть.

    Без неё поломка сборки маршрутов превратила бы параметризованные тесты ниже
    в ноль проверок, и они «прошли» бы.
    """
    assert len(_protected_routes()) >= 15


@pytest.mark.parametrize(("method", "path"), _protected_routes())
async def test_route_declares_authentication(method: str, path: str) -> None:
    """У каждого защищённого маршрута в цепочке зависимостей есть проверка токена.

    Проверка на уровне графа зависимостей, а не ответа: она поймает эндпоинт,
    который вернул бы 404 или 422 раньше, чем дошёл бы до авторизации.
    """
    route = next(
        r
        for full_path, r in iter_api_routes(app)
        if full_path == path and method in http_methods(r)
    )
    calls = {dependency.call for dependency in route.dependant.dependencies}
    nested = {
        sub.call for dependency in route.dependant.dependencies for sub in dependency.dependencies
    }
    assert AUTHENTICATION_DEPENDENCIES & (calls | nested), (
        f"{method} {path} не требует аутентификации"
    )


@pytest.mark.parametrize(("method", "path"), _protected_routes())
async def test_route_rejects_anonymous_request(method: str, path: str, client: AsyncClient) -> None:
    """Запрос без заголовка Authorization получает 401."""
    url = path.replace("{ticket_id}", "1").replace("{comment_id}", "1")
    url = url.replace("{user_id}", "00000000-0000-0000-0000-000000000000")
    url = url.replace("{role_id}", "1").replace("{cat_id}", "1")
    url = url.replace("{sla_id}", "1").replace("{status_id}", "1")

    response = await client.request(method, url, json={})
    assert response.status_code == 401, f"{method} {url} -> {response.status_code}"
    assert response.headers.get("WWW-Authenticate") == "Bearer"


async def test_public_routes_do_not_require_token(client: AsyncClient) -> None:
    """Публичные маршруты остаются доступными без токена."""
    assert (await client.get("/health/live")).status_code == 200
    assert (await client.get("/metrics")).status_code == 200
    # Неверные учётные данные — 401, но маршрут обработал запрос, а не отверг
    # его на входе: об этом говорит текст ответа, а не заголовок. RFC 9110
    # требует WWW-Authenticate при любом 401, поэтому он есть в обоих случаях.
    response = await client.post(
        "/api/v1/auth/login", json={"email": "nobody@example.com", "password": "x" * 12}
    )
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["detail"] == "Неверный email или пароль"


@pytest.mark.parametrize(
    "header",
    ["Bearer not-a-token", "Bearer ", "Basic dXNlcjpwYXNz", "Weird abc", "Bearer a.b.c"],
)
async def test_malformed_authorization_header_rejected(header: str, client: AsyncClient) -> None:
    """Испорченный заголовок авторизации не пропускается."""
    response = await client.get("/api/v1/tickets/", headers={"Authorization": header})
    assert response.status_code == 401
