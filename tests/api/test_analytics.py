"""Отчётность, оценки и выгрузка (M15).

Сами агрегаты считает СУБД, и их арифметика проверяется на настоящем
PostgreSQL (``tests/integration/test_analytics.py``). Здесь — то, за что
отвечает код: кому отчёт доступен, кто и когда вправе поставить оценку и в
каком виде уходит выгрузка.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.domain.tickets import TicketStatusCode
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient

REPORT = "/api/v1/analytics/report"
RATINGS = "/api/v1/analytics/ratings"


async def _ticket(client: AsyncClient, headers: dict[str, str]) -> int:
    """Создать заявку и вернуть её номер."""
    response = await client.post(
        "/api/v1/tickets/",
        json={"subject": "Не печатает принтер", "body": "Задания висят", "priority_id": 1},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


async def _move(
    client: AsyncClient, ticket_id: int, code: TicketStatusCode, headers: dict[str, str]
) -> None:
    """Перевести заявку в статус."""
    response = await client.patch(
        f"/api/v1/tickets/{ticket_id}/status",
        json={"status_id": factories.STATUS_IDS[code]},
        headers=headers,
    )
    assert response.status_code == 200, response.text


async def _rate(
    client: AsyncClient, ticket_id: int, headers: dict[str, str], **payload: Any
) -> Any:
    """Поставить оценку."""
    return await client.post(
        f"/api/v1/analytics/tickets/{ticket_id}/rating",
        json={"score": 5, **payload},
        headers=headers,
    )


# --- Права ------------------------------------------------------------------------- #


async def test_report_requires_a_session(client: AsyncClient) -> None:
    """Без токена отчёт закрыт."""
    assert (await client.get(REPORT)).status_code == 401


async def test_requester_does_not_see_the_report(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Заявителю отчёт недоступен: он считается по всем заявкам организации."""
    assert (await client.get(REPORT, headers=as_user)).status_code == 403
    assert (await client.get(RATINGS, headers=as_user)).status_code == 403


async def test_agent_sees_the_report(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Сотруднику отчёт доступен."""
    response = await client.get(REPORT, headers=as_agent)

    assert response.status_code == 200
    assert response.json()["days"] == 30


async def test_period_is_limited(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Период ограничен годом: отчёт за пять лет по дням никто не читает."""
    assert (await client.get(f"{REPORT}?days=5000", headers=as_agent)).status_code == 422
    assert (await client.get(f"{REPORT}?days=0", headers=as_agent)).status_code == 422


# --- Сводка ------------------------------------------------------------------------- #


async def test_empty_period_does_not_divide_by_zero(
    client: AsyncClient, as_agent: dict[str, str]
) -> None:
    """Пустой период отвечает нулями, а не ошибкой деления.

    Доля нарушений считается сервером: клиент, делящий сам, однажды разделит на
    ноль.
    """
    response = await client.get(REPORT, headers=as_agent)

    summary = response.json()["summary"]
    assert summary["created"] == 0
    assert summary["breached_share"] == 0.0
    # Пустое среднее — «не по чему считать», а не мгновенный ответ.
    assert summary["avg_resolution_hours"] is None


async def test_created_ticket_appears_in_the_summary(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Созданная заявка попадает в сводку."""
    await _ticket(client, as_user)

    response = await client.get(REPORT, headers=as_agent)

    assert response.json()["summary"]["created"] == 1


async def test_resolved_ticket_is_counted_as_resolved(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Решённая заявка учитывается отдельно от созданной.

    Заявка, созданная в прошлом месяце и решённая в этом, попадает в «решено»
    этого месяца и в «создано» прошлого — иначе сумма по месяцам не сходилась
    бы ни с чем.
    """
    ticket_id = await _ticket(client, as_user)
    await _move(client, ticket_id, TicketStatusCode.IN_PROGRESS, as_agent)
    await _move(client, ticket_id, TicketStatusCode.RESOLVED, as_agent)

    response = await client.get(REPORT, headers=as_agent)

    assert response.json()["summary"]["resolved"] == 1


# --- Оценка --------------------------------------------------------------------------- #


async def test_requester_rates_a_closed_ticket(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Заявитель оценивает свою решённую заявку."""
    ticket_id = await _ticket(client, as_user)
    await _move(client, ticket_id, TicketStatusCode.IN_PROGRESS, as_agent)
    await _move(client, ticket_id, TicketStatusCode.RESOLVED, as_agent)

    response = await _rate(client, ticket_id, as_user, comment="Быстро помогли")

    assert response.status_code == 201
    assert response.json()["score"] == 5


async def test_open_ticket_cannot_be_rated(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Незавершённую работу оценивать нечего."""
    ticket_id = await _ticket(client, as_user)

    response = await _rate(client, ticket_id, as_user)

    assert response.status_code == 422
    assert "решённую или закрытую" in response.json()["detail"]


async def test_agent_cannot_rate_someone_elses_ticket(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Оценивает автор заявки, а не исполнитель.

    Сотрудник, поставивший оценку своей же работе, сделал бы показатель
    бессмысленным. Ответ — «не найдена», как и у самой заявки: подтверждать её
    существование постороннему незачем.
    """
    ticket_id = await _ticket(client, as_user)
    await _move(client, ticket_id, TicketStatusCode.IN_PROGRESS, as_agent)
    await _move(client, ticket_id, TicketStatusCode.RESOLVED, as_agent)

    response = await _rate(client, ticket_id, as_agent)

    assert response.status_code == 404


async def test_ticket_is_rated_only_once(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Повторная оценка отвергается.

    Иначе показатель зависел бы от настойчивости, а не от качества работы.
    """
    ticket_id = await _ticket(client, as_user)
    await _move(client, ticket_id, TicketStatusCode.IN_PROGRESS, as_agent)
    await _move(client, ticket_id, TicketStatusCode.RESOLVED, as_agent)
    await _rate(client, ticket_id, as_user)

    second = await _rate(client, ticket_id, as_user, score=1)

    assert second.status_code == 422


async def test_score_is_limited_to_five(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Оценка вне шкалы отвергается проверкой схемы."""
    ticket_id = await _ticket(client, as_user)
    await _move(client, ticket_id, TicketStatusCode.IN_PROGRESS, as_agent)
    await _move(client, ticket_id, TicketStatusCode.RESOLVED, as_agent)

    assert (await _rate(client, ticket_id, as_user, score=6)).status_code == 422
    assert (await _rate(client, ticket_id, as_user, score=0)).status_code == 422


async def test_rating_is_visible_on_the_ticket(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Оценку видит и заявитель, и сотрудник.

    Первому — чтобы не оценить дважды, второму — чтобы увидеть отзыв о своей
    работе.
    """
    ticket_id = await _ticket(client, as_user)
    await _move(client, ticket_id, TicketStatusCode.IN_PROGRESS, as_agent)
    await _move(client, ticket_id, TicketStatusCode.RESOLVED, as_agent)
    await _rate(client, ticket_id, as_user, comment="Спасибо")

    seen_by_agent = await client.get(
        f"/api/v1/analytics/tickets/{ticket_id}/rating", headers=as_agent
    )

    assert seen_by_agent.json()["comment"] == "Спасибо"


async def test_unrated_ticket_answers_with_nothing(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Неоценённая заявка отвечает пустотой, а не ошибкой."""
    ticket_id = await _ticket(client, as_user)

    response = await client.get(f"/api/v1/analytics/tickets/{ticket_id}/rating", headers=as_user)

    assert response.status_code == 200
    assert response.json() is None


# --- Выгрузка ----------------------------------------------------------------------- #


async def test_export_is_csv_with_a_byte_order_mark(
    client: AsyncClient, as_agent: dict[str, str]
) -> None:
    """Выгрузка уходит CSV с меткой порядка байт.

    Без метки Excel в русской локали читает кириллицу как набор символов, и
    первое, что делает получатель отчёта, — жалуется на кракозябры.
    """
    response = await client.get("/api/v1/analytics/export/agents", headers=as_agent)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert response.text.startswith("﻿")
    # Разделитель — точка с запятой: запятую Excel в русской локали разбирает
    # как десятичный знак и складывает строку в одну ячейку.
    assert "Сотрудник;Заявок" in response.text


async def test_export_names_the_file(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Выгрузка приходит вложением с именем файла."""
    response = await client.get("/api/v1/analytics/export/dynamics", headers=as_agent)

    assert 'filename="dynamics.csv"' in response.headers["content-disposition"]


async def test_unknown_export_is_not_found(client: AsyncClient, as_agent: dict[str, str]) -> None:
    """Несуществующий разрез отвечает «не найдено», а не пустым файлом."""
    assert (await client.get("/api/v1/analytics/export/moon", headers=as_agent)).status_code == 404


async def test_export_is_closed_to_requesters(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Заявителю выгрузка недоступна — как и сам отчёт."""
    assert (await client.get("/api/v1/analytics/export/agents", headers=as_user)).status_code == 403
