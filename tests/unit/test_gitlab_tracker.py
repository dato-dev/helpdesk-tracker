"""Клиент GitLab и разбор его вебхуков (M12).

Отличия от GitHub, ради которых этот файл существует отдельно: подлинность
подтверждается не подписью, а самим секретом в заголовке; путь проекта уходит в
адрес и потому кодируется; состояния задач называются по-своему.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest

from app.domain.trackers import LinkKind, LinkState, TrackerKind
from app.integrations.trackers import inbound
from app.integrations.trackers.base import PermanentTrackerError, TrackerError
from app.integrations.trackers.gitlab import GitLabTracker, parse_event, verify_token

if TYPE_CHECKING:
    from collections.abc import Callable

SECRET = "gitlab-webhook-token-2026"
PROJECT = "team/backend"


class _Connection:
    """Соединение в объёме, который нужен клиенту."""

    id = 1
    kind = TrackerKind.GITLAB
    base_url = "https://gitlab.example.com"
    project = PROJECT


class _Project:
    """Токен проекта."""

    token = "glpat-fake-token"


def _tracker(handler: Callable[[httpx.Request], httpx.Response]) -> GitLabTracker:
    """Клиент поверх поддельного транспорта."""
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url=_Connection.base_url
    )
    return GitLabTracker(
        _Connection(),  # type: ignore[arg-type]
        _Project(),  # type: ignore[arg-type]
        timeout=5.0,
        client=client,
    )


# --- Подлинность вебхука ------------------------------------------------------ #


def test_matching_token_accepted() -> None:
    """Совпадающий секрет принимается."""
    assert verify_token(SECRET, SECRET)


@pytest.mark.parametrize("header", [None, "", "другой-секрет", "подделка"])
def test_wrong_token_rejected(header: str | None) -> None:
    """Чужой, пустой или отсутствующий секрет не проходит.

    Кириллица в заголовке даёт отказ, а не ошибку сервера (SEC-16).
    """
    assert not verify_token(SECRET, header)


def test_body_is_not_signed() -> None:
    """Тело в проверке не участвует — GitLab его не подписывает.

    Следствие: при известном секрете подменить тело ничем не мешает. Изменить
    это мы не можем, но помнить обязаны — отсюда требование TLS.
    """
    headers = {"X-Gitlab-Token": SECRET}
    assert inbound.verify(TrackerKind.GITLAB, SECRET, b'{"a":1}', headers)
    assert inbound.verify(TrackerKind.GITLAB, SECRET, b"", headers)


def test_delivery_id_taken_from_own_header() -> None:
    """Идентификатор доставки берётся из заголовка GitLab, а не GitHub."""
    headers = {"X-Gitlab-Event-UUID": "u-1", "X-GitHub-Delivery": "чужой"}
    assert inbound.delivery_id(TrackerKind.GITLAB, headers) == "u-1"


# --- Разбор события ------------------------------------------------------------ #


def _issue_event(**overrides: Any) -> dict[str, Any]:
    """Событие о задаче."""
    return {
        "object_kind": "issue",
        "user": {"username": "petrov", "name": "Пётр Петров"},
        "object_attributes": {
            "iid": 17,
            "title": "HD-42 Не печатает принтер",
            "description": "Пришло из заявки HD-42",
            "state": "closed",
            "url": "https://gitlab.example.com/team/backend/-/issues/17",
            **overrides,
        },
    }


def test_closed_issue_parsed() -> None:
    """Закрытая задача разбирается в событие с состоянием «закрыт»."""
    event = parse_event("Issue Hook", "u-1", _issue_event())

    assert event.external_id == "17"
    assert event.state is LinkState.CLOSED
    assert event.kind is LinkKind.ISSUE
    assert event.author_id == "petrov"
    assert event.author_name == "Пётр Петров"


def test_reopened_issue_is_open() -> None:
    """Переоткрытая задача — открытая.

    GitLab называет это состояние ``reopened``; спутать его с закрытым значило
    бы не вернуть заявку в работу.
    """
    assert parse_event("Issue Hook", "u-2", _issue_event(state="reopened")).state is LinkState.OPEN


def test_reference_found_in_issue() -> None:
    """Ссылка на заявку находится в заголовке и описании."""
    assert parse_event("Issue Hook", "u-3", _issue_event()).ticket_ids == [42]


def test_merged_request_recognised() -> None:
    """Влитый merge request отличается от просто закрытого."""
    body = {
        "object_kind": "merge_request",
        "user": {"username": "petrov"},
        "object_attributes": {
            "iid": 5,
            "title": "Чиню HD-42",
            "state": "merged",
            "url": "https://gitlab.example.com/team/backend/-/merge_requests/5",
        },
    }

    event = parse_event("Merge Request Hook", "u-4", body)

    assert event.state is LinkState.MERGED
    assert event.kind is LinkKind.MERGE_REQUEST


def test_note_on_issue_parsed() -> None:
    """Комментарий разбирается вместе с задачей, к которой он оставлен.

    GitLab кладёт комментируемое отдельным полем, а номер задачи — в нём, а не
    в ``object_attributes``.
    """
    body = {
        "object_kind": "note",
        "user": {"username": "sidorov", "name": "Иван Сидоров"},
        "object_attributes": {
            "id": 9911,
            "note": "Воспроизвёл на стенде",
            "url": "https://gitlab.example.com/team/backend/-/issues/17#note_9911",
        },
        "issue": {"iid": 17, "title": "HD-42 Не печатает", "description": "из заявки"},
    }

    event = parse_event("Note Hook", "u-5", body)

    assert event.external_id == "17"
    assert event.comment == "Воспроизвёл на стенде"
    assert event.comment_id == "9911"
    assert event.kind is LinkKind.ISSUE
    # Состояние из комментария не берётся: событие про текст, а не про переход.
    assert event.state is None


def test_note_on_merge_request_parsed() -> None:
    """Комментарий к merge request опознаётся как относящийся к нему."""
    body = {
        "object_kind": "note",
        "user": {"username": "sidorov"},
        "object_attributes": {"id": 3, "note": "готово"},
        "merge_request": {"iid": 8, "title": "HD-1 Чиню"},
    }

    event = parse_event("Note Hook", "u-6", body)

    assert event.external_id == "8"
    assert event.kind is LinkKind.MERGE_REQUEST


def test_unknown_event_does_not_crash() -> None:
    """Незнакомое событие разбирается в «ничего про задачу»."""
    event = parse_event("Push Hook", "u-7", {"object_kind": "push", "ref": "refs/heads/main"})

    assert event.external_id is None
    assert event.state is None


# --- Обращения к API ------------------------------------------------------------- #


def _json(**routes: httpx.Response) -> Callable[[httpx.Request], httpx.Response]:
    """Обработчик, отвечающий по ключевому слову в пути."""

    def handler(request: httpx.Request) -> httpx.Response:
        for marker, response in routes.items():
            if marker in request.url.path:
                return response
        return httpx.Response(404, json={"message": "404 Not found"})

    return handler


async def test_project_path_is_encoded() -> None:
    """Путь проекта кодируется: иначе GitLab увидит два сегмента адреса.

    Проверяется ``raw_path`` — то, что уходит на провод. ``path`` отдаёт
    декодированное значение, и по нему подмена кодирования была бы не видна.
    """
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        return httpx.Response(201, json={"iid": 1, "web_url": "u", "title": "t", "state": "opened"})

    tracker = _tracker(handler)
    await tracker.create_issue(title="a", body="b")

    assert "/api/v4/projects/team%2Fbackend/issues" in seen[0]
    await tracker.aclose()


async def test_issue_created_and_parsed() -> None:
    """Созданная задача разбирается в наш вид.

    Номер берётся из ``iid`` — номера внутри проекта, а не из ``id``, который
    сквозной по всей установке GitLab.
    """
    created = httpx.Response(
        201,
        json={
            "id": 90210,
            "iid": 17,
            "title": "HD-42 Не печатает",
            "web_url": "https://gitlab.example.com/team/backend/-/issues/17",
            "state": "opened",
        },
    )
    tracker = _tracker(_json(issues=created))

    issue = await tracker.create_issue(title="HD-42 Не печатает", body="текст")

    assert issue.external_id == "17"
    assert issue.state is LinkState.OPEN
    await tracker.aclose()


async def test_search_finds_existing_issue() -> None:
    """Поиск по ссылке возвращает задачу — последний рубеж идемпотентности."""
    found = httpx.Response(
        200, json=[{"iid": 3, "title": "HD-42", "web_url": "u", "state": "opened"}]
    )
    tracker = _tracker(_json(issues=found))

    issue = await tracker.find_issue("HD-42")

    assert issue is not None
    assert issue.external_id == "3"
    await tracker.aclose()


async def test_search_without_results_returns_none() -> None:
    """Пустой поиск — не ошибка: задачи ещё нет, и её надо создать."""
    tracker = _tracker(_json(issues=httpx.Response(200, json=[])))

    assert await tracker.find_issue("HD-42") is None
    await tracker.aclose()


async def test_check_reports_token_owner() -> None:
    """Проверка соединения выясняет, кем нас видит GitLab.

    У токена проекта это бот вида ``project_<id>_bot``; его имя нужно, чтобы
    отбрасывать эхо собственных действий.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/user"):
            return httpx.Response(200, json={"username": "project_42_bot"})
        return httpx.Response(200, json={"path_with_namespace": PROJECT})

    tracker = _tracker(handler)

    account = await tracker.check()

    assert account.account_id == "project_42_bot"
    assert account.project == PROJECT
    await tracker.aclose()


@pytest.mark.parametrize("code", [401, 403, 404])
async def test_access_failures_are_permanent(code: int) -> None:
    """Отказ в доступе и отсутствие задачи повторять бессмысленно."""
    tracker = _tracker(_json(issues=httpx.Response(code, json={})))

    with pytest.raises(PermanentTrackerError):
        await tracker.create_issue(title="a", body="b")
    await tracker.aclose()


@pytest.mark.parametrize("code", [429, 500, 502, 503])
async def test_temporary_failures_are_retried(code: int) -> None:
    """Лимит частоты и отказ на стороне GitLab повторимы."""
    tracker = _tracker(_json(issues=httpx.Response(code, json={})))

    with pytest.raises(TrackerError) as failure:
        await tracker.create_issue(title="a", body="b")
    assert not isinstance(failure.value, PermanentTrackerError)
    await tracker.aclose()


async def test_network_failure_hides_the_address() -> None:
    """Сетевой отказ не выносит наружу адрес с путём проекта."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("соединение с gitlab.example.com/team%2Fbackend отклонено")

    tracker = _tracker(handler)

    with pytest.raises(TrackerError) as failure:
        await tracker.create_issue(title="a", body="b")
    assert "backend" not in str(failure.value)
    await tracker.aclose()


async def test_token_travels_in_private_header() -> None:
    """Токен предъявляется заголовком ``PRIVATE-TOKEN``."""
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("PRIVATE-TOKEN"))
        return httpx.Response(200, json=[])

    tracker = _tracker(handler)
    await tracker.find_issue("HD-1")

    assert seen == [_Project.token]
    await tracker.aclose()
