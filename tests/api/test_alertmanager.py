"""Инциденты из алертов Prometheus (M13).

Проверяется то, без чего интеграция вредна: повтор не заводит вторую заявку, а
разрешение алерта её закрывает. Без первого за ночь недоступности накопились бы
сотни одинаковых заявок; без второго дежурный всё равно закрывал бы каждую
вручную, и автоматика не давала бы ничего.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.db.models import Ticket

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

# Только ASCII: значение уходит в заголовок Authorization, а заголовки
# кириллицу не переносят.
TOKEN = "alertmanager-shared-token-2026"
ENDPOINT = "/api/v1/integrations/alertmanager"
FINGERPRINT = "9f2c1a4b7e0d3856"

CRITICAL = {
    "status": "firing",
    "fingerprint": FINGERPRINT,
    "labels": {"alertname": "HelpdeskWorkerStalled", "severity": "critical", "loop": "inbox"},
    "annotations": {"summary": "Фоновый цикл не завершал проход успешно"},
}


@pytest.fixture(autouse=True)
def alert_token(monkeypatch: pytest.MonkeyPatch) -> str:
    """Включить приёмник алертов.

    Меняется атрибут, а не объект настроек целиком: модули связываются с ним по
    имени на импорте, и подмена объекта до них не доходит.
    """
    from pydantic import SecretStr  # noqa: PLC0415

    monkeypatch.setattr(settings, "ALERTMANAGER_TOKEN", SecretStr(TOKEN))
    return TOKEN


def _payload(*alerts: dict[str, Any]) -> dict[str, Any]:
    """Сообщение вебхука Alertmanager."""
    return {"version": "4", "status": "firing", "alerts": list(alerts)}


async def _send(client: AsyncClient, *alerts: dict[str, Any], token: str = TOKEN) -> Any:
    """Отправить сообщение приёмнику."""
    return await client.post(
        ENDPOINT, json=_payload(*alerts), headers={"Authorization": f"Bearer {token}"}
    )


async def _tickets(db: AsyncSession) -> list[Ticket]:
    """Все заявки в порядке создания."""
    rows = await db.execute(select(Ticket).order_by(Ticket.id))
    return list(rows.scalars().all())


# --- Подлинность отправителя --------------------------------------------------- #


async def test_request_without_token_rejected(client: AsyncClient) -> None:
    """Без токена заявка не заводится.

    Открытый приёмник, заводящий заявки, — способ засорить очередь поддержки.
    """
    response = await client.post(ENDPOINT, json=_payload(CRITICAL))
    assert response.status_code == 401


async def test_wrong_token_rejected(client: AsyncClient) -> None:
    """Неверный токен не проходит."""
    assert (await _send(client, CRITICAL, token="wrong-token")).status_code == 401


async def test_disabled_receiver_rejects_everything(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ненастроенный приёмник не принимает даже с токеном.

    Включать его «пока без авторизации» нельзя: пустая настройка означает, что
    интеграцию не заводили.
    """
    monkeypatch.setattr(settings, "ALERTMANAGER_TOKEN", None)
    assert (await _send(client, CRITICAL)).status_code == 401


async def test_endpoint_requires_no_session(client: AsyncClient) -> None:
    """Свой токен системы Alertmanager предъявить не может — и не должен."""
    response = await _send(client, CRITICAL)
    assert response.status_code == 202


# --- Заведение и дедупликация ---------------------------------------------------- #


async def test_alert_creates_incident(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Активный алерт превращается в заявку."""
    response = await _send(client, CRITICAL)
    assert response.status_code == 202
    assert response.json()["created"] == 1

    tickets = await _tickets(seeded_db)
    assert len(tickets) == 1
    assert tickets[0].alert_fingerprint == FINGERPRINT
    assert tickets[0].source == "alertmanager"
    assert "Фоновый цикл" in tickets[0].subject


async def test_incident_body_carries_labels(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """В описание попадают метки: по ним отличают один экземпляр от другого."""
    await _send(client, CRITICAL)
    ticket = (await _tickets(seeded_db))[0]
    assert "loop: inbox" in ticket.body


async def test_repeat_does_not_create_second_incident(
    client: AsyncClient, seeded_db: AsyncSession
) -> None:
    """Повтор того же алерта заявку не дублирует.

    Alertmanager шлёт сообщение, пока алерт активен: без дедупликации за ночь
    недоступности накопились бы сотни заявок.
    """
    await _send(client, CRITICAL)
    response = await _send(client, CRITICAL)

    assert response.json() == {"created": 0, "duplicated": 1, "closed": 0, "skipped": 0}
    assert len(await _tickets(seeded_db)) == 1


async def test_different_alerts_create_separate_incidents(
    client: AsyncClient, seeded_db: AsyncSession
) -> None:
    """Разные отпечатки — разные инциденты."""
    other = {**CRITICAL, "fingerprint": "aaaa1111bbbb2222", "labels": {"alertname": "Other"}}
    response = await _send(client, CRITICAL, other)

    assert response.json()["created"] == 2
    assert len(await _tickets(seeded_db)) == 2


async def test_severity_maps_to_priority(
    client: AsyncClient, seeded_db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Уровень алерта определяет приоритет заявки."""
    monkeypatch.setattr(settings, "ALERT_SEVERITY_PRIORITIES", "critical=high,info=low")

    minor = {
        **CRITICAL,
        "fingerprint": "cccc3333",
        "labels": {"alertname": "X", "severity": "info"},
    }
    await _send(client, CRITICAL, minor)

    tickets = await _tickets(seeded_db)
    priorities = {ticket.alert_fingerprint: ticket.priority_id for ticket in tickets}
    # В справочнике тестов: 1 — low, 2 — high.
    assert priorities[FINGERPRINT] == 2
    assert priorities["cccc3333"] == 1


# --- Автозакрытие ------------------------------------------------------------------ #


async def test_resolution_closes_incident(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Разрешение алерта закрывает заявку.

    Заявка, которую надо закрывать вручную, обесценивает автоматику: дежурный
    всё равно проверяет каждую.
    """
    await _send(client, CRITICAL)
    response = await _send(client, {**CRITICAL, "status": "resolved"})

    assert response.json()["closed"] == 1
    ticket = (await _tickets(seeded_db))[0]
    # В справочнике тестов 5 — closed.
    assert ticket.status_id == 5


async def test_resolution_leaves_explanation(
    client: AsyncClient, seeded_db: AsyncSession, as_agent: dict[str, str]
) -> None:
    """При закрытии остаётся комментарий с причиной."""
    await _send(client, CRITICAL)
    await _send(client, {**CRITICAL, "status": "resolved"})

    ticket = (await _tickets(seeded_db))[0]
    comments = await client.get(f"/api/v1/tickets/{ticket.id}/comments", headers=as_agent)
    assert any("разрешении" in item["body"] for item in comments.json())


async def test_second_resolution_is_idempotent(
    client: AsyncClient, seeded_db: AsyncSession
) -> None:
    """Повторное разрешение уже закрытой заявки ничего не меняет."""
    await _send(client, CRITICAL)
    await _send(client, {**CRITICAL, "status": "resolved"})
    response = await _send(client, {**CRITICAL, "status": "resolved"})

    assert response.json() == {"created": 0, "duplicated": 0, "closed": 0, "skipped": 1}


async def test_resolution_of_unknown_alert_skipped(
    client: AsyncClient, seeded_db: AsyncSession
) -> None:
    """Разрешение алерта, которого мы не видели, заявку не заводит.

    Сообщение о начале могло потеряться или прийти до подключения интеграции.
    """
    response = await _send(client, {**CRITICAL, "status": "resolved"})

    assert response.json()["skipped"] == 1
    assert await _tickets(seeded_db) == []


# --- Устойчивость разбора ------------------------------------------------------------ #


async def test_empty_group_accepted(client: AsyncClient) -> None:
    """Сообщение без алертов не считается ошибкой: Alertmanager шлёт и такие."""
    response = await _send(client)
    assert response.status_code == 202
    assert response.json()["created"] == 0


async def test_unknown_fields_ignored(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Лишние поля документа отбрасываются.

    Описывать их значило бы обещать поддержку того, чем мы не пользуемся.
    """
    payload = {
        "version": "4",
        "receiver": "helpdesk",
        "externalURL": "https://alertmanager.example.com",
        "groupLabels": {"alertname": "X"},
        "alerts": [{**CRITICAL, "generatorURL": "https://prom/graph", "endsAt": "0001-01-01"}],
    }
    response = await client.post(
        ENDPOINT, json=payload, headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert response.status_code == 202
    assert len(await _tickets(seeded_db)) == 1


async def test_alert_without_fingerprint_rejected(client: AsyncClient) -> None:
    """Без отпечатка дедупликация невозможна, и алерт не принимается."""
    response = await client.post(
        ENDPOINT,
        json={"alerts": [{"status": "firing", "labels": {}, "annotations": {}}]},
        headers={"Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 422


async def test_incident_requester_has_no_password(
    client: AsyncClient, seeded_db: AsyncSession
) -> None:
    """Служебная запись инцидентов не имеет пароля: входить ею нельзя."""
    from app.repositories import users as users_repo  # noqa: PLC0415

    await _send(client, CRITICAL)
    requester = await users_repo.get_by_email(seeded_db, settings.ALERT_REQUESTER_EMAIL)
    assert requester is not None
    assert requester.password_hash is None


async def test_reused_requester_across_alerts(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Учётная запись заводится один раз, а не на каждый алерт."""
    from app.db.models import User  # noqa: PLC0415

    await _send(client, CRITICAL)
    await _send(client, {**CRITICAL, "fingerprint": "dddd4444", "labels": {"alertname": "Y"}})

    rows = await seeded_db.execute(select(User).where(User.email == settings.ALERT_REQUESTER_EMAIL))
    assert len(list(rows.scalars().all())) == 1
