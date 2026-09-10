"""SEC-09: сессия браузерного клиента — refresh в httpOnly-cookie.

До M7 фронтенд хранил оба токена в ``localStorage``: любой исполнившийся на
странице скрипт получал их вместе с бессрочным доступом к учётной записи.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.api.v1.auth import REFRESH_COOKIE_PATH
from app.core.config import settings
from tests.factories import PASSWORD

if TYPE_CHECKING:
    from httpx import AsyncClient, Response

COOKIE = settings.REFRESH_COOKIE_NAME


def _set_cookie_header(response: Response) -> str:
    """Вернуть заголовок Set-Cookie с refresh-токеном."""
    headers = response.headers.get_list("set-cookie")
    matching = [header for header in headers if header.startswith(f"{COOKIE}=")]
    assert matching, f"ответ не выставил cookie {COOKIE}: {headers}"
    return matching[0]


async def _login(client: AsyncClient, email: str = "user@example.com") -> Response:
    """Войти и вернуть ответ целиком: тесты смотрят и тело, и заголовки."""
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response


async def test_login_sets_refresh_cookie(client: AsyncClient) -> None:
    """Вход выставляет refresh-токен cookie, а не только отдаёт в теле."""
    response = await _login(client)
    assert client.cookies.get(COOKIE) == response.json()["refresh_token"]


async def test_refresh_cookie_is_http_only_and_scoped(client: AsyncClient) -> None:
    """Cookie недоступна скрипту и уезжает только на эндпоинты аутентификации.

    ``HttpOnly`` закрывает чтение из JS — то есть XSS больше не даёт
    refresh-токен. Ограничение пути означает, что в прикладных запросах токена
    нет вовсе: он не попадёт ни в логи прокси, ни в чужой обработчик.
    """
    header = _set_cookie_header(await _login(client))
    assert "HttpOnly" in header
    assert f"Path={REFRESH_COOKIE_PATH}" in header
    assert "SameSite=lax" in header


async def test_refresh_works_without_body(client: AsyncClient) -> None:
    """Браузерный клиент обновляет пару, не зная refresh-токена."""
    issued = (await _login(client)).json()

    refreshed = await client.post("/api/v1/auth/refresh")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["access_token"] != issued["access_token"]

    # Cookie заменена на новую: ротация действует и в браузерном сценарии.
    assert client.cookies.get(COOKIE) != issued["refresh_token"]


async def test_refresh_rotation_applies_to_cookie(client: AsyncClient) -> None:
    """Повторное предъявление обменянной cookie закрывает сессию (SEC-07)."""
    stale = (await _login(client)).json()["refresh_token"]
    assert (await client.post("/api/v1/auth/refresh")).status_code == 200

    replay = await client.post("/api/v1/auth/refresh", json={"refresh_token": stale})
    assert replay.status_code == 401


async def test_refresh_without_token_is_rejected(client: AsyncClient) -> None:
    """Без cookie и без тела обновлять нечего."""
    response = await client.post("/api/v1/auth/refresh")
    assert response.status_code == 401


async def test_logout_clears_cookie(client: AsyncClient) -> None:
    """Выход убирает cookie, а не только закрывает сессию на сервере."""
    issued = (await _login(client)).json()
    logout = await client.post(
        "/api/v1/auth/logout", headers={"Authorization": f"Bearer {issued['access_token']}"}
    )
    # 200, а не 204: с M11 выход возвращает тело — в нём приходит адрес выхода
    # на стороне провайдера, когда сессия открыта через SSO.
    assert logout.status_code == 200
    assert logout.json()["end_session_url"] is None
    assert not client.cookies.get(COOKIE)
