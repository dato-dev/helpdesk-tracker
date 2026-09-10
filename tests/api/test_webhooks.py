"""Подписки внешних систем на события заявок (M10).

Ключевое требование раздела — гигиена секрета: он показывается один раз и
больше не покидает систему. Остальное — обычные правила доступа и валидации.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.core.config import settings
from app.domain.events import TicketEvent
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

NEW_HOOK = {
    "name": "Мониторинг дежурной смены",
    "url": "https://ops.example.com/hooks/helpdesk",
    "events": ["ticket.created", "ticket.sla_breached"],
}


async def _create(
    client: AsyncClient, headers: dict[str, str], **extra: object
) -> dict[str, object]:
    """Создать подписку через API."""
    response = await client.post("/api/v1/webhooks/", json={**NEW_HOOK, **extra}, headers=headers)
    assert response.status_code == 201, response.text
    return dict(response.json())


async def test_secret_returned_once_on_creation(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Создание возвращает секрет подписи."""
    created = await _create(client, as_admin)
    secret = str(created["secret"])
    assert len(secret) >= 32
    assert created["events"] == ["ticket.created", "ticket.sla_breached"]


async def test_secret_never_returned_again(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Ни список, ни карточка подписки секрета не содержат.

    Возможность прочитать секрет через API означала бы, что доступ к панели
    администратора равен возможности подписывать поддельные уведомления от
    имени системы.
    """
    created = await _create(client, as_admin)

    single = (await client.get(f"/api/v1/webhooks/{created['id']}", headers=as_admin)).json()
    listed = (await client.get("/api/v1/webhooks/", headers=as_admin)).json()

    assert "secret" not in single
    assert all("secret" not in item for item in listed["items"])
    assert str(created["secret"]) not in str(listed)


async def test_rotation_issues_new_secret(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Ротация выдаёт другой секрет — способ восстановиться после утечки."""
    created = await _create(client, as_admin)
    response = await client.post(f"/api/v1/webhooks/{created['id']}/secret", headers=as_admin)
    assert response.status_code == 200
    assert response.json()["secret"] != created["secret"]


async def test_insecure_url_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Адрес по http отвергается: тело webhook уходило бы открытым текстом.

    Подпись HMAC защищает от подделки, но не от чтения.
    """
    assert settings.WEBHOOK_ALLOW_INSECURE is False
    response = await client.post(
        "/api/v1/webhooks/",
        json={**NEW_HOOK, "url": "http://ops.example.com/hook"},
        headers=as_admin,
    )
    assert response.status_code == 422


@pytest.mark.parametrize("events", [[], ["ticket.exploded"]])
async def test_event_list_is_validated(
    client: AsyncClient, as_admin: dict[str, str], events: list[str]
) -> None:
    """Пустой и неизвестный набор событий не проходят.

    Подписка без событий не сработает никогда, но выглядит рабочей — худший вид
    ошибки настройки.
    """
    response = await client.post(
        "/api/v1/webhooks/", json={**NEW_HOOK, "events": events}, headers=as_admin
    )
    assert response.status_code == 422


async def test_duplicate_events_collapse(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Повтор события в списке схлопывается, а не ломает вставку."""
    created = await _create(client, as_admin, events=["ticket.created", "ticket.created"])
    assert created["events"] == ["ticket.created"]


async def test_events_are_replaced_wholesale(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Переданный список событий заменяет прежний целиком."""
    created = await _create(client, as_admin)
    response = await client.patch(
        f"/api/v1/webhooks/{created['id']}",
        json={"events": ["ticket.assigned"]},
        headers=as_admin,
    )
    assert response.status_code == 200
    assert response.json()["events"] == ["ticket.assigned"]


async def test_catalogue_lists_all_subscribable_events(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Справочник событий отдаётся API, а не зашивается в интерфейс.

    Иначе новое событие появлялось бы в системе, но не в списке, который видит
    администратор.
    """
    response = await client.get("/api/v1/webhooks/events", headers=as_admin)
    assert response.status_code == 200
    assert set(response.json()) == {str(event) for event in TicketEvent}


async def test_only_admin_manages_subscriptions(
    client: AsyncClient, as_agent: dict[str, str], as_user: dict[str, str]
) -> None:
    """Канал вывода данных наружу заводит только администратор.

    Сотрудник поддержки сюда не допускается намеренно: подписка отправляет
    содержимое заявок во внешнюю систему, и это решение уровня организации.
    """
    for headers in (as_agent, as_user):
        assert (await client.get("/api/v1/webhooks/", headers=headers)).status_code == 403
        created = await client.post("/api/v1/webhooks/", json=NEW_HOOK, headers=headers)
        assert created.status_code == 403


async def test_subscriptions_require_token(client: AsyncClient) -> None:
    """Без токена раздел недоступен."""
    assert (await client.get("/api/v1/webhooks/")).status_code == 401


async def test_duplicate_name_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Имя подписки уникально: по нему её узнают в списке."""
    await _create(client, as_admin)
    response = await client.post("/api/v1/webhooks/", json=NEW_HOOK, headers=as_admin)
    assert response.status_code == 409


async def test_deleted_subscription_disappears(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """Удаление уносит и подписку, и связанные с ней события."""
    endpoint = await factories.create_webhook(seeded_db)
    await seeded_db.commit()

    assert (
        await client.delete(f"/api/v1/webhooks/{endpoint.id}", headers=as_admin)
    ).status_code == 204
    missing = await client.get(f"/api/v1/webhooks/{endpoint.id}", headers=as_admin)
    assert missing.status_code == 404
