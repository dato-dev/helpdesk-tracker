"""Рабочий календарь и пауза SLA (M15).

Абсолютные сроки здесь не проверяются: они зависят от того, в какой день
недели запущен набор. Проверяются свойства, которые обязаны выполняться всегда,
— срок попадает в рабочее время, пауза сдвигает его ровно на время ожидания, —
а сама арифметика разобрана по границам в ``tests/unit/test_domain_worktime``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from app.core.clock import utcnow
from app.db.models import Ticket
from app.domain.audit import AuditAction
from app.domain.tickets import TicketStatusCode
from app.domain.worktime import is_working_moment, resolve_timezone
from app.services import calendars as calendars_service
from app.services.calendars import build_schedule
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

ENDPOINT = "/api/v1/calendars/"

WEEKDAYS = [
    {"weekday": index, "starts_at": "09:00:00", "ends_at": "18:00:00"} for index in range(5)
]


def _calendar(**overrides: Any) -> dict[str, Any]:
    """Тело запроса на создание календаря."""
    return {
        "name": factories.unique("Календарь"),
        "timezone": "Europe/Moscow",
        "workdays": WEEKDAYS,
        **overrides,
    }


async def _create(client: AsyncClient, headers: dict[str, str], **overrides: Any) -> int:
    """Завести календарь и вернуть его идентификатор."""
    response = await client.post(ENDPOINT, json=_calendar(**overrides), headers=headers)
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


async def _policy(
    client: AsyncClient, headers: dict[str, str], *, calendar_id: int | None, minutes: int = 480
) -> int:
    """Завести политику SLA и вернуть её идентификатор."""
    response = await client.post(
        "/api/v1/sla-policies/",
        json={
            "name": factories.unique("Политика"),
            "first_response_mins": 60,
            "resolution_mins": minutes,
            "calendar_id": calendar_id,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


async def _ticket(
    client: AsyncClient, headers: dict[str, str], sla_policy_id: int
) -> dict[str, Any]:
    """Создать заявку с политикой SLA."""
    response = await client.post(
        "/api/v1/tickets/",
        json={
            "subject": "Не печатает принтер",
            "body": "Задания висят в очереди",
            "priority_id": 1,
            "sla_policy_id": sla_policy_id,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


# --- Права ------------------------------------------------------------------------- #


async def test_reading_requires_session(client: AsyncClient) -> None:
    """Без токена календари закрыты."""
    assert (await client.get(ENDPOINT)).status_code == 401


async def test_agent_reads_but_does_not_write(
    client: AsyncClient, as_admin: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Сотрудник видит календарь, но не правит его.

    По календарю видно, почему у заявки такой срок; правка же меняет сроки всех
    заявок, которые будут созданы после неё.
    """
    await _create(client, as_admin)

    assert (await client.get(ENDPOINT, headers=as_agent)).status_code == 200
    assert (await client.post(ENDPOINT, json=_calendar(), headers=as_agent)).status_code == 403


# --- Справочник --------------------------------------------------------------------- #


async def test_calendar_is_created_with_its_schedule(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Календарь заводится вместе с недельным расписанием."""
    calendar_id = await _create(client, as_admin)

    response = await client.get(f"{ENDPOINT}{calendar_id}", headers=as_admin)

    assert response.status_code == 200
    assert len(response.json()["workdays"]) == 5


async def test_unknown_timezone_is_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Неизвестная зона отвергается при сохранении, а не при расчёте срока.

    Иначе опечатка обнаружилась бы на первой заявке, которую стало невозможно
    создать, — а причина осталась бы в справочнике.
    """
    response = await client.post(
        ENDPOINT, json=_calendar(timezone="Europe/Москва"), headers=as_admin
    )

    assert response.status_code == 422
    assert "часовой пояс" in response.json()["detail"].lower()


async def test_overlapping_intervals_are_rejected(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Пересечение интервалов одного дня отвергается.

    Наложение означало бы, что одна и та же минута рабочая дважды, и норматив в
    восемь часов исчерпывался бы за четыре.
    """
    overlapping = [
        {"weekday": 0, "starts_at": "09:00:00", "ends_at": "14:00:00"},
        {"weekday": 0, "starts_at": "13:00:00", "ends_at": "18:00:00"},
    ]

    response = await client.post(ENDPOINT, json=_calendar(workdays=overlapping), headers=as_admin)

    assert response.status_code == 422
    assert "пересекаться" in response.json()["detail"]


async def test_empty_schedule_is_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Календарь без рабочих часов отвергается: по нему срок не наступит никогда."""
    response = await client.post(ENDPOINT, json=_calendar(workdays=[]), headers=as_admin)

    assert response.status_code == 422


async def test_lunch_break_is_two_intervals(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Обеденный перерыв задаётся двумя интервалами и принимается."""
    with_lunch = [
        {"weekday": 0, "starts_at": "09:00:00", "ends_at": "13:00:00"},
        {"weekday": 0, "starts_at": "14:00:00", "ends_at": "18:00:00"},
    ]

    response = await client.post(ENDPOINT, json=_calendar(workdays=with_lunch), headers=as_admin)

    assert response.status_code == 201


# --- Праздники и переносы ------------------------------------------------------------ #


async def test_holiday_and_working_saturday(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Исключением задаётся и праздник, и перенесённая рабочая суббота."""
    calendar_id = await _create(client, as_admin)

    holiday = await client.post(
        f"{ENDPOINT}{calendar_id}/holidays",
        json={"day": "2026-01-01", "name": "Новый год"},
        headers=as_admin,
    )
    transfer = await client.post(
        f"{ENDPOINT}{calendar_id}/holidays",
        json={
            "day": "2026-01-10",
            "name": "Перенос рабочего дня",
            "is_working": True,
            "starts_at": "10:00:00",
            "ends_at": "16:00:00",
        },
        headers=as_admin,
    )

    assert holiday.status_code == 201
    assert transfer.status_code == 201
    assert transfer.json()["is_working"] is True


async def test_working_exception_needs_hours(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """У рабочего исключения часы обязательны.

    Обычный ритм дня недели для перенесённой субботы не годится: по нему она
    выходная.
    """
    calendar_id = await _create(client, as_admin)

    response = await client.post(
        f"{ENDPOINT}{calendar_id}/holidays",
        json={"day": "2026-01-10", "name": "Перенос", "is_working": True},
        headers=as_admin,
    )

    assert response.status_code == 422


async def test_two_exceptions_on_one_day_are_rejected(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Одна дата — одно исключение: два правила на день неразрешимы."""
    calendar_id = await _create(client, as_admin)
    payload = {"day": "2026-01-01", "name": "Новый год"}
    await client.post(f"{ENDPOINT}{calendar_id}/holidays", json=payload, headers=as_admin)

    response = await client.post(
        f"{ENDPOINT}{calendar_id}/holidays", json=payload, headers=as_admin
    )

    assert response.status_code == 409


# --- Сроки заявок --------------------------------------------------------------------- #


async def test_deadline_lands_in_working_time(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str], as_user: dict[str, str]
) -> None:
    """Срок решения приходится на рабочее время календаря.

    Абсолютное значение зависит от дня запуска набора, а это свойство обязано
    выполняться всегда — в том числе если тест идёт в субботу.
    """
    calendar_id = await _create(client, as_admin)
    policy_id = await _policy(client, as_admin, calendar_id=calendar_id)

    ticket = await _ticket(client, as_user, policy_id)

    schedule = build_schedule(await calendars_service.get(seeded_db, calendar_id))
    due_at = datetime.fromisoformat(ticket["due_at"])
    local = due_at.astimezone(resolve_timezone("Europe/Moscow"))

    assert local.weekday() < 5
    # Момент истечения норматива может прийтись ровно на конец рабочего дня —
    # это и есть «в 18:00 время вышло», а не следующее утро. `is_working_moment`
    # конец интервала не включает намеренно, поэтому граница проверяется явно.
    assert is_working_moment(due_at, schedule) or any(
        local.time() == interval.end for interval in schedule.intervals_on(local.date())
    )


async def test_policy_without_calendar_counts_round_the_clock(
    client: AsyncClient, as_admin: dict[str, str], as_user: dict[str, str]
) -> None:
    """Политика без календаря считает срок как раньше — круглосуточно.

    Обратная совместимость: существующие политики продолжают работать, пока
    организация не выберет календарь (ADR-0004).
    """
    policy_id = await _policy(client, as_admin, calendar_id=None, minutes=480)

    ticket = await _ticket(client, as_user, policy_id)

    created_at = datetime.fromisoformat(ticket["created_at"])
    due_at = datetime.fromisoformat(ticket["due_at"])
    assert due_at - created_at == timedelta(minutes=480)


async def test_unknown_calendar_in_policy_is_rejected(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Несуществующий календарь в политике отвергается внятно, а не отказом базы."""
    response = await client.post(
        "/api/v1/sla-policies/",
        json={
            "name": factories.unique("Политика"),
            "first_response_mins": 60,
            "resolution_mins": 480,
            "calendar_id": 9999,
        },
        headers=as_admin,
    )

    assert response.status_code == 422


# --- Пауза ---------------------------------------------------------------------------- #


async def _move(
    client: AsyncClient, ticket_id: int, status_id: int, headers: dict[str, str]
) -> None:
    """Перевести заявку в статус."""
    response = await client.patch(
        f"/api/v1/tickets/{ticket_id}/status", json={"status_id": status_id}, headers=headers
    )
    assert response.status_code == 200, response.text


async def test_waiting_for_the_requester_moves_the_deadline(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Время ожидания ответа заявителя прибавляется к сроку.

    Без сдвига заявка, провисевшая в ожидании неделю, возвращалась бы в работу
    уже просроченной — по вине заявителя.

    Календарь здесь не нужен: круглосуточная политика делает проверку
    независимой от дня недели, а рабочее время паузы разобрано отдельно.
    """
    policy_id = await _policy(client, as_admin, calendar_id=None)
    ticket = await _ticket(client, as_agent, policy_id)
    ticket_id = int(ticket["id"])

    await _move(client, ticket_id, factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS], as_agent)
    await _move(client, ticket_id, factories.STATUS_IDS[TicketStatusCode.PENDING], as_agent)

    # Ожидание длилось три часа: подделываем отметку, иначе пауза измерялась бы
    # миллисекундами теста.
    row = await seeded_db.get(Ticket, ticket_id)
    assert row is not None
    before = row.due_at
    assert before is not None
    row.sla_paused_at = utcnow() - timedelta(hours=3)
    await seeded_db.commit()

    await _move(client, ticket_id, factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS], as_agent)

    await seeded_db.refresh(row)
    # Заявка перечитывается в новую переменную: так проверяется то, что лежит в
    # базе, а не то, что мы сами записали в объект строкой выше.
    saved = await seeded_db.get(Ticket, ticket_id)
    assert saved is not None
    assert saved.sla_paused_at is None
    assert saved.due_at is not None
    # Допуск в минуту: между подделкой отметки и переходом проходит время теста.
    assert timedelta(minutes=179) <= saved.due_at - before <= timedelta(minutes=181)


async def test_deadline_shift_is_recorded(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Сдвиг срока попадает в журнал как изменение системы.

    Человек, который увидит новую дату, вправе узнать, откуда она взялась.
    """
    policy_id = await _policy(client, as_admin, calendar_id=None)
    ticket = await _ticket(client, as_agent, policy_id)
    ticket_id = int(ticket["id"])

    await _move(client, ticket_id, factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS], as_agent)
    await _move(client, ticket_id, factories.STATUS_IDS[TicketStatusCode.PENDING], as_agent)
    row = await seeded_db.get(Ticket, ticket_id)
    assert row is not None
    row.sla_paused_at = utcnow() - timedelta(hours=3)
    await seeded_db.commit()
    await _move(client, ticket_id, factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS], as_agent)

    history = await client.get(f"/api/v1/tickets/{ticket_id}/history", headers=as_agent)
    shifts = [
        item
        for item in history.json()
        if item["field"] == "due_at" and item["action"] == AuditAction.UPDATED
    ]

    assert len(shifts) == 1
    # Автор — система: срок сдвинул не тот, кто нажал кнопку, а правило.
    assert shifts[0]["actor_id"] is None


async def test_ticket_without_policy_survives_the_pause(
    client: AsyncClient, as_agent: dict[str, str]
) -> None:
    """Заявка без политики SLA проходит паузу без сроков и без ошибок."""
    response = await client.post(
        "/api/v1/tickets/",
        json={"subject": "Без политики", "body": "Описание заявки", "priority_id": 1},
        headers=as_agent,
    )
    ticket_id = int(response.json()["id"])

    await _move(client, ticket_id, factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS], as_agent)
    await _move(client, ticket_id, factories.STATUS_IDS[TicketStatusCode.PENDING], as_agent)
    await _move(client, ticket_id, factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS], as_agent)

    assert (await client.get(f"/api/v1/tickets/{ticket_id}", headers=as_agent)).status_code == 200
