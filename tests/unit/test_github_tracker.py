"""Клиент GitHub и разбор его вебхуков (M12).

Разбор события — чистая функция над словарём: ни сети, ни токенов. Клиент
проверяется против поддельного транспорта httpx: интересует не то, как отвечает
GitHub, а то, как мы понимаем его ответы — и, главное, что считаем поводом для
повтора, а что нет.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.domain.trackers import LinkKind, LinkState, TrackerKind
from app.integrations.trackers.base import PermanentTrackerError, TrackerError
from app.integrations.trackers.github import GitHubTracker, parse_event, verify_signature

if TYPE_CHECKING:
    from collections.abc import Callable

SECRET = "webhook-secret-value"
REPO = "team/backend"


def _private_key() -> str:
    """Сгенерировать ключ приложения.

    Настоящий RSA, а не заглушка: подпись JWT — часть проверяемого пути, и
    подменять её значило бы не проверять ничего.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()


class _Connection:
    """Соединение в объёме, который нужен клиенту."""

    id = 1
    kind = TrackerKind.GITHUB
    base_url = "https://api.github.com"
    project = REPO


class _Installation:
    """Параметры установки приложения."""

    app_id = "12345"
    installation_id = "67890"
    private_key = _private_key()


def _tracker(handler: Callable[[httpx.Request], httpx.Response]) -> GitHubTracker:
    """Клиент поверх поддельного транспорта."""
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url=_Connection.base_url,
    )
    return GitHubTracker(
        _Connection(),  # type: ignore[arg-type]
        _Installation(),  # type: ignore[arg-type]
        timeout=5.0,
        client=client,
    )


def _routes(**responses: httpx.Response) -> Callable[[httpx.Request], httpx.Response]:
    """Собрать обработчик, отвечающий по ключевому слову в пути."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "access_tokens" in request.url.path:
            return httpx.Response(201, json={"token": "ghs_installation_token"})
        for marker, response in responses.items():
            if marker.replace("_", "/") in request.url.path or marker in request.url.path:
                return response
        return httpx.Response(404, json={"message": "Not Found"})

    return handler


# --- Подпись вебхука --------------------------------------------------------- #


def test_correct_signature_accepted() -> None:
    """Подпись, посчитанная тем же секретом, принимается."""
    import hashlib  # noqa: PLC0415
    import hmac  # noqa: PLC0415

    body = b'{"action": "opened"}'
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()

    assert verify_signature(SECRET, body, f"sha256={digest}")


def test_wrong_signature_rejected() -> None:
    """Подпись от другого секрета не принимается."""
    assert not verify_signature(SECRET, b"{}", "sha256=" + "0" * 64)


@pytest.mark.parametrize("header", [None, "", "sha1=abc", "abc", "sha256="])
def test_malformed_signature_rejected(header: str | None) -> None:
    """Испорченный или отсутствующий заголовок не проходит."""
    assert not verify_signature(SECRET, b"{}", header)


def test_non_ascii_signature_does_not_crash() -> None:
    """Кириллица в подписи даёт отказ, а не ошибку сервера (SEC-16)."""
    assert not verify_signature(SECRET, b"{}", "sha256=подделка")


def test_body_change_breaks_signature() -> None:
    """Изменённое тело подпись не проходит.

    Подпись считается по сырым байтам: пересобранный из JSON документ отличался
    бы пробелами, и проверка перестала бы что-либо значить.
    """
    import hashlib  # noqa: PLC0415
    import hmac  # noqa: PLC0415

    digest = hmac.new(SECRET.encode(), b'{"a": 1}', hashlib.sha256).hexdigest()
    assert not verify_signature(SECRET, b'{"a":1}', f"sha256={digest}")


# --- Разбор события ------------------------------------------------------------ #


def _issue_body(**overrides: Any) -> dict[str, Any]:
    """Тело вебхука о задаче."""
    return {
        "action": "closed",
        "issue": {
            "number": 17,
            "title": "HD-42 Не печатает принтер",
            "body": "Пришло из заявки HD-42",
            "state": "closed",
            "html_url": "https://github.com/team/backend/issues/17",
            **overrides,
        },
        "sender": {"login": "petrov"},
    }


def test_closed_issue_parsed() -> None:
    """Закрытая задача разбирается в событие с состоянием «закрыт»."""
    event = parse_event("issues", "d-1", _issue_body())

    assert event.external_id == "17"
    assert event.state is LinkState.CLOSED
    assert event.kind is LinkKind.ISSUE
    assert event.author_id == "petrov"


def test_reference_found_in_issue() -> None:
    """Ссылка на заявку находится и в заголовке, и в описании."""
    assert parse_event("issues", "d-2", _issue_body()).ticket_ids == [42]


def test_comment_parsed() -> None:
    """Комментарий разбирается вместе с его идентификатором.

    Идентификатор нужен против петли: по нему отбрасывается вебхук о нашем же
    комментарии.
    """
    body = _issue_body()
    body["comment"] = {"id": 9911, "body": "Воспроизвёл", "user": {"login": "sidorov"}}

    event = parse_event("issue_comment", "d-3", body)

    assert event.comment == "Воспроизвёл"
    assert event.comment_id == "9911"
    # Автор берётся у комментария, а не у отправителя события.
    assert event.author_id == "sidorov"


def test_comment_ignored_for_other_events() -> None:
    """Поле комментария у события не про комментарий не читается.

    GitHub кладёт его и в другие документы, и без проверки типа события
    редактирование задачи завело бы в заявке чужой текст.
    """
    body = _issue_body()
    body["comment"] = {"id": 1, "body": "старый текст", "user": {"login": "x"}}

    assert parse_event("issues", "d-4", body).comment is None


def test_merged_pull_request_recognised() -> None:
    """Влитый pull request отличается от просто закрытого.

    Закрытый может означать отказ, влитый — «сделано»: путать их значит
    закрывать заявки, работа по которым не выполнена.
    """
    body = {
        "action": "closed",
        "pull_request": {
            "number": 5,
            "title": "Чиню HD-42",
            "state": "closed",
            "merged": True,
            "html_url": "https://github.com/team/backend/pull/5",
        },
        "sender": {"login": "petrov"},
    }

    event = parse_event("pull_request", "d-5", body)

    assert event.state is LinkState.MERGED
    assert event.kind is LinkKind.MERGE_REQUEST


def test_unknown_event_does_not_crash() -> None:
    """Незнакомое событие разбирается в «ничего про задачу».

    Отказ означал бы для GitHub неуспешную доставку и повтор — бесконечный,
    потому что разобрать это событие мы не сможем никогда.
    """
    event = parse_event("push", "d-6", {"ref": "refs/heads/main"})

    assert event.external_id is None
    assert event.state is None


# --- Обращения к API ------------------------------------------------------------- #


async def test_issue_created_and_parsed() -> None:
    """Созданная задача разбирается в наш вид."""
    created = httpx.Response(
        201,
        json={
            "number": 17,
            "title": "HD-42 Не печатает",
            "html_url": "https://github.com/team/backend/issues/17",
            "state": "open",
        },
    )
    tracker = _tracker(_routes(issues=created))

    issue = await tracker.create_issue(title="HD-42 Не печатает", body="текст")

    assert issue.external_id == "17"
    assert issue.state is LinkState.OPEN
    await tracker.aclose()


async def test_installation_token_is_reused() -> None:
    """Токен установки берётся один раз на клиент.

    Он живёт час; новый на каждую операцию — лишний запрос и лишний шаг к
    исчерпанию лимита частоты.
    """
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if "access_tokens" in request.url.path:
            return httpx.Response(201, json={"token": "ghs_x"})
        return httpx.Response(201, json={"number": 1, "html_url": "u", "state": "open"})

    tracker = _tracker(handler)
    await tracker.create_issue(title="a", body="b")
    await tracker.create_issue(title="c", body="d")

    assert len([path for path in calls if "access_tokens" in path]) == 1
    await tracker.aclose()


async def test_missing_issue_is_not_retried() -> None:
    """Удалённая задача — постоянный отказ: повторы её не воскресят."""
    tracker = _tracker(_routes())

    with pytest.raises(PermanentTrackerError):
        await tracker.add_comment("404", "текст")
    await tracker.aclose()


async def test_server_error_is_retried() -> None:
    """Отказ на стороне GitHub повторим: он, как правило, временный."""
    tracker = _tracker(_routes(issues=httpx.Response(503, json={})))

    with pytest.raises(TrackerError) as failure:
        await tracker.create_issue(title="a", body="b")
    assert not isinstance(failure.value, PermanentTrackerError)
    await tracker.aclose()


async def test_rate_limit_is_retried() -> None:
    """Исчерпанный лимит частоты повторим, а отказ в доступе — нет.

    GitHub отдаёт их одним кодом 403 и различает только заголовком: без
    проверки интеграция либо долбилась бы в закрытый проект, либо сдавалась на
    временном ограничении.
    """
    limited = httpx.Response(403, json={}, headers={"X-RateLimit-Remaining": "0"})
    tracker = _tracker(_routes(issues=limited))

    with pytest.raises(TrackerError) as failure:
        await tracker.create_issue(title="a", body="b")
    assert not isinstance(failure.value, PermanentTrackerError)
    await tracker.aclose()


async def test_forbidden_is_permanent() -> None:
    """Отказ в доступе повторять бессмысленно."""
    tracker = _tracker(_routes(issues=httpx.Response(403, json={})))

    with pytest.raises(PermanentTrackerError):
        await tracker.create_issue(title="a", body="b")
    await tracker.aclose()


async def test_network_failure_hides_the_address() -> None:
    """Сетевой отказ не выносит наружу адрес с идентификатором установки."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("соединение с api.github.com/app/installations/67890 отклонено")

    tracker = _tracker(handler)

    with pytest.raises(TrackerError) as failure:
        await tracker.create_issue(title="a", body="b")
    assert "67890" not in str(failure.value)
    await tracker.aclose()


async def test_search_finds_existing_issue() -> None:
    """Поиск по ссылке на заявку возвращает задачу.

    Последний рубеж идемпотентности: без него повтор операции завёл бы вторую
    задачу об одном и том же.
    """
    found = httpx.Response(
        200,
        json={"items": [{"number": 3, "title": "HD-42 Чиню", "html_url": "u", "state": "open"}]},
    )
    tracker = _tracker(_routes(search=found))

    issue = await tracker.find_issue("HD-42")

    assert issue is not None
    assert issue.external_id == "3"
    await tracker.aclose()


async def test_search_without_results_returns_none() -> None:
    """Пустой поиск — не ошибка: задачи ещё нет, и её надо создать."""
    tracker = _tracker(_routes(search=httpx.Response(200, json={"items": []})))

    assert await tracker.find_issue("HD-42") is None
    await tracker.aclose()


async def test_check_reports_bot_login() -> None:
    """Проверка соединения выясняет, кем нас видит GitHub.

    Логин приложения сохраняется как идентификатор нашей учётной записи: по
    нему отбрасывается эхо собственных действий.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if "access_tokens" in request.url.path:
            return httpx.Response(201, json={"token": "ghs_x"})
        if request.url.path == "/app":
            return httpx.Response(200, json={"slug": "helpdesk-tracker"})
        return httpx.Response(200, json={"full_name": REPO})

    tracker = _tracker(handler)

    account = await tracker.check()

    assert account.account_id == "helpdesk-tracker[bot]"
    assert account.project == REPO
    await tracker.aclose()


async def test_broken_private_key_is_permanent() -> None:
    """Испорченный приватный ключ — постоянный отказ."""

    class Broken(_Installation):
        private_key = "это не ключ"

    client = httpx.AsyncClient(transport=httpx.MockTransport(_routes()))
    tracker = GitHubTracker(
        _Connection(),  # type: ignore[arg-type]
        Broken(),  # type: ignore[arg-type]
        timeout=5.0,
        client=client,
    )

    with pytest.raises(PermanentTrackerError):
        await tracker.create_issue(title="a", body="b")
    await tracker.aclose()
