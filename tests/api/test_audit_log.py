"""Полный журнал изменений заявки (DATA-08).

До M10 журнал заполнялся только при смене статуса и добавлении комментария:
изменение темы, приоритета, категории и срока не оставляло следа. Здесь
проверяется, что след остаётся у каждого изменения и что по нему восстановима
хронология.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.domain.audit import AuditAction
from app.repositories import users as users_repo
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

NEW_TICKET = {"subject": "Не открывается почта", "body": "Outlook не запускается", "priority_id": 1}


async def _ticket(client: AsyncClient, headers: dict[str, str]) -> int:
    """Создать заявку и вернуть её идентификатор."""
    response = await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=headers)
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


async def _history(
    client: AsyncClient, ticket_id: int, headers: dict[str, str]
) -> list[dict[str, object]]:
    """Прочитать журнал заявки."""
    response = await client.get(f"/api/v1/tickets/{ticket_id}/history", headers=headers)
    assert response.status_code == 200, response.text
    return list(response.json())


async def test_creation_is_recorded(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Создание заявки попадает в журнал."""
    ticket_id = await _ticket(client, as_user)
    entries = await _history(client, ticket_id, as_user)
    assert [entry["action"] for entry in entries] == [AuditAction.CREATED]


async def test_field_update_is_recorded(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Изменение полей записывается со старым и новым значением.

    Раньше PUT менял тему, приоритет и срок, не записав ни строки, и по журналу
    нельзя было понять, кто и когда поднял приоритет заявки.
    """
    ticket_id = await _ticket(client, as_user)
    response = await client.patch(
        f"/api/v1/tickets/{ticket_id}",
        json={"subject": "Не открывается почта на ноутбуке", "priority_id": 2},
        headers=as_user,
    )
    assert response.status_code == 200, response.text

    updates = {
        entry["field"]: entry
        for entry in await _history(client, ticket_id, as_user)
        if entry["action"] == AuditAction.UPDATED
    }
    assert set(updates) == {"subject", "priority_id"}
    assert updates["priority_id"]["old_value"] == "1"
    assert updates["priority_id"]["new_value"] == "2"


async def test_single_request_shares_one_changeset(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Поля, изменённые одним запросом, связаны общим идентификатором.

    Без него две правки, сделанные одной операцией, неотличимы от двух
    последовательных: отметки времени расходятся на микросекунды.
    """
    ticket_id = await _ticket(client, as_user)
    await client.patch(
        f"/api/v1/tickets/{ticket_id}",
        json={"subject": "Другая формулировка темы", "priority_id": 2},
        headers=as_user,
    )
    await client.patch(f"/api/v1/tickets/{ticket_id}", json={"priority_id": 1}, headers=as_user)

    updates = [
        entry
        for entry in await _history(client, ticket_id, as_user)
        if entry["action"] == AuditAction.UPDATED
    ]
    changesets = {entry["changeset_id"] for entry in updates}
    assert len(updates) == 3
    assert len(changesets) == 2


async def test_unchanged_value_leaves_no_trace(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Запрос, ничего не изменивший, журнал не засоряет."""
    ticket_id = await _ticket(client, as_user)
    before = len(await _history(client, ticket_id, as_user))

    response = await client.patch(
        f"/api/v1/tickets/{ticket_id}", json={"priority_id": 1}, headers=as_user
    )
    assert response.status_code == 200
    assert len(await _history(client, ticket_id, as_user)) == before


async def test_status_change_is_categorised(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Смена статуса помечается собственной категорией действия."""
    ticket_id = await _ticket(client, as_user)
    response = await client.patch(
        f"/api/v1/tickets/{ticket_id}/status", json={"status_id": 2}, headers=as_agent
    )
    assert response.status_code == 200, response.text

    entry = next(
        item
        for item in await _history(client, ticket_id, as_user)
        if item["action"] == AuditAction.STATUS_CHANGED
    )
    assert entry["old_value"] == "1"
    assert entry["new_value"] == "2"


async def test_assignment_is_categorised(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Назначение исполнителя отличимо от прочих правок."""
    agent = await users_repo.get_by_email(seeded_db, "agent@example.com")
    assert agent is not None
    ticket_id = await _ticket(client, as_user)

    await client.patch(
        f"/api/v1/tickets/{ticket_id}/assign",
        json={"assignee_id": str(agent.id)},
        headers=as_agent,
    )
    entry = next(
        item
        for item in await _history(client, ticket_id, as_user)
        if item["action"] == AuditAction.ASSIGNED
    )
    assert entry["old_value"] is None
    assert entry["new_value"] == str(agent.id)


async def test_comment_is_recorded(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Комментарий отмечается в журнале, но его текст туда не переносится.

    Журнал показывает, что переписка велась; содержание живёт в комментариях, где
    к нему применяются правила видимости внутренних заметок.
    """
    ticket_id = await _ticket(client, as_user)
    await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Перезагрузка не помогла"},
        headers=as_user,
    )

    entry = next(
        item
        for item in await _history(client, ticket_id, as_user)
        if item["action"] == AuditAction.COMMENTED
    )
    assert entry["new_value"] == "public"
    assert "Перезагрузка" not in str(entry)


async def test_routing_is_attributed_to_system(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Автомаршрутизация записывается без человека-автора.

    ``actor_id = null`` означает «сделала система»: подставлять сюда заявителя
    было бы неправдой — команду выбрал не он.
    """
    from app.repositories import reference as reference_repo  # noqa: PLC0415

    team = await factories.create_team(seeded_db)
    category = await reference_repo.get_category(seeded_db, 1)
    assert category is not None
    category.team_id = team.id
    await seeded_db.commit()

    response = await client.post(
        "/api/v1/tickets/", json={**NEW_TICKET, "category_id": 1}, headers=as_user
    )
    ticket_id = response.json()["id"]

    routed = [
        entry
        for entry in await _history(client, ticket_id, as_user)
        if entry["action"] == AuditAction.ROUTED
    ]
    assert {entry["field"] for entry in routed} == {"team_id", "assignee_id"}
    assert all(entry["actor_id"] is None for entry in routed)


async def test_history_is_scoped_to_owner(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Журнал чужой заявки недоступен: он раскрывал бы её содержание."""
    other = await users_repo.get_by_email(seeded_db, "other@example.com")
    assert other is not None
    ticket = await factories.create_ticket(seeded_db, requester_id=other.id)
    await seeded_db.commit()

    response = await client.get(f"/api/v1/tickets/{ticket.id}/history", headers=as_user)
    assert response.status_code == 404
