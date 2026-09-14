"""Правила автоматизации: применение, защита от циклов, сухой прогон (M15).

Главное здесь — не то, что правило срабатывает, а то, что оно срабатывает
ровно один раз и не запускает само себя. Цикл в системе с очередью уведомлений
— это не зависание, это рассылка.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from app.core.clock import utcnow
from app.db.models import Ticket
from app.domain.audit import AuditAction
from app.domain.tickets import TicketStatusCode
from app.services import automation as automation_service
from tests import factories

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

ENDPOINT = "/api/v1/automation/"

HIGH_PRIORITY = 2


def _rule(**overrides: Any) -> dict[str, Any]:
    """Правило: у новой заявки поднять приоритет."""
    return {
        "name": factories.unique("Правило"),
        "trigger": "created",
        "is_active": True,
        "position": 0,
        "conditions": [{"field": "status", "operator": "eq", "value": "new"}],
        "actions": [{"kind": "set_priority", "value": str(HIGH_PRIORITY)}],
        **overrides,
    }


async def _create_rule(client: AsyncClient, headers: dict[str, str], **overrides: Any) -> int:
    """Завести правило и вернуть его номер."""
    response = await client.post(ENDPOINT, json=_rule(**overrides), headers=headers)
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


async def _ticket(client: AsyncClient, headers: dict[str, str], **overrides: Any) -> dict[str, Any]:
    """Создать заявку."""
    response = await client.post(
        "/api/v1/tickets/",
        json={
            "subject": "Не печатает принтер",
            "body": "Задания висят в очереди",
            "priority_id": 1,
            **overrides,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


# --- Права ------------------------------------------------------------------------- #


async def test_rules_require_a_session(client: AsyncClient) -> None:
    """Без токена правила закрыты."""
    assert (await client.get(ENDPOINT)).status_code == 401


async def test_agent_cannot_write_rules(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Правила заводит администратор: они меняют чужие заявки."""
    assert (await client.get(ENDPOINT, headers=as_agent)).status_code == 403
    assert (await client.post(ENDPOINT, json=_rule(), headers=as_agent)).status_code == 403


# --- Применение --------------------------------------------------------------------- #


async def test_rule_changes_the_new_ticket(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str]
) -> None:
    """Правило срабатывает на создании и меняет заявку."""
    await _create_rule(client, as_admin)

    ticket = await _ticket(client, as_user)

    assert ticket["priority_id"] == HIGH_PRIORITY


async def test_rule_that_does_not_match_leaves_the_ticket_alone(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str]
) -> None:
    """Не подошедшее условие ничего не меняет."""
    await _create_rule(
        client,
        as_admin,
        conditions=[{"field": "subject", "operator": "contains", "value": "серверная"}],
    )

    ticket = await _ticket(client, as_user)

    assert ticket["priority_id"] == 1


async def test_disabled_rule_does_not_fire(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str]
) -> None:
    """Отключённое правило не применяется.

    Отключение — способ остановить правило, не потеряв журнал его применений.
    """
    await _create_rule(client, as_admin, is_active=False)

    ticket = await _ticket(client, as_user)

    assert ticket["priority_id"] == 1


async def test_rule_change_is_recorded_as_the_system(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Изменение правила попадает в журнал отдельным действием и без автора.

    Агент, открывший заявку, обязан отличать решение правила от решения
    коллеги — иначе он пойдёт искать коллегу.
    """
    await _create_rule(client, as_admin)
    ticket = await _ticket(client, as_user)

    history = await client.get(f"/api/v1/tickets/{ticket['id']}/history", headers=as_agent)
    automated = [item for item in history.json() if item["action"] == AuditAction.AUTOMATED]

    assert [item["field"] for item in automated] == ["priority_id"]
    assert automated[0]["actor_id"] is None
    assert automated[0]["new_value"] == str(HIGH_PRIORITY)


async def test_rule_run_is_visible_on_the_ticket(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """След применения виден сотруднику: это ответ на «почему такой приоритет»."""
    await _create_rule(client, as_admin, name="Поднять приоритет новым")
    ticket = await _ticket(client, as_user)

    response = await client.get(f"{ENDPOINT}tickets/{ticket['id']}", headers=as_agent)

    assert response.status_code == 200
    assert [item["rule"] for item in response.json()] == ["Поднять приоритет новым"]


# --- Защита от повторов и циклов ------------------------------------------------------ #


async def test_rule_applies_to_a_ticket_only_once(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Повторное событие не запускает то же правило второй раз.

    Без этого правило по времени срабатывало бы на каждом проходе воркера, пока
    заявка подходит под условие.
    """
    await _create_rule(
        client,
        as_admin,
        trigger="updated",
        conditions=[],
        actions=[{"kind": "set_priority", "value": str(HIGH_PRIORITY)}],
    )
    ticket = await _ticket(client, as_user)
    ticket_id = int(ticket["id"])

    # Первая правка запускает правило, вторая — уже нет: вернём приоритет и
    # тронем заявку снова.
    await client.patch(
        f"/api/v1/tickets/{ticket_id}", json={"subject": "Первая правка"}, headers=as_agent
    )
    await client.patch(f"/api/v1/tickets/{ticket_id}", json={"priority_id": 1}, headers=as_agent)
    await client.patch(
        f"/api/v1/tickets/{ticket_id}", json={"subject": "Вторая правка"}, headers=as_agent
    )

    final = await client.get(f"/api/v1/tickets/{ticket_id}", headers=as_agent)
    assert final.json()["priority_id"] == 1


async def test_rule_does_not_trigger_itself(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Изменение, сделанное правилом, правил не запускает.

    Это и есть защита от зацикливания: цикл невозможен структурно, а не потому,
    что счётчик досчитал до трёх. Два правила, каждое из которых реагирует на
    работу другого, обязаны остановиться после одного прохода.
    """
    await _create_rule(
        client,
        as_admin,
        name="Первое",
        trigger="updated",
        position=0,
        conditions=[{"field": "priority_id", "operator": "eq", "value": "1"}],
        actions=[{"kind": "set_priority", "value": str(HIGH_PRIORITY)}],
    )
    await _create_rule(
        client,
        as_admin,
        name="Второе",
        trigger="updated",
        position=1,
        conditions=[{"field": "priority_id", "operator": "eq", "value": str(HIGH_PRIORITY)}],
        actions=[{"kind": "set_priority", "value": "1"}],
    )
    ticket = await _ticket(client, as_user)
    ticket_id = int(ticket["id"])

    response = await client.patch(
        f"/api/v1/tickets/{ticket_id}", json={"subject": "Правка"}, headers=as_agent
    )

    # Сработало только первое: второе проверяло снимок, снятый до прохода, и
    # приоритет в нём был ещё прежним.
    assert response.status_code == 200
    assert response.json()["priority_id"] == HIGH_PRIORITY
    runs = await client.get(f"{ENDPOINT}tickets/{ticket_id}", headers=as_agent)
    assert [item["rule"] for item in runs.json()] == ["Первое"]


# --- Проверка правил при сохранении ---------------------------------------------------- #


async def test_operator_must_fit_the_field(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Оператор, не подходящий полю, отвергается при сохранении.

    Правило с «приоритет содержит 3» не сработало бы никогда, и понять почему
    было бы негде.
    """
    response = await client.post(
        ENDPOINT,
        json=_rule(conditions=[{"field": "priority_id", "operator": "contains", "value": "3"}]),
        headers=as_admin,
    )

    assert response.status_code == 422
    assert "не подходит полю" in response.json()["detail"]


async def test_rule_without_actions_is_rejected(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Правило без действий бессмысленно."""
    response = await client.post(ENDPOINT, json=_rule(actions=[]), headers=as_admin)

    assert response.status_code == 422


async def test_time_rule_needs_a_time_condition(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Правило по времени без условия на время отвергается.

    Иначе оно сработало бы сразу на всех незакрытых заявках — обычно это не то,
    что имел в виду человек.
    """
    response = await client.post(
        ENDPOINT,
        json=_rule(trigger="no_reply", conditions=[]),
        headers=as_admin,
    )

    assert response.status_code == 422
    assert "прошедшее время" in response.json()["detail"]


async def test_notify_target_is_limited(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Уведомить можно исполнителя или команду, но не произвольный адрес.

    Свободный адрес в правиле был бы способом вынести переписку наружу.
    """
    response = await client.post(
        ENDPOINT,
        json=_rule(actions=[{"kind": "notify", "value": "boss@example.com"}]),
        headers=as_admin,
    )

    assert response.status_code == 422


# --- Сухой прогон ----------------------------------------------------------------------- #


async def test_preview_shows_matches_without_touching_tickets(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Прогон показывает, что изменилось бы, и ничего не меняет.

    Смысл в том, чтобы посмотреть до включения правила.
    """
    ticket = await _ticket(client, as_user)
    ticket_id = int(ticket["id"])

    response = await client.post(
        f"{ENDPOINT}preview",
        json=_rule(conditions=[{"field": "status", "operator": "eq", "value": "new"}]),
        headers=as_admin,
    )

    assert response.status_code == 200
    match = next(item for item in response.json() if item["ticket_id"] == ticket_id)
    assert match["changes"] == [
        {"field": "priority_id", "old_value": "1", "new_value": str(HIGH_PRIORITY)}
    ]

    # Заявка не тронута, следов применения нет.
    after = await client.get(f"/api/v1/tickets/{ticket_id}", headers=as_agent)
    assert after.json()["priority_id"] == 1
    runs = await client.get(f"{ENDPOINT}tickets/{ticket_id}", headers=as_agent)
    assert runs.json() == []


async def test_preview_rejects_a_broken_rule(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Заведомо нерабочее правило отвергается до прогона.

    Иначе человек увидел бы пустой результат вместо объяснения.
    """
    response = await client.post(
        f"{ENDPOINT}preview",
        json=_rule(conditions=[{"field": "priority_id", "operator": "contains", "value": "3"}]),
        headers=as_admin,
    )

    assert response.status_code == 422


async def test_preview_marks_tickets_already_in_the_target_state(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str]
) -> None:
    """Заявка в нужном состоянии попадает в прогон с пустым списком изменений.

    «Правило совпало, но менять нечего» — осмысленный ответ, а не пропуск.
    """
    await _ticket(client, as_user, priority_id=HIGH_PRIORITY)

    response = await client.post(f"{ENDPOINT}preview", json=_rule(), headers=as_admin)

    assert any(item["changes"] == [] for item in response.json())


# --- Правила по времени --------------------------------------------------------------- #


async def test_time_rule_fires_on_an_untouched_ticket(
    client: AsyncClient,
    seeded_db: AsyncSession,
    valkey: FakeAsyncValkey,
    as_admin: dict[str, str],
    as_user: dict[str, str],
) -> None:
    """Заявку, к которой никто не притрагивается, поднимает фоновый проход.

    Событие к ней не придёт: её никто не менял. Ради этого временные правила и
    выполняются отдельным циклом, как контроль сроков SLA.
    """
    await _create_rule(
        client,
        as_admin,
        trigger="time_elapsed",
        conditions=[{"field": "minutes_since_created", "operator": "gte", "value": "30"}],
    )
    ticket = await _ticket(client, as_user)
    ticket_id = int(ticket["id"])

    row = await seeded_db.get(Ticket, ticket_id)
    assert row is not None
    # Заявка «провисела» час: подделываем отметку, иначе условие по времени
    # проверялось бы на возрасте в миллисекунды.
    row.created_at = utcnow() - timedelta(hours=1)
    await seeded_db.commit()

    touched = await automation_service.run_time_rules(seeded_db, valkey)

    assert touched == 1
    saved = await seeded_db.get(Ticket, ticket_id)
    assert saved is not None
    assert saved.priority_id == HIGH_PRIORITY


async def test_time_rule_does_not_fire_before_its_time(
    client: AsyncClient,
    seeded_db: AsyncSession,
    valkey: FakeAsyncValkey,
    as_admin: dict[str, str],
    as_user: dict[str, str],
) -> None:
    """Свежая заявка под условие по времени не попадает."""
    await _create_rule(
        client,
        as_admin,
        trigger="time_elapsed",
        conditions=[{"field": "minutes_since_created", "operator": "gte", "value": "30"}],
    )
    ticket = await _ticket(client, as_user)

    touched = await automation_service.run_time_rules(seeded_db, valkey)

    assert touched == 0
    saved = await seeded_db.get(Ticket, int(ticket["id"]))
    assert saved is not None
    assert saved.priority_id == 1


async def test_time_rule_does_not_repeat_every_pass(
    client: AsyncClient,
    seeded_db: AsyncSession,
    valkey: FakeAsyncValkey,
    as_admin: dict[str, str],
    as_user: dict[str, str],
) -> None:
    """Второй проход воркера то же правило не повторяет.

    Без ограничения «один раз на заявку» правило срабатывало бы каждую минуту,
    пока заявка подходит под условие, — и каждую минуту слало бы уведомление.
    """
    await _create_rule(
        client,
        as_admin,
        trigger="time_elapsed",
        conditions=[{"field": "minutes_since_created", "operator": "gte", "value": "30"}],
    )
    ticket = await _ticket(client, as_user)
    row = await seeded_db.get(Ticket, int(ticket["id"]))
    assert row is not None
    row.created_at = utcnow() - timedelta(hours=1)
    await seeded_db.commit()

    first = await automation_service.run_time_rules(seeded_db, valkey)
    second = await automation_service.run_time_rules(seeded_db, valkey)

    assert first == 1
    assert second == 0


async def test_closed_tickets_are_not_scanned(
    client: AsyncClient,
    seeded_db: AsyncSession,
    valkey: FakeAsyncValkey,
    as_admin: dict[str, str],
    as_user: dict[str, str],
) -> None:
    """Закрытая заявка временными правилами не проверяется.

    «Прошло два часа без ответа» у обработанной заявки не значит ничего.
    """
    await _create_rule(
        client,
        as_admin,
        trigger="no_reply",
        conditions=[{"field": "minutes_without_reply", "operator": "gte", "value": "30"}],
    )
    ticket = await _ticket(client, as_user)
    row = await seeded_db.get(Ticket, int(ticket["id"]))
    assert row is not None
    row.created_at = utcnow() - timedelta(hours=1)
    row.status_id = factories.STATUS_IDS[TicketStatusCode.CLOSED]
    await seeded_db.commit()

    assert await automation_service.run_time_rules(seeded_db, valkey) == 0
