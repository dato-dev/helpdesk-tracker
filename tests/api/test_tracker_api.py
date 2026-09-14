"""Настройка подключений к трекерам и связывание заявок (M12).

Проверяется то, что отличает этот раздел от обычного CRUD: подключение заводит
канал наружу и потому закрыто администратором, ключ приложения не возвращается
никогда, а кнопка «завести задачу» отвечает «поставлено в очередь», а не
«создано».
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from app.domain.trackers import LinkState, TrackerKind
from app.repositories import users as users_repo
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

ENDPOINT = "/api/v1/trackers/"
KEY = "-----BEGIN RSA PRIVATE KEY-----\nfake\n-----END RSA PRIVATE KEY-----"
SECRET = "webhook-secret-of-sufficient-length"


def _payload(**overrides: Any) -> dict[str, Any]:
    """Новое подключение к GitHub."""
    return {
        "code": "backend-github",
        "name": "Бэкенд на GitHub",
        "kind": "github",
        "base_url": "https://api.github.com",
        "project": "team/backend",
        "webhook_secret": SECRET,
        "github": {"app_id": "123456", "installation_id": "7890123", "private_key": KEY},
        **overrides,
    }


async def _ticket(db: AsyncSession) -> Any:
    """Заявка обычного пользователя."""
    user = await users_repo.get_by_email(db, "user@example.com")
    assert user is not None
    ticket = await factories.create_ticket(db, requester_id=user.id)
    await db.commit()
    return ticket


# --- Права -------------------------------------------------------------------- #


@pytest.mark.parametrize("method", ["get", "post"])
async def test_settings_require_admin(
    client: AsyncClient, as_agent: dict[str, str], method: str
) -> None:
    """Подключение трекера — канал наружу, и заводит его администратор."""
    call = getattr(client, method)
    response = await call(
        ENDPOINT, headers=as_agent, **({"json": _payload()} if method == "post" else {})
    )
    assert response.status_code == 403


async def test_settings_require_token(client: AsyncClient) -> None:
    """Без токена раздел закрыт."""
    assert (await client.get(ENDPOINT)).status_code == 401


async def test_user_cannot_link_ticket(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Заявитель не отдаёт свою заявку разработчикам сам.

    Решать, что обращение пора завести задачей, — работа поддержки.
    """
    ticket = await _ticket(seeded_db)
    tracker = await factories.create_tracker(seeded_db, kind=TrackerKind.GITHUB)
    await seeded_db.commit()

    response = await client.post(
        f"/api/v1/trackers/links/{ticket.id}",
        json={"connection_id": tracker.id},
        headers=as_user,
    )
    assert response.status_code == 403


async def test_user_sees_links_of_own_ticket_only(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Список связей чужой заявки — те же чужие данные, только в другом разрезе."""
    other = await users_repo.get_by_email(seeded_db, "other@example.com")
    assert other is not None
    foreign = await factories.create_ticket(seeded_db, requester_id=other.id)
    await seeded_db.commit()

    response = await client.get(f"/api/v1/trackers/links/{foreign.id}", headers=as_user)
    assert response.status_code == 404


# --- Секреты ---------------------------------------------------------------------- #


async def test_private_key_never_returned(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Приватный ключ не возвращается ни при создании, ни в списке.

    Ключ подписывает JWT приложения: утёкший, он даёт доступ ко всем
    репозиториям установки.
    """
    created = await client.post(ENDPOINT, json=_payload(), headers=as_admin)
    assert created.status_code == 201
    assert KEY not in json.dumps(created.json(), ensure_ascii=False)

    listed = await client.get(ENDPOINT, headers=as_admin)
    assert KEY not in json.dumps(listed.json(), ensure_ascii=False)


async def test_webhook_secret_never_returned(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Секрет вебхука наружу не отдаётся — только признак, что он задан."""
    created = await client.post(ENDPOINT, json=_payload(), headers=as_admin)

    body = created.json()
    assert SECRET not in json.dumps(body, ensure_ascii=False)
    assert body["has_webhook_secret"] is True


async def test_empty_key_keeps_the_previous_one(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Пустой ключ при изменении означает «оставить прежний».

    Иначе правка названия требовала бы вводить ключ заново — то есть держать
    его под рукой в переписке.
    """
    created = (await client.post(ENDPOINT, json=_payload(), headers=as_admin)).json()

    updated = await client.patch(
        f"{ENDPOINT}{created['id']}",
        json={"name": "Новое имя", "github": {"app_id": "123456", "installation_id": "999"}},
        headers=as_admin,
    )

    assert updated.status_code == 200
    assert updated.json()["github"]["installation_id"] == "999"


# --- Проверки схемы ---------------------------------------------------------------- #


async def test_github_requires_app_settings(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Соединение GitHub без параметров приложения не заводится.

    Иначе настройка обнаружилась бы при первой операции — у сотрудника, уже
    нажавшего кнопку.
    """
    payload = _payload()
    del payload["github"]

    assert (await client.post(ENDPOINT, json=payload, headers=as_admin)).status_code == 422


async def test_foreign_settings_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Параметры GitHub у трекера другого вида — ошибка, а не молчаливый мусор."""
    payload = _payload(kind="gitlab")

    assert (await client.post(ENDPOINT, json=payload, headers=as_admin)).status_code == 422


@pytest.mark.parametrize("code", ["a", "Backend", "с-кириллицей", "a b", "-dash", "", "a/b"])
async def test_code_is_validated(client: AsyncClient, as_admin: dict[str, str], code: str) -> None:
    """Код попадает в адрес вебхука, поэтому проверяется строго.

    Длина сама по себе ничего не защищает — приёмник закрыт подписью, — но
    буквы вне латиницы, пробелы и косая черта ломали бы сам адрес.
    """
    response = await client.post(ENDPOINT, json=_payload(code=code), headers=as_admin)
    assert response.status_code == 422


async def test_duplicate_code_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Два подключения с одним кодом не заводятся: адрес вебхука общий."""
    await client.post(ENDPOINT, json=_payload(), headers=as_admin)

    second = await client.post(ENDPOINT, json=_payload(name="Другое"), headers=as_admin)
    assert second.status_code == 409


async def test_short_secret_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Короткий секрет вебхука не принимается: его подбирают."""
    response = await client.post(ENDPOINT, json=_payload(webhook_secret="кратко"), headers=as_admin)
    assert response.status_code == 422


# --- Связывание заявки -------------------------------------------------------------- #


async def test_link_is_queued_not_created(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Связь появляется в очереди, а не готовой.

    Задача заведётся, когда до операции дойдёт воркер; отвечать 201 значило бы
    обещать то, чего ещё нет.
    """
    ticket = await _ticket(seeded_db)
    tracker = await factories.create_tracker(seeded_db, kind=TrackerKind.GITHUB)
    await seeded_db.commit()

    response = await client.post(
        f"/api/v1/trackers/links/{ticket.id}",
        json={"connection_id": tracker.id},
        headers=as_agent,
    )

    assert response.status_code == 202
    body = response.json()
    assert body["state"] == LinkState.PENDING
    assert body["external_id"] is None
    assert body["tracker_name"] == tracker.name


async def test_second_link_attempt_conflicts(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Вторая кнопка, нажатая пока первая в очереди, задачу не дублирует."""
    ticket = await _ticket(seeded_db)
    tracker = await factories.create_tracker(seeded_db, kind=TrackerKind.GITHUB)
    await seeded_db.commit()
    payload = {"connection_id": tracker.id}

    await client.post(f"/api/v1/trackers/links/{ticket.id}", json=payload, headers=as_agent)
    second = await client.post(
        f"/api/v1/trackers/links/{ticket.id}", json=payload, headers=as_agent
    )

    assert second.status_code == 409


async def test_link_to_disabled_tracker_refused(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Отключённый трекер задач не принимает."""
    ticket = await _ticket(seeded_db)
    tracker = await factories.create_tracker(seeded_db, kind=TrackerKind.GITHUB, is_active=False)
    await seeded_db.commit()

    response = await client.post(
        f"/api/v1/trackers/links/{ticket.id}",
        json={"connection_id": tracker.id},
        headers=as_agent,
    )
    assert response.status_code == 422


async def test_links_listed_for_ticket(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """Связи заявки видны вместе с названием трекера и адресом задачи."""
    ticket = await _ticket(seeded_db)
    tracker = await factories.create_tracker(seeded_db, kind=TrackerKind.GITHUB)
    await factories.create_link(seeded_db, ticket_id=ticket.id, connection_id=tracker.id)
    await seeded_db.commit()

    response = await client.get(f"/api/v1/trackers/links/{ticket.id}", headers=as_agent)

    assert response.status_code == 200
    item = response.json()[0]
    assert item["external_id"] == "17"
    assert item["url"].endswith("/issues/17")
    assert item["tracker_name"] == tracker.name


async def test_deleting_tracker_removes_links(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """Удаление подключения уносит связи.

    Задачи в трекере при этом остаются: удалять чужие данные из-за отключения
    интеграции система не вправе.
    """
    ticket = await _ticket(seeded_db)
    created = (await client.post(ENDPOINT, json=_payload(), headers=as_admin)).json()
    await factories.create_link(seeded_db, ticket_id=ticket.id, connection_id=created["id"])
    await seeded_db.commit()

    removed = await client.delete(f"{ENDPOINT}{created['id']}", headers=as_admin)

    assert removed.status_code == 204
    listed = await client.get(f"/api/v1/trackers/links/{ticket.id}", headers=as_admin)
    assert listed.json() == []


# --- Jira: ключ проекта против префикса ссылок ------------------------------------ #


def _jira_payload(**overrides: Any) -> dict[str, Any]:
    """Новое подключение к Jira."""
    return {
        "code": "support-jira",
        "name": "Поддержка в Jira",
        "kind": "jira",
        "base_url": "https://example.atlassian.net",
        "project": "SUP",
        "webhook_secret": SECRET,
        "jira": {"email": "bot@example.com", "token": "api-token", "close_transition": "Готово"},
        **overrides,
    }


async def test_jira_connection_created(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Подключение к Jira заводится, токен наружу не возвращается."""
    created = await client.post(ENDPOINT, json=_jira_payload(), headers=as_admin)

    assert created.status_code == 201
    body = created.json()
    assert "api-token" not in json.dumps(body, ensure_ascii=False)
    assert body["jira"]["email"] == "bot@example.com"
    assert body["jira"]["close_transition"] == "Готово"


async def test_jira_project_key_cannot_shadow_reference(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Ключ проекта «HD» не принимается.

    Задача «HD-17» в таком проекте неотличима от нашей ссылки на заявку 17, и
    связи начали бы заводиться к случайным обращениям.
    """
    response = await client.post(ENDPOINT, json=_jira_payload(project="HD"), headers=as_admin)

    assert response.status_code == 422
    assert "префикс" in response.text


async def test_jira_requires_token(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Подключение к Jira без токена не заводится."""
    payload = _jira_payload()
    del payload["jira"]

    assert (await client.post(ENDPOINT, json=payload, headers=as_admin)).status_code == 422


async def test_foreign_section_rejected_for_jira(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Раздел чужого трекера — ошибка, а не молчаливый мусор."""
    payload = _jira_payload(github={"app_id": "1", "installation_id": "2", "private_key": KEY})

    assert (await client.post(ENDPOINT, json=payload, headers=as_admin)).status_code == 422
