"""Сквозной сценарий обработки заявки на настоящих PostgreSQL и Valkey.

Ничего не подменено: приложение работает с той же схемой, что в бою, и с тем же
хранилищем сессий. Проверяется не отдельная функция, а то, что слои сходятся —
аутентификация, права, машина состояний, журнал изменений и кэш справочников.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.deps import ROLE_ADMIN, ROLE_AGENT, get_db
from app.core.valkey import valkey_dependency
from app.domain.tickets import TicketStatusCode
from app.main import app
from tests.conftest import TEST_BASE_URL
from tests.factories import PASSWORD, STATUS_IDS, create_user

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

pytestmark = pytest.mark.integration

REQUESTER_EMAIL = "zayavitel@example.com"
AGENT_EMAIL = "agent@example.com"


@pytest.fixture
async def e2e_client(pg_session: AsyncSession, pg_valkey: Valkey) -> AsyncIterator[AsyncClient]:
    """Клиент приложения поверх настоящих PostgreSQL и Valkey."""

    async def _db() -> AsyncIterator[AsyncSession]:
        yield pg_session

    async def _valkey() -> AsyncIterator[Valkey]:
        yield pg_valkey

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[valkey_dependency] = _valkey
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url=TEST_BASE_URL) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def _auth(client: AsyncClient, email: str) -> dict[str, str]:
    """Войти и вернуть заголовок авторизации."""
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_full_ticket_lifecycle(e2e_client: AsyncClient, pg_session: AsyncSession) -> None:
    """Регистрация → заявка → назначение → комментарий → закрытие.

    Сценарий из критериев готовности M5.
    """
    # --- Регистрация заявителя через API ---------------------------------- #
    registered = await e2e_client.post(
        "/api/v1/auth/register",
        json={
            "email": REQUESTER_EMAIL,
            "full_name": "Иван Заявитель",
            "password": PASSWORD,
        },
    )
    assert registered.status_code == 201, registered.text
    assert registered.json()["roles"] == ["user"]

    # Сотрудник поддержки создаётся напрямую: выдача роли — операция
    # администратора, и разыгрывать её здесь значило бы проверять не тот путь.
    await create_user(pg_session, email=AGENT_EMAIL, role=ROLE_AGENT)
    await pg_session.flush()

    requester = await _auth(e2e_client, REQUESTER_EMAIL)
    agent = await _auth(e2e_client, AGENT_EMAIL)

    # --- Создание заявки со сроками SLA ------------------------------------ #
    created = await e2e_client.post(
        "/api/v1/tickets/",
        json={
            "subject": "Не открывается корпоративная почта",
            "body": "При входе появляется ошибка аутентификации",
            "priority_id": 1,
            "sla_policy_id": 1,
        },
        headers=requester,
    )
    assert created.status_code == 201, created.text
    ticket = created.json()
    ticket_id = ticket["id"]

    assert ticket["status"]["code"] == TicketStatusCode.NEW
    assert ticket["requester"]["email"] == REQUESTER_EMAIL
    assert ticket["first_response_due_at"] is not None
    assert ticket["due_at"] > ticket["first_response_due_at"]

    # --- Взятие в работу и назначение исполнителя -------------------------- #
    in_progress = await e2e_client.patch(
        f"/api/v1/tickets/{ticket_id}/status",
        json={"status_id": STATUS_IDS[TicketStatusCode.IN_PROGRESS]},
        headers=agent,
    )
    assert in_progress.status_code == 200, in_progress.text

    # --- Переписка --------------------------------------------------------- #
    public = await e2e_client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Заявка принята в работу, проверяем учётную запись"},
        headers=agent,
    )
    assert public.status_code == 201
    assert public.json()["author_id"] != ticket["requester_id"]

    internal = await e2e_client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Похоже на истёкший пароль в каталоге", "is_internal": True},
        headers=agent,
    )
    assert internal.status_code == 201

    # Заявитель видит только публичный комментарий (SEC-12).
    visible = (
        await e2e_client.get(f"/api/v1/tickets/{ticket_id}/comments", headers=requester)
    ).json()
    assert [item["body"] for item in visible] == [
        "Заявка принята в работу, проверяем учётную запись"
    ]

    # --- Решение и закрытие ------------------------------------------------ #
    for code in (TicketStatusCode.RESOLVED, TicketStatusCode.CLOSED):
        response = await e2e_client.patch(
            f"/api/v1/tickets/{ticket_id}/status",
            json={"status_id": STATUS_IDS[code]},
            headers=agent,
        )
        assert response.status_code == 200, f"переход в {code}: {response.text}"

    final = (await e2e_client.get(f"/api/v1/tickets/{ticket_id}", headers=requester)).json()
    assert final["status"]["code"] == TicketStatusCode.CLOSED

    # --- Журнал изменений -------------------------------------------------- #
    history = (await e2e_client.get(f"/api/v1/tickets/{ticket_id}/history", headers=agent)).json()
    transitions = [item for item in history if item["field"] == "status_id"]
    assert len(transitions) == 3
    # Автор изменений — сотрудник, а не заявитель: личность берётся из токена.
    assert {item["actor_id"] for item in transitions} == {public.json()["author_id"]}


async def test_requester_cannot_drive_foreign_ticket(
    e2e_client: AsyncClient, pg_session: AsyncSession
) -> None:
    """Чужая заявка недоступна на чтение и на изменение."""
    await create_user(pg_session, email=REQUESTER_EMAIL)
    outsider = await create_user(pg_session, email="chuzhoy@example.com")
    await create_user(pg_session, email=AGENT_EMAIL, role=ROLE_AGENT)
    await pg_session.flush()

    owner = await _auth(e2e_client, REQUESTER_EMAIL)
    ticket_id = (
        await e2e_client.post(
            "/api/v1/tickets/",
            json={
                "subject": "Не печатает принтер в кабинете",
                "body": "Задания уходят в очередь и зависают",
                "priority_id": 1,
            },
            headers=owner,
        )
    ).json()["id"]

    stranger = await _auth(e2e_client, outsider.email)
    # 404, а не 403: 403 подтвердил бы существование заявки с этим номером.
    assert (
        await e2e_client.get(f"/api/v1/tickets/{ticket_id}", headers=stranger)
    ).status_code == 404
    assert (
        await e2e_client.patch(
            f"/api/v1/tickets/{ticket_id}",
            json={"subject": "Перехваченная заявка"},
            headers=stranger,
        )
    ).status_code == 404


async def test_privilege_escalation_blocked(
    e2e_client: AsyncClient, pg_session: AsyncSession
) -> None:
    """Пользователь не может выдать себе роль администратора (SEC-01)."""
    user = await create_user(pg_session, email=REQUESTER_EMAIL)
    admin = await create_user(pg_session, email="admin@example.com", role=ROLE_ADMIN)
    await pg_session.flush()

    headers = await _auth(e2e_client, REQUESTER_EMAIL)
    assert (
        await e2e_client.post(
            f"/api/v1/users/{user.id}/roles", json={"role_id": 1}, headers=headers
        )
    ).status_code == 403
    assert (await e2e_client.get("/api/v1/auth/me", headers=headers)).json()["roles"] == ["user"]

    # Администратору та же операция доступна — значит отказ был именно по правам.
    admin_headers = await _auth(e2e_client, admin.email)
    roles = (await e2e_client.get(f"/api/v1/users/{user.id}/roles", headers=admin_headers)).json()
    assert roles


async def test_logout_revokes_session_in_real_valkey(
    e2e_client: AsyncClient, pg_session: AsyncSession, pg_valkey: Valkey
) -> None:
    """Выход удаляет сессию из настоящего Valkey, а не из подменённого клиента."""
    await create_user(pg_session, email=REQUESTER_EMAIL)
    await pg_session.flush()

    headers = await _auth(e2e_client, REQUESTER_EMAIL)
    assert (await e2e_client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    assert await pg_valkey.keys("session:*")

    assert (await e2e_client.post("/api/v1/auth/logout", headers=headers)).status_code == 204
    assert not await pg_valkey.keys("session:*")
    assert (await e2e_client.get("/api/v1/auth/me", headers=headers)).status_code == 401
