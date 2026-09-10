"""Команды поддержки: доступ и правила состава (M10)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.core.deps import ROLE_AGENT
from app.repositories import users as users_repo
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

NEW_TEAM = {"code": "infra", "name": "Инфраструктура", "description": "Серверы и сеть"}


async def test_admin_creates_team(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Администратор заводит команду."""
    response = await client.post("/api/v1/teams/", json=NEW_TEAM, headers=as_admin)
    assert response.status_code == 201, response.text
    assert response.json()["code"] == "infra"
    assert response.json()["is_active"] is True


async def test_duplicate_code_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Код команды уникален: по нему её ищут в фильтрах и настройках."""
    await client.post("/api/v1/teams/", json=NEW_TEAM, headers=as_admin)
    response = await client.post("/api/v1/teams/", json=NEW_TEAM, headers=as_admin)
    assert response.status_code == 409


@pytest.mark.parametrize("code", ["Инфра", "with space", "A", "ВЕРХНИЙ"])
async def test_code_must_be_url_safe(
    client: AsyncClient, as_admin: dict[str, str], code: str
) -> None:
    """Код ограничен латиницей: он попадает в URL и в фильтры интерфейса."""
    response = await client.post(
        "/api/v1/teams/", json={**NEW_TEAM, "code": code}, headers=as_admin
    )
    assert response.status_code == 422


async def test_agent_reads_but_does_not_write(
    client: AsyncClient, as_admin: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Сотрудник видит команды, но не меняет их состав направлений."""
    await client.post("/api/v1/teams/", json=NEW_TEAM, headers=as_admin)

    assert (await client.get("/api/v1/teams/", headers=as_agent)).status_code == 200
    assert (
        await client.post("/api/v1/teams/", json={**NEW_TEAM, "code": "net"}, headers=as_agent)
    ).status_code == 403


async def test_requester_sees_no_teams(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Заявителю структура поддержки не показывается."""
    assert (await client.get("/api/v1/teams/", headers=as_user)).status_code == 403


async def test_team_endpoints_require_token(client: AsyncClient) -> None:
    """Без токена раздел недоступен."""
    assert (await client.get("/api/v1/teams/")).status_code == 401


async def test_member_added_and_listed(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """Сотрудник включается в команду и виден в её составе с именем и адресом."""
    agent = await users_repo.get_by_email(seeded_db, "agent@example.com")
    assert agent is not None
    team = (await client.post("/api/v1/teams/", json=NEW_TEAM, headers=as_admin)).json()

    response = await client.post(
        f"/api/v1/teams/{team['id']}/members",
        json={"user_id": str(agent.id)},
        headers=as_admin,
    )
    assert response.status_code == 201, response.text
    assert response.json()["email"] == "agent@example.com"

    members = (await client.get(f"/api/v1/teams/{team['id']}/members", headers=as_admin)).json()
    assert [item["user_id"] for item in members] == [str(agent.id)]


async def test_requester_cannot_join_support_team(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """В очередь исполнителей попадают только сотрудники.

    Заявитель в составе команды получил бы заявку, которую не вправе даже
    открыть.
    """
    requester = await users_repo.get_by_email(seeded_db, "user@example.com")
    assert requester is not None
    team = (await client.post("/api/v1/teams/", json=NEW_TEAM, headers=as_admin)).json()

    response = await client.post(
        f"/api/v1/teams/{team['id']}/members",
        json={"user_id": str(requester.id)},
        headers=as_admin,
    )
    assert response.status_code == 422


async def test_duplicate_membership_rejected(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """Повторное включение в ту же команду отвергается понятной ошибкой."""
    agent = await users_repo.get_by_email(seeded_db, "agent@example.com")
    assert agent is not None
    team = (await client.post("/api/v1/teams/", json=NEW_TEAM, headers=as_admin)).json()
    body = {"user_id": str(agent.id)}

    await client.post(f"/api/v1/teams/{team['id']}/members", json=body, headers=as_admin)
    response = await client.post(f"/api/v1/teams/{team['id']}/members", json=body, headers=as_admin)
    assert response.status_code == 409


async def test_member_removed_keeps_assigned_tickets(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """Исключение из команды не обезличивает уже назначенные заявки.

    Иначе перевод сотрудника разом снял бы исполнителя с десятков заявок в
    работе, и восстанавливать пришлось бы вручную.
    """
    agent = await factories.create_user(seeded_db, email="ops@example.com", role=ROLE_AGENT)
    requester = await users_repo.get_by_email(seeded_db, "user@example.com")
    assert requester is not None
    team = await factories.create_team(seeded_db, members=[agent.id])
    ticket = await factories.create_ticket(
        seeded_db, requester_id=requester.id, assignee_id=agent.id, team_id=team.id
    )
    await seeded_db.commit()

    response = await client.delete(f"/api/v1/teams/{team.id}/members/{agent.id}", headers=as_admin)
    assert response.status_code == 204

    kept = (await client.get(f"/api/v1/tickets/{ticket.id}", headers=as_admin)).json()
    assert kept["assignee_id"] == str(agent.id)


async def test_deleting_team_returns_tickets_to_common_queue(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """Расформирование команды не удаляет её заявки.

    Внешний ключ объявлен с ``ON DELETE SET NULL``; на SQLite это правило не
    исполняется, поэтому проверяется сам факт удаления, а поведение ключа — в
    интеграционных тестах.
    """
    team = await factories.create_team(seeded_db)
    await seeded_db.commit()

    assert (await client.delete(f"/api/v1/teams/{team.id}", headers=as_admin)).status_code == 204
    assert (await client.get(f"/api/v1/teams/{team.id}", headers=as_admin)).status_code == 404


async def test_unknown_team_gives_not_found(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Несуществующая команда — 404 с текстом, а не 500."""
    response = await client.get("/api/v1/teams/9999", headers=as_admin)
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
