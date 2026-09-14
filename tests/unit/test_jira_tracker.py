"""Клиент Jira и разбор её вебхуков (M12).

Отличия, ради которых этот файл отдельный: «закрыть» у Jira не действие, а
переход рабочего процесса со своим идентификатором в каждом проекте;
состояние читается по категории статуса, а не по его названию; способ
аутентификации зависит от того, облако это или Data Center.
"""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from app.domain.trackers import LinkState, TrackerKind
from app.integrations.trackers import inbound
from app.integrations.trackers.base import PermanentTrackerError, TrackerError
from app.integrations.trackers.jira import JiraTracker, parse_event

if TYPE_CHECKING:
    from collections.abc import Callable

SECRET = "jira-webhook-secret-2026"
KEY = "SUP"
BASE = "https://example.atlassian.net"


class _Connection:
    """Соединение в объёме, который нужен клиенту."""

    id = 1
    kind = TrackerKind.JIRA
    base_url = BASE
    project = KEY


class _Cloud:
    """Доступ к облаку: адрес почты плюс API-токен."""

    email: str | None = "bot@example.com"
    token = "api-token"
    close_transition: str | None = None


class _DataCenter:
    """Доступ к Data Center: токен предъявляется как Bearer."""

    email: str | None = None
    token = "pat-token"
    close_transition: str | None = None


def _tracker(
    handler: Callable[[httpx.Request], httpx.Response], project: object = None
) -> JiraTracker:
    """Клиент поверх поддельного транспорта."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url=BASE)
    return JiraTracker(
        _Connection(),  # type: ignore[arg-type]
        project or _Cloud(),  # type: ignore[arg-type]
        timeout=5.0,
        client=client,
    )


def _status(category: str) -> dict[str, Any]:
    """Поле статуса с заданной категорией."""
    return {"status": {"name": "Что угодно", "statusCategory": {"key": category}}}


# --- Аутентификация ----------------------------------------------------------- #


async def test_cloud_uses_basic_auth() -> None:
    """В облаке токен уходит вместе с адресом почты как Basic."""
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200, json={"issues": []})

    tracker = _tracker(handler)
    await tracker.find_issue("HD-1")

    expected = base64.b64encode(b"bot@example.com:api-token").decode()
    assert seen == [f"Basic {expected}"]
    await tracker.aclose()


async def test_data_center_uses_bearer() -> None:
    """Без адреса почты токен предъявляется как Bearer.

    Признак — заполненность адреса, а не отдельная настройка: две настройки,
    означающие одно, рано или поздно рассогласуются.
    """
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200, json={"issues": []})

    tracker = _tracker(handler, _DataCenter())
    await tracker.find_issue("HD-1")

    assert seen == ["Bearer pat-token"]
    await tracker.aclose()


# --- Подпись вебхука ------------------------------------------------------------ #


def test_signature_is_checked_by_jira_header() -> None:
    """Подпись берётся из ``X-Hub-Signature`` — без «-256», в отличие от GitHub."""
    import hashlib  # noqa: PLC0415
    import hmac  # noqa: PLC0415

    body = b'{"webhookEvent":"jira:issue_updated"}'
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()

    assert inbound.verify(TrackerKind.JIRA, SECRET, body, {"X-Hub-Signature": f"sha256={digest}"})
    # Заголовок GitHub для Jira не годится: разбор выбирается по виду трекера.
    assert not inbound.verify(
        TrackerKind.JIRA, SECRET, body, {"X-Hub-Signature-256": f"sha256={digest}"}
    )


def test_delivery_id_survives_retries() -> None:
    """Идентификатор доставки берётся из заголовка Jira.

    Он не меняется между повторами — ровно то, на чём держится журнал.
    """
    headers = {"X-Atlassian-Webhook-Identifier": "u-1", "X-Atlassian-Webhook-Retry": "2"}
    assert inbound.delivery_id(TrackerKind.JIRA, headers) == "u-1"


# --- Разбор события -------------------------------------------------------------- #


def _issue_event(category: str = "done", **overrides: Any) -> dict[str, Any]:
    """Событие об изменении задачи."""
    return {
        "webhookEvent": "jira:issue_updated",
        "user": {"accountId": "5b10a2", "displayName": "Пётр Петров"},
        "issue": {
            "key": "SUP-17",
            "fields": {
                "summary": "HD-42 Не печатает принтер",
                "description": "Пришло из заявки HD-42",
                **_status(category),
            },
        },
        **overrides,
    }


def test_done_category_means_closed() -> None:
    """Состояние определяется категорией статуса, а не его названием.

    В каждом проекте свой рабочий процесс, и «Готово» там называется как
    угодно; категория же одна на всю установку.
    """
    event = parse_event("jira:issue_updated", "u-1", _issue_event())

    assert event.external_id == "SUP-17"
    assert event.state is LinkState.CLOSED
    assert event.author_id == "5b10a2"


@pytest.mark.parametrize("category", ["new", "indeterminate"])
def test_unfinished_categories_mean_open(category: str) -> None:
    """Всё, что не «готово», считается открытым."""
    assert parse_event("jira:issue_updated", "u-2", _issue_event(category)).state is LinkState.OPEN


def test_unknown_category_is_not_guessed() -> None:
    """Незнакомая категория не выдаётся за открытую или закрытую."""
    body = _issue_event()
    body["issue"]["fields"]["status"] = {"statusCategory": {"key": "странная"}}

    assert parse_event("jira:issue_updated", "u-3", body).state is LinkState.UNKNOWN


def test_reference_found_in_issue() -> None:
    """Ссылка на заявку находится в теме и описании."""
    assert parse_event("jira:issue_updated", "u-4", _issue_event()).ticket_ids == [42]


def test_comment_parsed() -> None:
    """Комментарий разбирается вместе с его идентификатором и автором."""
    body = _issue_event()
    body["webhookEvent"] = "comment_created"
    body["comment"] = {
        "id": 10001,
        "body": "Воспроизвёл на стенде",
        "author": {"accountId": "5b10b3", "displayName": "Иван Сидоров"},
    }

    event = parse_event("comment_created", "u-5", body)

    assert event.comment == "Воспроизвёл на стенде"
    assert event.comment_id == "10001"
    # Автор берётся у комментария, а не у инициатора события.
    assert event.author_id == "5b10b3"
    assert event.author_name == "Иван Сидоров"


def test_unknown_event_does_not_crash() -> None:
    """Незнакомое событие разбирается в «ничего про задачу».

    Jira шлёт их десятками видов; отказ означал бы для неё неуспешную доставку
    и бесконечный повтор.
    """
    event = parse_event("sprint_started", "u-6", {"webhookEvent": "sprint_started", "sprint": {}})

    assert event.external_id is None
    assert event.state is None


# --- Закрытие через переход ------------------------------------------------------- #


def _workflow(*transitions: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    """Обработчик, отвечающий набором переходов и закрытой задачей."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/transitions"):
            if request.method == "GET":
                return httpx.Response(200, json={"transitions": list(transitions)})
            return httpx.Response(204)
        return httpx.Response(
            200, json={"key": "SUP-17", "fields": {"summary": "тема", **_status("done")}}
        )

    return handler


DONE = {"id": "31", "name": "Готово", "to": {"statusCategory": {"key": "done"}}}
IN_WORK = {"id": "11", "name": "В работу", "to": {"statusCategory": {"key": "indeterminate"}}}


async def test_closing_transition_found_by_category() -> None:
    """Без настройки переход подбирается по категории целевого статуса.

    Требовать идентификатор перехода от администратора значило бы заставлять
    его лезть в API за числом, которого он в интерфейсе Jira не видит.
    """
    posted: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/transitions"):
            if request.method == "GET":
                return httpx.Response(200, json={"transitions": [IN_WORK, DONE]})
            posted.append(json.loads(request.content))
            return httpx.Response(204)
        return httpx.Response(
            200, json={"key": "SUP-17", "fields": {"summary": "тема", **_status("done")}}
        )

    tracker = _tracker(handler)
    issue = await tracker.close_issue("SUP-17", None)

    assert posted[0] == {"transition": {"id": "31"}}
    assert issue.state is LinkState.CLOSED
    await tracker.aclose()


async def test_configured_transition_accepted_by_name() -> None:
    """Заданный на подключении переход принимается по имени.

    Администратор видит в Jira имена; идентификаторы ему искать негде.
    """

    class Configured(_Cloud):
        close_transition = "готово"

    posted: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/transitions"):
            if request.method == "GET":
                return httpx.Response(200, json={"transitions": [IN_WORK, DONE]})
            posted.append(json.loads(request.content))
            return httpx.Response(204)
        return httpx.Response(
            200, json={"key": "SUP-17", "fields": {"summary": "тема", **_status("done")}}
        )

    tracker = _tracker(handler, Configured())
    await tracker.close_issue("SUP-17", None)

    assert posted[0] == {"transition": {"id": "31"}}
    await tracker.aclose()


async def test_missing_configured_transition_is_permanent() -> None:
    """Заданный, но недоступный переход — постоянный отказ.

    Повторы его не найдут: рабочий процесс менять не нам.
    """

    class Configured(_Cloud):
        close_transition = "Выкачено"

    tracker = _tracker(_workflow(IN_WORK), Configured())

    with pytest.raises(PermanentTrackerError, match="Выкачено"):
        await tracker.close_issue("SUP-17", None)
    await tracker.aclose()


async def test_workflow_without_done_reports_clearly() -> None:
    """Процесс без пути в «готово» объясняет, что делать.

    Сообщение называет выход — указать переход на подключении, — иначе
    администратор видит «не найден переход» и не знает, где его задавать.
    """
    tracker = _tracker(_workflow(IN_WORK))

    with pytest.raises(PermanentTrackerError, match="укажите его на подключении"):
        await tracker.close_issue("SUP-17", None)
    await tracker.aclose()


# --- Прочие обращения -------------------------------------------------------------- #


async def test_issue_created_with_browse_url() -> None:
    """Адрес задачи собирается человеческий, а не ссылка на API.

    ``self`` из ответа ведёт в ``/rest/api/2/issue/10042`` — по нему сотрудник
    увидит JSON, а не задачу.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201, json={"id": "10042", "key": "SUP-17", "self": f"{BASE}/rest/api/2/issue/10042"}
        )

    tracker = _tracker(handler)
    issue = await tracker.create_issue(title="HD-42 Не печатает", body="текст")

    assert issue.external_id == "SUP-17"
    assert issue.url == f"{BASE}/browse/SUP-17"
    await tracker.aclose()


async def test_description_sent_as_plain_text() -> None:
    """Описание уходит текстом: используется API версии 2.

    Третья версия принимает только Atlassian Document Format — дерево JSON, в
    которое текст заявки пришлось бы переводить.
    """
    sent: list[dict[str, Any]] = []
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        sent.append(json.loads(request.content))
        return httpx.Response(201, json={"key": "SUP-1"})

    tracker = _tracker(handler)
    await tracker.create_issue(title="тема", body="простой текст")

    assert paths[0].startswith("/rest/api/2/")
    # Строка, а не дерево ADF: третья версия приняла бы только дерево.
    assert sent[0]["fields"]["description"] == "простой текст"
    await tracker.aclose()


async def test_search_limited_to_project() -> None:
    """Поиск ограничен проектом соединения.

    Ссылка ``HD-123`` могла попасть и в чужой проект, и связывать заявку с ним
    было бы неверно.
    """
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"issues": []})

    tracker = _tracker(handler)
    await tracker.find_issue("HD-42")

    assert "project" in seen[0]
    assert KEY in seen[0]
    await tracker.aclose()


async def test_check_reports_account() -> None:
    """Проверка соединения выясняет, кем нас видит Jira."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myself"):
            return httpx.Response(200, json={"accountId": "5b10bot", "displayName": "HelpDesk Bot"})
        return httpx.Response(200, json={"key": KEY})

    tracker = _tracker(handler)

    account = await tracker.check()

    assert account.account_id == "5b10bot"
    assert account.project == KEY
    await tracker.aclose()


@pytest.mark.parametrize("code", [401, 403, 404])
async def test_access_failures_are_permanent(code: int) -> None:
    """Отказ в доступе и отсутствие задачи повторять бессмысленно."""
    tracker = _tracker(lambda _: httpx.Response(code, json={}))

    with pytest.raises(PermanentTrackerError):
        await tracker.create_issue(title="a", body="b")
    await tracker.aclose()


@pytest.mark.parametrize("code", [429, 500, 503])
async def test_temporary_failures_are_retried(code: int) -> None:
    """Лимит частоты и отказ на стороне Jira повторимы."""
    tracker = _tracker(lambda _: httpx.Response(code, json={}))

    with pytest.raises(TrackerError) as failure:
        await tracker.create_issue(title="a", body="b")
    assert not isinstance(failure.value, PermanentTrackerError)
    await tracker.aclose()


async def test_network_failure_hides_the_address() -> None:
    """Сетевой отказ не выносит наружу адрес установки."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"соединение с {BASE} отклонено")

    tracker = _tracker(handler)

    with pytest.raises(TrackerError) as failure:
        await tracker.create_issue(title="a", body="b")
    assert "atlassian.net" not in str(failure.value)
    await tracker.aclose()
