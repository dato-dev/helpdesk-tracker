"""SEC-06, SEC-07, SEC-08, SEC-10: сессии, отзыв, защита входа, регистрация."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from sqlalchemy import select

from app.db.models import User
from tests.conftest import login
from tests.factories import PASSWORD

if TYPE_CHECKING:
    from fakeredis import FakeValkey
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession


async def _tokens(client: AsyncClient, email: str = "user@example.com") -> dict[str, str]:
    """Войти и вернуть выданную пару токенов."""
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return cast("dict[str, str]", response.json())


# --- Профиль (SEC-10) ------------------------------------------------------ #


async def test_me_returns_profile_and_roles(client: AsyncClient, as_user: dict[str, str]) -> None:
    """/auth/me избавляет фронтенд от выгрузки всех пользователей (SEC-10)."""
    body = (await client.get("/api/v1/auth/me", headers=as_user)).json()
    assert body["email"] == "user@example.com"
    assert body["roles"] == ["user"]


# --- Ротация refresh-токенов (SEC-07) -------------------------------------- #


async def test_refresh_returns_new_pair(client: AsyncClient) -> None:
    """Обновление выдаёт новую пару токенов."""
    issued = await _tokens(client)
    refreshed = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": issued["refresh_token"]}
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["refresh_token"] != issued["refresh_token"]


async def test_refreshed_access_token_works(client: AsyncClient) -> None:
    """Полученный при обновлении access-токен принимается."""
    issued = await _tokens(client)
    new_access = (
        await client.post("/api/v1/auth/refresh", json={"refresh_token": issued["refresh_token"]})
    ).json()["access_token"]
    response = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"}
    )
    assert response.status_code == 200


async def test_refresh_token_is_single_use(client: AsyncClient) -> None:
    """Повторное использование обменянного токена не проходит."""
    issued = await _tokens(client)
    await client.post("/api/v1/auth/refresh", json={"refresh_token": issued["refresh_token"]})
    replay = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": issued["refresh_token"]}
    )
    assert replay.status_code == 401


async def test_reuse_closes_whole_session(client: AsyncClient) -> None:
    """Обнаружение повторного использования закрывает всю цепочку токенов.

    Сценарий кражи: злоумышленник успел обменять токен раньше владельца. Когда
    владелец предъявляет свой экземпляр, различить их нельзя, поэтому сессия
    закрывается — украденная пара тоже перестаёт работать (OWASP, ротация
    refresh-токенов).
    """
    issued = await _tokens(client)
    stolen = (
        await client.post("/api/v1/auth/refresh", json={"refresh_token": issued["refresh_token"]})
    ).json()

    # Владелец предъявляет уже обменянный токен — срабатывает обнаружение.
    assert (
        await client.post("/api/v1/auth/refresh", json={"refresh_token": issued["refresh_token"]})
    ).status_code == 401
    # Токен, полученный «злоумышленником», тоже обесценен.
    assert (
        await client.post("/api/v1/auth/refresh", json={"refresh_token": stolen["refresh_token"]})
    ).status_code == 401


async def test_access_token_not_accepted_as_refresh(client: AsyncClient) -> None:
    """Access-токен нельзя предъявить вместо refresh."""
    issued = await _tokens(client)
    response = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": issued["access_token"]}
    )
    assert response.status_code == 401


# --- Выход из системы (SEC-07) --------------------------------------------- #


async def test_logout_revokes_access_token(client: AsyncClient) -> None:
    """После выхода предъявленный access-токен перестаёт действовать."""
    issued = await _tokens(client)
    headers = {"Authorization": f"Bearer {issued['access_token']}"}
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    assert (await client.post("/api/v1/auth/logout", headers=headers)).status_code == 200
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_logout_invalidates_refresh_token(client: AsyncClient) -> None:
    """Выход закрывает сессию, поэтому её refresh-токен больше не обменивается."""
    issued = await _tokens(client)
    await client.post(
        "/api/v1/auth/logout", headers={"Authorization": f"Bearer {issued['access_token']}"}
    )
    response = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": issued["refresh_token"]}
    )
    assert response.status_code == 401


async def test_logout_does_not_affect_other_sessions(client: AsyncClient) -> None:
    """Выход на одном устройстве не выкидывает пользователя с остальных."""
    first = await _tokens(client)
    second = await _tokens(client)
    await client.post(
        "/api/v1/auth/logout", headers={"Authorization": f"Bearer {first['access_token']}"}
    )
    still_valid = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {second['access_token']}"}
    )
    assert still_valid.status_code == 200


# --- Защита входа (SEC-06) ------------------------------------------------- #


async def test_account_locks_after_repeated_failures(
    client: AsyncClient, valkey: FakeValkey
) -> None:
    """Серия неверных паролей временно блокирует учётную запись."""
    for _ in range(5):
        response = await client.post(
            "/api/v1/auth/login",
            json={"email": "user@example.com", "password": "неверный-пароль"},
        )
        assert response.status_code == 401

    blocked = await client.post(
        "/api/v1/auth/login", json={"email": "user@example.com", "password": PASSWORD}
    )
    assert blocked.status_code == 429


async def test_successful_login_resets_failure_counter(client: AsyncClient) -> None:
    """Успешный вход обнуляет счётчик неудач и блокировка не наступает."""
    for _ in range(4):
        await client.post(
            "/api/v1/auth/login",
            json={"email": "user@example.com", "password": "неверный-пароль"},
        )
    assert await login(client, "user@example.com")

    for _ in range(4):
        await client.post(
            "/api/v1/auth/login",
            json={"email": "user@example.com", "password": "неверный-пароль"},
        )
    assert (
        await client.post(
            "/api/v1/auth/login", json={"email": "user@example.com", "password": PASSWORD}
        )
    ).status_code == 200


async def test_rate_limit_applies_to_unknown_accounts(client: AsyncClient) -> None:
    """Скользящее окно ограничивает и перебор несуществующих адресов."""
    statuses = [
        (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "nobody@example.com", "password": "какой-то-пароль"},
            )
        ).status_code
        for _ in range(12)
    ]
    assert 429 in statuses


async def test_login_does_not_reveal_existing_accounts(client: AsyncClient) -> None:
    """Ответ одинаков для неизвестного адреса и для неверного пароля."""
    unknown = await client.post(
        "/api/v1/auth/login", json={"email": "nobody@example.com", "password": "x" * 12}
    )
    wrong = await client.post(
        "/api/v1/auth/login", json={"email": "user@example.com", "password": "x" * 12}
    )
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json()["detail"] == wrong.json()["detail"]


# --- Регистрация и парольная политика (SEC-08) ----------------------------- #


async def test_public_user_creation_endpoint_removed(client: AsyncClient) -> None:
    """POST /users/ больше не существует: регистрация идёт через /auth/register."""
    response = await client.post(
        "/api/v1/users/",
        json={"email": "new@example.com", "full_name": "Новый", "password": "x" * 12},
    )
    assert response.status_code in {401, 405}


@pytest.mark.parametrize("password", ["короткий", "password", "adminadmin"])
async def test_weak_passwords_rejected(password: str, client: AsyncClient) -> None:
    """Короткие и распространённые пароли отклоняются (SEC-08)."""
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": "new@example.com", "full_name": "Новый", "password": password},
    )
    assert response.status_code == 422


async def test_registration_assigns_base_role_only(client: AsyncClient) -> None:
    """Новая учётная запись получает роль `user`, а не что-то большее."""
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "new@example.com",
            "full_name": "Новый пользователь",
            "password": "достаточно-длинный-пароль",
        },
    )
    assert response.status_code == 201
    assert response.json()["roles"] == ["user"]

    headers = await login(client, "new@example.com", "достаточно-длинный-пароль")
    assert (await client.get("/api/v1/users/", headers=headers)).status_code == 403


async def test_duplicate_registration_rejected(client: AsyncClient) -> None:
    """Повторная регистрация того же адреса отклоняется."""
    response = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "user@example.com",
            "full_name": "Дубликат",
            "password": "достаточно-длинный-пароль",
        },
    )
    assert response.status_code == 409


async def test_inactive_account_cannot_use_existing_token(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """Отключение учётной записи обесценивает уже выданный ей токен."""
    headers = await login(client, "user@example.com")
    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200

    rows = await seeded_db.execute(select(User).where(User.email == "user@example.com"))
    victim = rows.scalars().one()
    assert (await client.delete(f"/api/v1/users/{victim.id}", headers=as_admin)).status_code == 204

    assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 401
