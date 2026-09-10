"""Назначение исполнителя и автомаршрутизация по категории (M10).

Проверяется и правило доступа, и само правило предметной области: назначить
можно только активного сотрудника поддержки, и делать это вправе только он сам.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.deps import ROLE_AGENT, ROLE_USER
from app.repositories import reference as reference_repo
from app.repositories import users as users_repo
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

NEW_TICKET = {"subject": "Не работает VPN", "body": "Клиент не подключается", "priority_id": 1}


async def _user_id(db: AsyncSession, email: str) -> str:
    """Идентификатор пользователя по адресу."""
    user = await users_repo.get_by_email(db, email)
    assert user is not None
    return str(user.id)


async def _create(
    client: AsyncClient, headers: dict[str, str], **extra: object
) -> dict[str, object]:
    """Завести заявку через API и вернуть её представление."""
    response = await client.post("/api/v1/tickets/", json={**NEW_TICKET, **extra}, headers=headers)
    assert response.status_code == 201, response.text
    return dict(response.json())


async def _route_category_to(db: AsyncSession, team_id: int) -> None:
    """Задать правило маршрутизации: категория 1 обслуживается командой."""
    category = await reference_repo.get_category(db, 1)
    assert category is not None
    category.team_id = team_id
    await db.commit()


# --- Назначение ------------------------------------------------------------- #


async def test_agent_assigns_ticket(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Сотрудник назначает исполнителя, и заявка это отражает."""
    ticket = await _create(client, as_user)
    agent_id = await _user_id(seeded_db, "agent@example.com")

    response = await client.patch(
        f"/api/v1/tickets/{ticket['id']}/assign",
        json={"assignee_id": agent_id},
        headers=as_agent,
    )
    assert response.status_code == 200, response.text
    assert response.json()["assignee_id"] == agent_id
    assert response.json()["assignee"]["email"] == "agent@example.com"


async def test_assignment_can_be_cleared(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Пустое значение снимает исполнителя и возвращает заявку в очередь."""
    ticket = await _create(client, as_user)
    agent_id = await _user_id(seeded_db, "agent@example.com")
    await client.patch(
        f"/api/v1/tickets/{ticket['id']}/assign",
        json={"assignee_id": agent_id},
        headers=as_agent,
    )

    response = await client.patch(
        f"/api/v1/tickets/{ticket['id']}/assign", json={"assignee_id": None}, headers=as_agent
    )
    assert response.status_code == 200
    assert response.json()["assignee_id"] is None


async def test_requester_cannot_assign(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Заявитель не распоряжается очередью поддержки."""
    ticket = await _create(client, as_user)
    agent_id = await _user_id(seeded_db, "agent@example.com")

    response = await client.patch(
        f"/api/v1/tickets/{ticket['id']}/assign",
        json={"assignee_id": agent_id},
        headers=as_user,
    )
    assert response.status_code == 403


async def test_assignment_requires_token(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Без токена назначение не выполняется."""
    ticket = await _create(client, as_user)
    response = await client.patch(f"/api/v1/tickets/{ticket['id']}/assign", json={})
    assert response.status_code == 401


async def test_requester_cannot_become_assignee(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Исполнителем может быть только сотрудник поддержки.

    Назначив заявителя, заявку убрали бы из очереди поддержки, оставив её
    нерешённой: сам себе он помочь не может.
    """
    ticket = await _create(client, as_user)
    requester_id = await _user_id(seeded_db, "user@example.com")

    response = await client.patch(
        f"/api/v1/tickets/{ticket['id']}/assign",
        json={"assignee_id": requester_id},
        headers=as_agent,
    )
    assert response.status_code == 422
    assert "сотрудник" in response.json()["detail"].lower()


async def test_inactive_agent_cannot_become_assignee(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Отключённой учётной записи заявку не поручают."""
    retired = await factories.create_user(
        seeded_db, email="retired@example.com", role=ROLE_AGENT, is_active=False
    )
    await seeded_db.commit()
    ticket = await _create(client, as_user)

    response = await client.patch(
        f"/api/v1/tickets/{ticket['id']}/assign",
        json={"assignee_id": str(retired.id)},
        headers=as_agent,
    )
    assert response.status_code == 422


async def test_unknown_assignee_rejected(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Несуществующий исполнитель отвергается с понятным текстом."""
    ticket = await _create(client, as_user)
    response = await client.patch(
        f"/api/v1/tickets/{ticket['id']}/assign",
        json={"assignee_id": "00000000-0000-0000-0000-000000000000"},
        headers=as_agent,
    )
    assert response.status_code == 422


# --- Автомаршрутизация ------------------------------------------------------ #


async def test_ticket_routed_to_category_team(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Заявка категории попадает в очередь её команды и получает исполнителя."""
    agent = await users_repo.get_by_email(seeded_db, "agent@example.com")
    assert agent is not None
    team = await factories.create_team(seeded_db, members=[agent.id])
    await _route_category_to(seeded_db, team.id)

    ticket = await _create(client, as_user, category_id=1)
    assert ticket["team_id"] == team.id
    assert ticket["assignee_id"] == str(agent.id)


async def test_ticket_without_category_stays_unrouted(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Заявка без категории остаётся в общей очереди — это штатный случай."""
    ticket = await _create(client, as_user)
    assert ticket["team_id"] is None
    assert ticket["assignee_id"] is None


async def test_routing_picks_least_loaded_member(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Из двух сотрудников заявку получает менее загруженный."""
    busy = await users_repo.get_by_email(seeded_db, "agent@example.com")
    assert busy is not None
    free = await factories.create_user(seeded_db, email="free@example.com", role=ROLE_AGENT)
    requester = await users_repo.get_by_email(seeded_db, "user@example.com")
    assert requester is not None

    await factories.create_ticket(seeded_db, requester_id=requester.id, assignee_id=busy.id)
    await factories.create_ticket(seeded_db, requester_id=requester.id, assignee_id=busy.id)

    team = await factories.create_team(seeded_db, members=[busy.id, free.id])
    await _route_category_to(seeded_db, team.id)

    ticket = await _create(client, as_user, category_id=1)
    assert ticket["assignee_id"] == str(free.id)


async def test_routing_ignores_inactive_team(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Расформированная команда заявок не получает."""
    agent = await users_repo.get_by_email(seeded_db, "agent@example.com")
    assert agent is not None
    team = await factories.create_team(seeded_db, members=[agent.id], is_active=False)
    await _route_category_to(seeded_db, team.id)

    ticket = await _create(client, as_user, category_id=1)
    assert ticket["team_id"] is None


async def test_empty_team_leaves_ticket_unassigned(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Заявка уходит в очередь команды даже без свободного исполнителя."""
    team = await factories.create_team(seeded_db)
    await _route_category_to(seeded_db, team.id)

    ticket = await _create(client, as_user, category_id=1)
    assert ticket["team_id"] == team.id
    assert ticket["assignee_id"] is None


async def test_team_filter_narrows_list(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str], as_user: dict[str, str]
) -> None:
    """Фильтр по команде показывает только её очередь."""
    requester = await users_repo.get_by_email(seeded_db, "user@example.com")
    assert requester is not None
    team = await factories.create_team(seeded_db)
    await factories.create_ticket(seeded_db, requester_id=requester.id, team_id=team.id)
    await factories.create_ticket(seeded_db, requester_id=requester.id)
    await seeded_db.commit()

    page = (await client.get(f"/api/v1/tickets/?team_id={team.id}", headers=as_agent)).json()
    assert page["total"] == 1
    assert page["items"][0]["team_id"] == team.id


async def test_requester_filter_cannot_widen_scope(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Фильтры не расширяют выборку заявителя до чужих заявок (SEC-10).

    Роль ``user`` видит только свои заявки; фильтр по исполнителю — это сужение
    уже ограниченной выборки, а не обход ограничения.
    """
    other = await users_repo.get_by_email(seeded_db, "other@example.com")
    agent = await users_repo.get_by_email(seeded_db, "agent@example.com")
    assert other is not None
    assert agent is not None
    await factories.create_ticket(seeded_db, requester_id=other.id, assignee_id=agent.id)
    await seeded_db.commit()

    page = (await client.get(f"/api/v1/tickets/?assignee_id={agent.id}", headers=as_user)).json()
    assert page["total"] == 0


async def test_user_role_is_not_assignable(seeded_db: AsyncSession) -> None:
    """Роль заявителя не входит в число назначаемых.

    Проверка списка, а не поведения: расширить его правкой одной строки легко, и
    тест фиксирует, что это осознанное решение.
    """
    from app.services.tickets import _ASSIGNABLE_ROLES  # noqa: PLC0415

    assert ROLE_USER not in _ASSIGNABLE_ROLES
