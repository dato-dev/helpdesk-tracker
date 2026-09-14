"""Права и поведение подсказок по заявке (M14).

Само сходство считает СУБД, и его проверки живут в ``tests/integration``.
Здесь — то, за что отвечает код: кому подсказки доступны, что происходит без
настроенной модели и чем отвечает заявка, вектор которой ещё не посчитан.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.repositories import users as users_repo
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

DRAFT = {"subject": "Не печатает принтер", "body": "Задания висят в очереди"}


async def _ticket(client: AsyncClient, headers: dict[str, str]) -> int:
    """Создать заявку и вернуть её идентификатор."""
    response = await client.post(
        "/api/v1/tickets/",
        json={"subject": "Не работает почта", "body": "Outlook не запускается", "priority_id": 1},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


# --- Права ------------------------------------------------------------------------ #


async def test_duplicates_require_session(client: AsyncClient) -> None:
    """Без токена подсказки закрыты."""
    assert (await client.post("/api/v1/tickets/duplicates", json=DRAFT)).status_code == 401


async def test_triage_requires_session(client: AsyncClient) -> None:
    """Разбор классификатора без токена недоступен."""
    assert (await client.get("/api/v1/tickets/1/triage")).status_code == 401


async def test_requester_cannot_read_triage(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Заявителю разбор недоступен.

    Категорию и приоритет он всё равно не меняет, а перечень похожих закрытых
    заявок показал бы ему чужие обращения.
    """
    ticket_id = await _ticket(client, as_user)

    response = await client.get(f"/api/v1/tickets/{ticket_id}/triage", headers=as_user)

    assert response.status_code == 403


async def test_duplicates_of_foreign_ticket_are_not_found(
    client: AsyncClient, seeded_db: AsyncSession, as_user: dict[str, str]
) -> None:
    """Чужая заявка отвечает «не найдена», а не пустым списком.

    Пустой список подтвердил бы, что заявка с таким номером существует.
    """
    other = await users_repo.get_by_email(seeded_db, "other@example.com")
    assert other is not None
    ticket = await factories.create_ticket(seeded_db, requester_id=other.id)
    await seeded_db.commit()

    response = await client.get(f"/api/v1/tickets/{ticket.id}/duplicates", headers=as_user)

    assert response.status_code == 404


async def test_agent_reads_triage_of_any_ticket(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Сотруднику разбор доступен по любой заявке."""
    ticket_id = await _ticket(client, as_user)

    response = await client.get(f"/api/v1/tickets/{ticket_id}/triage", headers=as_agent)

    assert response.status_code == 200


# --- Поведение без модели --------------------------------------------------------- #


async def test_draft_without_provider_returns_nothing(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Без поставщика эмбеддингов подсказка пуста, а не ошибочна.

    Форма создания заявки обязана работать и тогда, когда модель не настроена:
    отказ здесь означал бы, что человек не может завести заявку.
    """
    response = await client.post("/api/v1/tickets/duplicates", json=DRAFT, headers=as_user)

    assert response.status_code == 200
    assert response.json() == []


async def test_ticket_without_vector_has_no_duplicates(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Заявка без посчитанного вектора отвечает пустым списком.

    Вектор считается фоном, и первые секунды жизни заявки — обычное состояние,
    а не ошибка.
    """
    ticket_id = await _ticket(client, as_user)

    response = await client.get(f"/api/v1/tickets/{ticket_id}/duplicates", headers=as_user)

    assert response.status_code == 200
    assert response.json() == []


async def test_ticket_without_vector_has_no_triage(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Разбор заявки без вектора возвращает пустое предложение, а не отказ.

    Здесь же приезжает признак «настроена ли генеративная модель»: карточка
    заявки узнаёт из этого ответа, показывать ли кнопки черновика и сводки, и
    отдельного запроса ради них не делает.
    """
    ticket_id = await _ticket(client, as_user)

    response = await client.get(f"/api/v1/tickets/{ticket_id}/triage", headers=as_agent)

    assert response.status_code == 200
    assert response.json() == {
        "category": None,
        "priority": None,
        "neighbours": [],
        "assistant_available": False,
    }


async def test_empty_draft_is_rejected(client: AsyncClient, as_user: dict[str, str]) -> None:
    """Пустая тема отвергается проверкой схемы, а не уходит в модель."""
    response = await client.post(
        "/api/v1/tickets/duplicates", json={"subject": "", "body": ""}, headers=as_user
    )

    assert response.status_code == 422


async def test_unknown_field_in_draft_is_rejected(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Лишнее поле в черновике отвергается.

    Схема с ``extra="forbid"`` не даёт передать сюда, например, чужой
    ``requester_id`` в надежде, что он на что-то повлияет.
    """
    response = await client.post(
        "/api/v1/tickets/duplicates",
        json={**DRAFT, "requester_id": "00000000-0000-0000-0000-000000000000"},
        headers=as_user,
    )

    assert response.status_code == 422
