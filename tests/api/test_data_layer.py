"""M4: timezone-aware время, вложенные объекты, кэш справочников, целостность."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from app.domain.notifications import NotificationChannel, NotificationStatus
from app.services import reference as cache

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey
    from httpx import AsyncClient

NEW_TICKET = {"subject": "Не работает печать", "body": "Принтер не отвечает", "priority_id": 1}


# --- Время с зоной (DATA-04) ----------------------------------------------- #


async def test_created_at_is_timezone_aware(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Отметки времени возвращаются с зоной.

    Раньше колонки были naive, и сроки SLA отсчитывались в неопределённой зоне.
    """
    ticket = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()
    created = datetime.fromisoformat(ticket["created_at"])
    assert created.tzinfo is not None
    assert created.utcoffset() == UTC.utcoffset(None)


async def test_sla_deadlines_are_aware_and_ordered(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Сроки SLA рассчитаны в UTC и упорядочены."""
    ticket = (
        await client.post(
            "/api/v1/tickets/", json={**NEW_TICKET, "sla_policy_id": 1}, headers=as_user
        )
    ).json()
    first = datetime.fromisoformat(ticket["first_response_due_at"])
    due = datetime.fromisoformat(ticket["due_at"])
    created = datetime.fromisoformat(ticket["created_at"])
    assert first.tzinfo is not None
    assert due.tzinfo is not None
    assert created < first < due
    # Политика «Стандарт»: 60 минут на ответ, 1440 на решение.
    assert (first - created).total_seconds() == pytest.approx(3600, abs=5)
    assert (due - created).total_seconds() == pytest.approx(86400, abs=5)


# --- Вложенные объекты (DATA-06) ------------------------------------------- #


async def test_ticket_carries_related_objects(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Заявка отдаётся вместе со справочными объектами, а не голыми id."""
    ticket = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()
    assert ticket["status"]["code"] == "new"
    assert ticket["priority"]["id"] == ticket["priority_id"]
    assert ticket["requester"]["email"] == "user@example.com"
    # Идентификаторы сохранены: добавление вложенных объектов не ломает клиента.
    assert ticket["status_id"] == ticket["status"]["id"]


async def test_list_carries_related_objects(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Связи подгружаются и в списке — без N+1 и без ошибок lazy='raise'."""
    for index in range(3):
        await client.post(
            "/api/v1/tickets/",
            json={**NEW_TICKET, "subject": f"Заявка номер {index}"},
            headers=as_user,
        )
    page = (await client.get("/api/v1/tickets/", headers=as_user)).json()
    assert len(page["items"]) == 3
    assert all(item["status"]["code"] == "new" for item in page["items"])


async def test_optional_relations_are_null_not_missing(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Незаполненные связи приходят как null, а не отсутствуют в ответе."""
    ticket = (await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=as_user)).json()
    assert ticket["assignee"] is None
    assert ticket["category"] is None
    assert ticket["sla_policy"] is None


# --- Кэш справочников (ARCH-06) -------------------------------------------- #


async def test_reference_list_is_cached(
    client: AsyncClient, valkey: FakeAsyncValkey, as_user: dict[str, str]
) -> None:
    """Первое чтение справочника наполняет кэш."""
    assert await valkey.get(cache.KEY_STATUSES) is None
    await client.get("/api/v1/statuses/", headers=as_user)
    assert await valkey.get(cache.KEY_STATUSES) is not None


async def test_cache_is_invalidated_on_write(
    client: AsyncClient, valkey: FakeAsyncValkey, as_admin: dict[str, str]
) -> None:
    """Изменение справочника сбрасывает его кэш.

    Без сброса реплики продолжали бы отдавать прежний список до истечения TTL.
    """
    await client.get("/api/v1/categories/", headers=as_admin)
    assert await valkey.get(cache.KEY_CATEGORIES) is not None

    created = await client.post("/api/v1/categories/", json={"name": "Сеть"}, headers=as_admin)
    assert created.status_code == 201
    assert await valkey.get(cache.KEY_CATEGORIES) is None

    refreshed = (await client.get("/api/v1/categories/", headers=as_admin)).json()
    assert "Сеть" in [item["name"] for item in refreshed]


async def test_write_invalidates_only_own_reference(
    client: AsyncClient, valkey: FakeAsyncValkey, as_admin: dict[str, str]
) -> None:
    """Сбрасывается ключ изменённого справочника, а не весь кэш."""
    await client.get("/api/v1/categories/", headers=as_admin)
    await client.get("/api/v1/statuses/", headers=as_admin)

    await client.post("/api/v1/categories/", json={"name": "Сеть"}, headers=as_admin)
    assert await valkey.get(cache.KEY_CATEGORIES) is None
    assert await valkey.get(cache.KEY_STATUSES) is not None


async def test_reference_read_survives_broken_cache(
    client: AsyncClient, valkey: FakeAsyncValkey, as_user: dict[str, str]
) -> None:
    """Испорченное значение в кэше не ломает чтение справочника.

    Кэш не должен становиться единой точкой отказа: при любой ошибке работы с
    ним данные берутся из базы.
    """
    await valkey.set(cache.KEY_STATUSES, "{это не json")
    response = await client.get("/api/v1/statuses/", headers=as_user)
    assert response.status_code == 200
    assert len(response.json()) == 5


# --- Перечисления (DATA-09) ------------------------------------------------ #


async def test_notification_channel_is_validated(
    client: AsyncClient, as_agent: dict[str, str]
) -> None:
    """Несуществующий канал доставки отклоняется.

    Раньше поле было свободной строкой: воркер получил бы канал, которого нет.
    """
    response = await client.post(
        "/api/v1/notifications/",
        json={"channel": "голубиная-почта", "payload": "текст"},
        headers=as_agent,
    )
    assert response.status_code == 422


async def test_notification_queued_with_known_channel(
    client: AsyncClient, as_agent: dict[str, str]
) -> None:
    """Уведомление с корректным каналом попадает в очередь."""
    response = await client.post(
        "/api/v1/notifications/",
        json={"channel": NotificationChannel.EMAIL, "payload": "текст"},
        headers=as_agent,
    )
    assert response.status_code == 201
    body = response.json()
    assert body["channel"] == NotificationChannel.EMAIL
    assert body["status"] == NotificationStatus.QUEUED
