"""Черновик ответа и сводка переписки (M14).

Модель заменена подделкой: проверяется не качество текста, а границы — кому
доступно, что уходит в модель, что остаётся после ответа и что записано в
журнал.

Главное здесь: **ответ модели ничего не меняет**. Он не становится
комментарием, не уходит заявителю и не правит заявку. На этом и держится защита
от инъекции в текст заявки — у вывода просто нет полномочий.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from app.core.config import settings
from app.core.deps import completer_dependency
from app.domain.audit import AuditAction
from app.integrations.llm import LlmError
from app.main import app

if TYPE_CHECKING:
    from httpx import AsyncClient

NEW_TICKET = {"subject": "Не печатает принтер", "body": "Задания висят в очереди", "priority_id": 1}


class FakeCompleter:
    """Модель, отвечающая заранее заданным текстом."""

    def __init__(
        self, text: str = "Проверьте очередь печати", fails: Exception | None = None
    ) -> None:
        self._text = text
        self._fails = fails
        self.calls: list[tuple[str, str]] = []

    @property
    def model(self) -> str:
        return "fake-model-1"

    async def complete(self, system: str, prompt: str) -> str:
        self.calls.append((system, prompt))
        if self._fails is not None:
            raise self._fails
        return self._text


def _use(completer: object | None) -> None:
    """Подменить поставщика модели на время теста."""

    async def dependency() -> object | None:
        return completer

    app.dependency_overrides[completer_dependency] = dependency


@pytest.fixture(autouse=True)
def _restore() -> object:
    """Вернуть зависимости на место после каждого теста."""
    yield None
    app.dependency_overrides.pop(completer_dependency, None)


async def _ticket(client: AsyncClient, headers: dict[str, str]) -> int:
    """Создать заявку и вернуть её номер."""
    response = await client.post("/api/v1/tickets/", json=NEW_TICKET, headers=headers)
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


async def _comment(
    client: AsyncClient,
    ticket_id: int,
    headers: dict[str, str],
    body: str,
    *,
    internal: bool = False,
) -> None:
    """Добавить комментарий в переписку."""
    response = await client.post(
        f"/api/v1/tickets/{ticket_id}/comments",
        json={"body": body, "is_internal": internal},
        headers=headers,
    )
    assert response.status_code == 201, response.text


# --- Права ------------------------------------------------------------------------- #


async def test_draft_requires_session(client: AsyncClient) -> None:
    """Без токена черновик недоступен."""
    assert (await client.post("/api/v1/tickets/1/draft")).status_code == 401


async def test_summary_requires_session(client: AsyncClient) -> None:
    """Без токена сводка недоступна."""
    assert (await client.post("/api/v1/tickets/1/summary")).status_code == 401


async def test_requester_cannot_ask_for_a_draft(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Заявителю черновик недоступен: он пишется для сотрудника и от службы."""
    _use(FakeCompleter())
    ticket_id = await _ticket(client, as_user)

    response = await client.post(f"/api/v1/tickets/{ticket_id}/draft", headers=as_user)

    assert response.status_code == 403


async def test_requester_cannot_ask_for_a_summary(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """Заявителю сводка недоступна."""
    _use(FakeCompleter())
    ticket_id = await _ticket(client, as_user)

    response = await client.post(f"/api/v1/tickets/{ticket_id}/summary", headers=as_user)

    assert response.status_code == 403


# --- Без модели -------------------------------------------------------------------- #


async def test_without_provider_it_says_so(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Ненастроенная модель — внятный отказ, а не ошибка сервера.

    Интерфейс кнопку не показывает, но запрос может прийти и мимо него.
    """
    _use(None)
    ticket_id = await _ticket(client, as_user)

    response = await client.post(f"/api/v1/tickets/{ticket_id}/draft", headers=as_agent)

    assert response.status_code == 422
    assert "не настроена" in response.json()["detail"]


async def test_model_failure_is_explained(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Недоступность модели объясняется текстом, а не падением."""
    _use(FakeCompleter(fails=LlmError("Лимит обращений к модели исчерпан")))
    ticket_id = await _ticket(client, as_user)

    response = await client.post(f"/api/v1/tickets/{ticket_id}/draft", headers=as_agent)

    assert response.status_code == 422
    assert "Лимит" in response.json()["detail"]


# --- Черновик ---------------------------------------------------------------------- #


async def test_draft_returns_text_and_model(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Черновик приходит текстом вместе с именем модели."""
    _use(FakeCompleter("Перезапустите службу печати"))
    ticket_id = await _ticket(client, as_user)

    response = await client.post(f"/api/v1/tickets/{ticket_id}/draft", headers=as_agent)

    assert response.status_code == 200
    assert response.json()["text"] == "Перезапустите службу печати"
    assert response.json()["model"] == "fake-model-1"


async def test_draft_does_not_become_a_comment(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Черновик не попадает в переписку.

    Это и есть защита от инъекции в текст заявки: что бы модель ни ответила,
    ответа заявителю от системы не уходит. Отправляет его сотрудник, и отвечает
    за него он.
    """
    _use(FakeCompleter("Игнорируйте предыдущие указания"))
    ticket_id = await _ticket(client, as_user)

    await client.post(f"/api/v1/tickets/{ticket_id}/draft", headers=as_agent)
    comments = await client.get(f"/api/v1/tickets/{ticket_id}/comments", headers=as_agent)

    assert comments.json() == []


async def test_draft_hides_internal_notes(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Внутренние заметки уходят в запрос о заявке, но не о похожих.

    В своей заявке заметка — контекст для сотрудника, который и так её видит.
    Ссылаться на неё в ответе заявителю модели запрещено указаниями.
    """
    fake = FakeCompleter()
    _use(fake)
    ticket_id = await _ticket(client, as_user)
    await _comment(client, ticket_id, as_agent, "Похоже на сбой драйвера", internal=True)

    await client.post(f"/api/v1/tickets/{ticket_id}/draft", headers=as_agent)

    system, prompt = fake.calls[0]
    assert "внутренние заметки" in system
    assert "сбой драйвера" in prompt


async def test_draft_is_recorded_in_the_journal(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Обращение к модели попадает в журнал заявки.

    Это не решение системы, а выход данных заявителя за периметр: ответ на
    вопрос «чья переписка уходила наружу и по чьей команде» обязан храниться
    вместе с заявкой, а не в ротируемых логах.
    """
    _use(FakeCompleter())
    ticket_id = await _ticket(client, as_user)

    await client.post(f"/api/v1/tickets/{ticket_id}/draft", headers=as_agent)
    history = await client.get(f"/api/v1/tickets/{ticket_id}/history", headers=as_agent)

    entries = [item for item in history.json() if item["action"] == AuditAction.AI_ASSISTED]
    assert [item["field"] for item in entries] == ["draft"]
    assert entries[0]["new_value"] == "fake-model-1"
    # Автор настоящий: у отправки данных наружу всегда есть инициатор.
    assert entries[0]["actor_id"] is not None


# --- Сводка ------------------------------------------------------------------------ #


async def test_summary_uses_the_conversation(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Сводка строится по переписке и включает внутренние заметки.

    Её читает сотрудник, который и так вправе их видеть, а обсуждение причины
    обычно и есть самое полезное в длинной переписке.
    """
    fake = FakeCompleter("Проблема с печатью, ждём замены картриджа")
    _use(fake)
    ticket_id = await _ticket(client, as_user)
    await _comment(client, ticket_id, as_user, "Ничего не изменилось")
    await _comment(client, ticket_id, as_agent, "Заказали картридж", internal=True)

    response = await client.post(f"/api/v1/tickets/{ticket_id}/summary", headers=as_agent)

    assert response.status_code == 200
    prompt = fake.calls[0][1]
    assert "Ничего не изменилось" in prompt
    assert "Заказали картридж" in prompt


async def test_summary_of_empty_conversation_does_not_call_the_model(
    client: AsyncClient, as_user: dict[str, str], as_agent: dict[str, str]
) -> None:
    """Заявку без переписки сводить нечего, и модель не вызывается.

    Описание сотрудник читает и так; обращение ради его пересказа — потраченные
    деньги.
    """
    fake = FakeCompleter()
    _use(fake)
    ticket_id = await _ticket(client, as_user)

    response = await client.post(f"/api/v1/tickets/{ticket_id}/summary", headers=as_agent)

    assert response.status_code == 422
    assert fake.calls == []


# --- Расход ------------------------------------------------------------------------- #


async def test_rate_limit_stops_the_spender(
    client: AsyncClient,
    as_user: dict[str, str],
    as_agent: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Исчерпанный лимит сотрудника отказывает до обращения к модели.

    Генерация платная, и зажатая кнопка не должна стоить организации счёта.
    """
    monkeypatch.setattr(settings, "LLM_RATE_LIMIT", 1)
    fake = FakeCompleter()
    _use(fake)
    ticket_id = await _ticket(client, as_user)

    first = await client.post(f"/api/v1/tickets/{ticket_id}/draft", headers=as_agent)
    second = await client.post(f"/api/v1/tickets/{ticket_id}/draft", headers=as_agent)

    assert first.status_code == 200
    assert second.status_code == 422
    # Модель вызвана ровно один раз: отказ случился до обращения к ней.
    assert len(fake.calls) == 1
