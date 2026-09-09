"""SEC-02, SEC-11, SEC-12: авторство берётся из токена, права разграничены."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import select

from app.db.models import Ticket, User

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

NEW_TICKET = {"subject": "Не работает печать", "body": "Принтер не отвечает", "priority_id": 1}


async def _user_id(db: AsyncSession, email: str) -> object:
    """Найти идентификатор пользователя по адресу."""
    rows = await db.execute(select(User).where(User.email == email))
    return rows.scalars().one().id


async def test_requester_taken_from_token_not_body(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Попытка выдать заявку за чужую игнорируется.

    Прежняя схема принимала requester_id из тела запроса, что позволяло создать
    заявку от имени любого пользователя (SEC-02).
    """
    victim = await _user_id(seeded_db, "other@example.com")
    response = await client.post(
        "/api/v1/tickets/",
        json={**NEW_TICKET, "requester_id": str(victim)},
        headers=as_user,
    )
    assert response.status_code == 201
    assert response.json()["requester_id"] == str(await _user_id(seeded_db, "user@example.com"))


async def test_comment_author_taken_from_token(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Автор комментария — владелец токена, а не значение из тела (SEC-02)."""
    ticket_id = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()[
        "id"
    ]
    response = await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Проверил кабель", "author_id": str(uuid4())},
        headers=as_user,
    )
    assert response.status_code == 201
    assert response.json()["author_id"] == str(await _user_id(seeded_db, "user@example.com"))


async def test_history_actor_taken_from_token(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Автор смены статуса в журнале — владелец токена (SEC-02)."""
    ticket_id = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()[
        "id"
    ]
    changed = await client.patch(
        f"/api/v1/tickets/{ticket_id}/status",
        json={"status_id": 2, "actor_id": str(uuid4())},
        headers=as_agent,
    )
    assert changed.status_code == 200

    history = (await client.get(f"/api/v1/tickets/{ticket_id}/history", headers=as_agent)).json()
    entry = next(item for item in history if item["field"] == "status_id")
    assert entry["actor_id"] == str(await _user_id(seeded_db, "agent@example.com"))


async def test_update_cannot_reassign_requester(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Обновление заявки не переписывает заявителя (SEC-11, mass assignment)."""
    created = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()
    response = await client.patch(
        f"/api/v1/tickets/{created['id']}",
        json={"subject": "Новая тема заявки", "requester_id": str(uuid4())},
        headers=as_user,
    )
    assert response.status_code == 200
    assert response.json()["subject"] == "Новая тема заявки"
    assert response.json()["requester_id"] == created["requester_id"]


async def test_user_sees_only_own_tickets(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Обычный пользователь не видит чужие заявки в списке."""
    foreign = Ticket(
        subject="Чужая заявка",
        body="Не должна быть видна",
        requester_id=await _user_id(seeded_db, "other@example.com"),
        status_id=1,
        priority_id=1,
    )
    seeded_db.add(foreign)
    await seeded_db.commit()
    await seeded_db.refresh(foreign)

    await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)
    page = (await client.get("/api/v1/tickets/", headers=as_user)).json()
    assert [t["subject"] for t in page["items"]] == [NEW_TICKET["subject"]]
    assert page["total"] == 1


async def test_foreign_ticket_hidden_as_not_found(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Чужая заявка отдаёт 404, а не 403: 403 подтвердил бы её существование."""
    foreign = Ticket(
        subject="Чужая заявка",
        body="Не должна быть видна",
        requester_id=await _user_id(seeded_db, "other@example.com"),
        status_id=1,
        priority_id=1,
    )
    seeded_db.add(foreign)
    await seeded_db.commit()
    await seeded_db.refresh(foreign)
    assert (await client.get(f"/api/v1/tickets/{foreign.id}", headers=as_user)).status_code == 404


async def test_agent_sees_all_tickets(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Сотруднику поддержки доступны заявки всех пользователей."""
    await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)
    assert (await client.get("/api/v1/tickets/", headers=as_agent)).json()["total"] == 1


async def test_user_cannot_change_status(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Смена статуса — операция сотрудника поддержки."""
    ticket_id = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()[
        "id"
    ]
    response = await client.patch(
        f"/api/v1/tickets/{ticket_id}/status", json={"status_id": 2}, headers=as_user
    )
    assert response.status_code == 403


async def test_user_cannot_grant_himself_admin(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Ключевая проверка SEC-01: самостоятельное повышение прав невозможно."""
    user_id = await _user_id(seeded_db, "user@example.com")
    response = await client.post(
        f"/api/v1/users/{user_id}/roles", json={"role_id": 1}, headers=as_user
    )
    assert response.status_code == 403
    assert (await client.get("/api/v1/auth/me", headers=as_user)).json()["roles"] == ["user"]


async def test_user_cannot_list_all_users(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Список пользователей закрыт: он служил словарём адресов для перебора."""
    assert (await client.get("/api/v1/users/", headers=as_user)).status_code == 403


async def test_agent_can_list_users(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Сотруднику список пользователей нужен для назначения исполнителей."""
    assert (await client.get("/api/v1/users/", headers=as_agent)).status_code == 200


async def test_internal_comments_hidden_from_requester(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Внутренняя заметка агента не видна заявителю (SEC-12)."""
    ticket_id = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()[
        "id"
    ]
    await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Похоже на аппаратный сбой", "is_internal": True},
        headers=as_agent,
    )
    await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Заявка принята в работу", "is_internal": False},
        headers=as_agent,
    )

    visible = (await client.get(f"/api/v1/tickets/{ticket_id}/comments", headers=as_user)).json()
    assert [c["body"] for c in visible] == ["Заявка принята в работу"]

    full = (await client.get(f"/api/v1/tickets/{ticket_id}/comments", headers=as_agent)).json()
    assert len(full) == 2


async def test_requester_cannot_create_internal_comment(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Заявитель не может пометить свой комментарий как внутренний."""
    ticket_id = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()[
        "id"
    ]
    response = await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": "Внутренняя заметка", "is_internal": True},
        headers=as_user,
    )
    assert response.status_code == 403


async def test_only_admin_manages_reference_data(
    client: AsyncClient, as_agent: dict[str, str], as_admin: dict[str, str]
) -> None:
    """Справочники читают все, изменяет только администратор."""
    assert (await client.get("/api/v1/categories/", headers=as_agent)).status_code == 200
    payload = {"name": "Оборудование"}
    assert (
        await client.post("/api/v1/categories/", json=payload, headers=as_agent)
    ).status_code == 403
    assert (
        await client.post("/api/v1/categories/", json=payload, headers=as_admin)
    ).status_code == 201


async def test_admin_cannot_drop_own_admin_role(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """Администратор не может обезглавить систему, сняв роль с самого себя."""
    admin_id = await _user_id(seeded_db, "admin@example.com")
    roles = (await client.get(f"/api/v1/users/{admin_id}/roles", headers=as_admin)).json()
    response = await client.delete(
        f"/api/v1/users/{admin_id}/roles/{roles[0]['role_id']}", headers=as_admin
    )
    assert response.status_code == 422


async def test_role_reference_is_admin_only(
    client: AsyncClient, as_agent: dict[str, str], as_admin: dict[str, str]
) -> None:
    """Справочник ролей доступен администратору и закрыт для остальных.

    Он нужен админ-панели, чтобы показать названия ролей: ``/users/{id}/roles``
    отдаёт только идентификаторы.
    """
    assert (await client.get("/api/v1/roles/", headers=as_agent)).status_code == 403

    response = await client.get("/api/v1/roles/", headers=as_admin)
    assert response.status_code == 200
    assert {role["name"] for role in response.json()} == {"admin", "agent", "user"}
