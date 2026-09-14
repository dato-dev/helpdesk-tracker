"""Приёмник вебхуков трекера (M12).

Проверяется вся дорога события: подпись, опознание соединения, разбор и
применение к заявке. Ниже по течению — сервис синхронизации, он закрыт
отдельно; здесь важно, что мимо подписи не пройдёт ничего.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from app.db.models import Comment
from app.domain.tickets import TicketStatusCode
from app.domain.trackers import TrackerKind
from app.repositories import users as users_repo
from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

SECRET = "github-webhook-secret-2026"
CODE = "backend-github"
ENDPOINT = f"/api/v1/integrations/trackers/{CODE}"
ISSUE = "17"


def _signed(body: dict[str, Any], *, secret: str = SECRET) -> tuple[bytes, dict[str, str]]:
    """Собрать тело и заголовки, как их шлёт GitHub."""
    raw = json.dumps(body).encode()
    digest = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {
        "X-Hub-Signature-256": f"sha256={digest}",
        "X-GitHub-Event": "issues",
        "X-GitHub-Delivery": factories.unique("delivery"),
        "Content-Type": "application/json",
    }


def _issue_event(**overrides: Any) -> dict[str, Any]:
    """Событие о закрытии задачи."""
    return {
        "action": "closed",
        "issue": {
            "number": int(ISSUE),
            "title": "HD-1 Не печатает принтер",
            "body": "Из заявки",
            "state": "closed",
            "html_url": "https://github.com/team/backend/issues/17",
            **overrides,
        },
        "sender": {"login": "petrov"},
    }


async def _linked(db: AsyncSession, **connection: Any) -> Any:
    """Заявка со связанной задачей GitHub."""
    user = await users_repo.get_by_email(db, "user@example.com")
    assert user is not None
    ticket = await factories.create_ticket(
        db,
        requester_id=user.id,
        status_id=factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS],
    )
    settings: dict[str, Any] = {
        "webhook_secret": SECRET,
        "account_id": "helpdesk[bot]",
        **connection,
    }
    tracker = await factories.create_tracker(db, kind=TrackerKind.GITHUB, code=CODE, **settings)
    await factories.create_link(
        db, ticket_id=ticket.id, connection_id=tracker.id, external_id=ISSUE
    )
    await db.commit()
    return ticket


# --- Подлинность ------------------------------------------------------------- #


async def test_signed_event_is_accepted(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Подписанное событие принимается и меняет заявку."""
    ticket = await _linked(seeded_db)
    raw, headers = _signed(_issue_event())

    response = await client.post(ENDPOINT, content=raw, headers=headers)

    assert response.status_code == 202
    assert response.json()["outcome"] == "status"
    await seeded_db.refresh(ticket)
    assert ticket.status_id == factories.STATUS_IDS[TicketStatusCode.RESOLVED]


async def test_unsigned_event_rejected(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Без подписи событие не принимается.

    Открытый приёмник, меняющий статусы заявок, — способ управлять чужой
    поддержкой.
    """
    await _linked(seeded_db)
    raw, headers = _signed(_issue_event())
    del headers["X-Hub-Signature-256"]

    assert (await client.post(ENDPOINT, content=raw, headers=headers)).status_code == 401


async def test_foreign_signature_rejected(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Подпись чужим секретом не проходит."""
    await _linked(seeded_db)
    raw, headers = _signed(_issue_event(), secret="другой-секрет")

    assert (await client.post(ENDPOINT, content=raw, headers=headers)).status_code == 401


async def test_tampered_body_rejected(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Подменённое после подписи тело не проходит.

    Подпись считается по сырым байтам именно поэтому.
    """
    await _linked(seeded_db)
    raw, headers = _signed(_issue_event())

    response = await client.post(ENDPOINT, content=raw + b" ", headers=headers)
    assert response.status_code == 401


async def test_unknown_connection_rejected(client: AsyncClient) -> None:
    """Неизвестный код отвечает так же, как отключённое соединение.

    Различать их значило бы подтверждать существование интеграции перебором.
    """
    raw, headers = _signed(_issue_event())

    response = await client.post(
        "/api/v1/integrations/trackers/несуществующий", content=raw, headers=headers
    )
    assert response.status_code == 401


async def test_disabled_connection_rejected(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Отключённое соединение событий не принимает."""
    await _linked(seeded_db, is_active=False)
    raw, headers = _signed(_issue_event())

    assert (await client.post(ENDPOINT, content=raw, headers=headers)).status_code == 401


async def test_connection_without_secret_rejects_everything(
    client: AsyncClient, seeded_db: AsyncSession
) -> None:
    """Соединение без секрета не принимает вебхуки вовсе.

    Пустая настройка означает, что вебхук не заводили, — принимать «пока без
    проверки» нельзя.
    """
    await _linked(seeded_db, webhook_secret=None)
    raw, headers = _signed(_issue_event())

    assert (await client.post(ENDPOINT, content=raw, headers=headers)).status_code == 401


# --- Разбор ------------------------------------------------------------------- #


async def test_comment_becomes_internal_note(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Комментарий из задачи попадает в заявку."""
    ticket = await _linked(seeded_db)
    body = _issue_event()
    body["comment"] = {"id": 555, "body": "Починили, катим в релиз", "user": {"login": "sidorov"}}
    raw, headers = _signed(body)
    headers["X-GitHub-Event"] = "issue_comment"

    response = await client.post(ENDPOINT, content=raw, headers=headers)

    assert response.json()["outcome"] == "comment"
    rows = await seeded_db.execute(select(Comment).where(Comment.ticket_id == ticket.id))
    comment = rows.scalars().one()
    assert "Починили, катим в релиз" in comment.body
    assert comment.is_internal is True


async def test_own_comment_is_echo(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Комментарий нашего же приложения не возвращается в заявку."""
    ticket = await _linked(seeded_db)
    body = _issue_event()
    body["comment"] = {"id": 556, "body": "Заявка принята", "user": {"login": "helpdesk[bot]"}}
    raw, headers = _signed(body)
    headers["X-GitHub-Event"] = "issue_comment"

    response = await client.post(ENDPOINT, content=raw, headers=headers)

    assert response.json()["outcome"] == "echo"
    rows = await seeded_db.execute(select(Comment).where(Comment.ticket_id == ticket.id))
    assert list(rows.scalars().all()) == []


async def test_redelivery_is_recognised(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Повторная доставка того же события ничего не меняет."""
    await _linked(seeded_db)
    raw, headers = _signed(_issue_event())

    first = await client.post(ENDPOINT, content=raw, headers=headers)
    second = await client.post(ENDPOINT, content=raw, headers=headers)

    assert first.json()["outcome"] == "status"
    assert second.json()["outcome"] == "duplicate"


async def test_missing_delivery_id_rejected(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Без идентификатора доставки повтор не отличить от нового события."""
    await _linked(seeded_db)
    raw, headers = _signed(_issue_event())
    del headers["X-GitHub-Delivery"]

    assert (await client.post(ENDPOINT, content=raw, headers=headers)).status_code == 422


async def test_broken_json_rejected(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Тело, не разобранное как JSON, отвергается после проверки подписи."""
    await _linked(seeded_db)
    raw = b"{not json"
    digest = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()

    response = await client.post(
        ENDPOINT,
        content=raw,
        headers={
            "X-Hub-Signature-256": f"sha256={digest}",
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": "d-broken",
            "Content-Type": "application/json",
        },
    )
    assert response.status_code == 422


@pytest.mark.parametrize("event", ["push", "ping", "workflow_run"])
async def test_events_we_do_not_handle_are_accepted(
    client: AsyncClient, seeded_db: AsyncSession, event: str
) -> None:
    """Событие, которое мы не разбираем, принимается без ошибки.

    Отказ означал бы для GitHub неуспешную доставку и бесконечный повтор
    события, разобрать которое мы не сможем никогда.
    """
    await _linked(seeded_db)
    raw, headers = _signed({"ref": "refs/heads/main"})
    headers["X-GitHub-Event"] = event

    response = await client.post(ENDPOINT, content=raw, headers=headers)

    assert response.status_code == 202
    assert response.json()["outcome"] == "nothing"


# --- GitLab: тот же приёмник, другой способ подтвердить подлинность ------------- #

GITLAB_CODE = "backend-gitlab"
GITLAB_ENDPOINT = f"/api/v1/integrations/trackers/{GITLAB_CODE}"


def _gitlab_event() -> dict[str, Any]:
    """Событие GitLab о закрытии задачи."""
    return {
        "object_kind": "issue",
        "user": {"username": "petrov", "name": "Пётр Петров"},
        "object_attributes": {
            "iid": int(ISSUE),
            "title": "HD-1 Проверка",
            "description": "из заявки",
            "state": "closed",
            "url": "https://gitlab.example.com/team/backend/-/issues/17",
        },
    }


async def _linked_gitlab(db: AsyncSession, **connection: Any) -> Any:
    """Заявка со связанной задачей GitLab."""
    user = await users_repo.get_by_email(db, "user@example.com")
    assert user is not None
    ticket = await factories.create_ticket(
        db,
        requester_id=user.id,
        status_id=factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS],
    )
    settings: dict[str, Any] = {
        "webhook_secret": SECRET,
        "account_id": "project_42_bot",
        **connection,
    }
    tracker = await factories.create_tracker(
        db, kind=TrackerKind.GITLAB, code=GITLAB_CODE, **settings
    )
    await factories.create_link(
        db, ticket_id=ticket.id, connection_id=tracker.id, external_id=ISSUE
    )
    await db.commit()
    return ticket


async def test_gitlab_event_accepted_by_token(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """GitLab подтверждает подлинность секретом в заголовке, а не подписью."""
    ticket = await _linked_gitlab(seeded_db)

    response = await client.post(
        GITLAB_ENDPOINT,
        json=_gitlab_event(),
        headers={
            "X-Gitlab-Token": SECRET,
            "X-Gitlab-Event": "Issue Hook",
            "X-Gitlab-Event-UUID": "u-1",
        },
    )

    assert response.status_code == 202
    assert response.json()["outcome"] == "status"
    await seeded_db.refresh(ticket)
    assert ticket.status_id == factories.STATUS_IDS[TicketStatusCode.RESOLVED]


async def test_gitlab_rejects_wrong_token(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Чужой секрет не проходит.

    Значение латиницей: заголовки переносят только ASCII, и кириллицу сюда не
    отправит ни клиент теста, ни настоящий GitLab. Устойчивость к ней
    проверяется там, где сравнение вызывается напрямую (SEC-16).
    """
    await _linked_gitlab(seeded_db)

    response = await client.post(
        GITLAB_ENDPOINT,
        json=_gitlab_event(),
        headers={
            "X-Gitlab-Token": "counterfeit-token",
            "X-Gitlab-Event": "Issue Hook",
            "X-Gitlab-Event-UUID": "u-2",
        },
    )
    assert response.status_code == 401


async def test_github_signature_does_not_open_gitlab(
    client: AsyncClient, seeded_db: AsyncSession
) -> None:
    """Подпись в стиле GitHub не годится для соединения GitLab.

    Разбор выбирается по виду соединения, а не по тому, какие заголовки прислал
    отправитель: иначе достаточно было бы прислать «чужие» заголовки.
    """
    await _linked_gitlab(seeded_db)
    raw, headers = _signed(_gitlab_event())

    assert (await client.post(GITLAB_ENDPOINT, content=raw, headers=headers)).status_code == 401


async def test_gitlab_note_becomes_comment(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Комментарий GitLab попадает в заявку."""
    ticket = await _linked_gitlab(seeded_db)

    response = await client.post(
        GITLAB_ENDPOINT,
        json={
            "object_kind": "note",
            "user": {"username": "sidorov", "name": "Иван Сидоров"},
            "object_attributes": {"id": 555, "note": "Починили, катим в релиз"},
            "issue": {"iid": int(ISSUE), "title": "HD-1 Проверка"},
        },
        headers={
            "X-Gitlab-Token": SECRET,
            "X-Gitlab-Event": "Note Hook",
            "X-Gitlab-Event-UUID": "u-3",
        },
    )

    assert response.json()["outcome"] == "comment"
    rows = await seeded_db.execute(select(Comment).where(Comment.ticket_id == ticket.id))
    assert "Починили, катим в релиз" in rows.scalars().one().body


# --- Jira: подпись как у GitHub, заголовки свои --------------------------------- #

JIRA_CODE = "support-jira"
JIRA_ENDPOINT = f"/api/v1/integrations/trackers/{JIRA_CODE}"
JIRA_KEY = "SUP-17"


def _jira_signed(body: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
    """Тело и заголовки, как их шлёт Jira."""
    raw = json.dumps(body).encode()
    digest = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {
        # Без «-256», в отличие от GitHub: обе следуют WebSub, но имена разные.
        "X-Hub-Signature": f"sha256={digest}",
        "X-Atlassian-Webhook-Identifier": factories.unique("delivery"),
        "Content-Type": "application/json",
    }


def _jira_event(category: str = "done") -> dict[str, Any]:
    """Событие Jira об изменении задачи."""
    return {
        "webhookEvent": "jira:issue_updated",
        "user": {"accountId": "5b10a2", "displayName": "Пётр Петров"},
        "issue": {
            "key": JIRA_KEY,
            "fields": {
                "summary": "HD-1 Проверка",
                "description": "из заявки",
                "status": {"name": "Выкачено", "statusCategory": {"key": category}},
            },
        },
    }


async def _linked_jira(db: AsyncSession) -> Any:
    """Заявка со связанной задачей Jira."""
    user = await users_repo.get_by_email(db, "user@example.com")
    assert user is not None
    ticket = await factories.create_ticket(
        db,
        requester_id=user.id,
        status_id=factories.STATUS_IDS[TicketStatusCode.IN_PROGRESS],
    )
    tracker = await factories.create_tracker(
        db,
        kind=TrackerKind.JIRA,
        code=JIRA_CODE,
        project="SUP",
        webhook_secret=SECRET,
        account_id="5b10bot",
    )
    await factories.create_link(
        db, ticket_id=ticket.id, connection_id=tracker.id, external_id=JIRA_KEY
    )
    await db.commit()
    return ticket


async def test_jira_done_category_resolves_ticket(
    client: AsyncClient, seeded_db: AsyncSession
) -> None:
    """Задача в категории «готово» переводит заявку в «решена».

    Статус называется «Выкачено» — по названию судить нельзя, только по
    категории.
    """
    ticket = await _linked_jira(seeded_db)
    raw, headers = _jira_signed(_jira_event())

    response = await client.post(JIRA_ENDPOINT, content=raw, headers=headers)

    assert response.status_code == 202
    assert response.json()["outcome"] == "status"
    await seeded_db.refresh(ticket)
    assert ticket.status_id == factories.STATUS_IDS[TicketStatusCode.RESOLVED]


async def test_jira_rejects_unsigned(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Без подписи событие не принимается."""
    await _linked_jira(seeded_db)
    raw, headers = _jira_signed(_jira_event())
    del headers["X-Hub-Signature"]

    assert (await client.post(JIRA_ENDPOINT, content=raw, headers=headers)).status_code == 401


async def test_jira_rejects_github_header(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Подпись в заголовке GitHub для Jira не годится.

    Разбор выбирается по виду соединения: иначе достаточно было бы прислать
    «чужие» заголовки, чтобы попасть на другую проверку.
    """
    await _linked_jira(seeded_db)
    raw, headers = _jira_signed(_jira_event())
    headers["X-Hub-Signature-256"] = headers.pop("X-Hub-Signature")

    assert (await client.post(JIRA_ENDPOINT, content=raw, headers=headers)).status_code == 401


async def test_jira_redelivery_is_recognised(client: AsyncClient, seeded_db: AsyncSession) -> None:
    """Повтор доставки отсекается: Jira не меняет идентификатор при ретрае."""
    await _linked_jira(seeded_db)
    raw, headers = _jira_signed(_jira_event())

    first = await client.post(JIRA_ENDPOINT, content=raw, headers=headers)
    second = await client.post(JIRA_ENDPOINT, content=raw, headers=headers)

    assert first.json()["outcome"] == "status"
    assert second.json()["outcome"] == "duplicate"
