"""Клиент GitHub и разбор его вебхуков (M12).

**Почему GitHub App, а не персональный токен.** Права приложения ограничены
выбранными репозиториями и выданы организацией, а не человеком: при увольнении
автора токена интеграция продолжает работать, а сам токен живёт час и не может
быть использован повторно, если утёк из журнала.

Схема доступа двухступенчатая: приватным ключом приложения подписывается JWT
(RS256, живёт минуты), этим JWT берётся токен установки (живёт час), и уже им
выполняются обращения к API. Токен установки кэшируется — брать новый на каждую
операцию значило бы удваивать число запросов и упираться в лимит частоты.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
import jwt
from loguru import logger

from app.domain import secrets as secrets_domain
from app.domain import trackers as domain
from app.domain.trackers import LinkKind, LinkState
from app.integrations.trackers.base import (
    InboundEvent,
    PermanentTrackerError,
    RemoteIssue,
    TrackerAccount,
    TrackerError,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.db.models import GitHubInstallation, TrackerConnection

# Заголовки вебхука GitHub.
SIGNATURE_HEADER = "X-Hub-Signature-256"
DELIVERY_HEADER = "X-GitHub-Delivery"
EVENT_HEADER = "X-GitHub-Event"
SIGNATURE_PREFIX = "sha256="

# Версия API фиксируется явно: без заголовка GitHub отдаёт «текущую», и смена
# умолчания на его стороне превратилась бы в наш сбой.
API_VERSION = "2022-11-28"

# JWT приложения. GitHub отвергает срок больше десяти минут; берём меньше — с
# запасом на расхождение часов, которое он тоже проверяет.
_APP_JWT_LIFETIME = 540
_CLOCK_SKEW = 60

# Токен установки живёт час. Обновляем заранее: операция, начатая за секунду до
# истечения, иначе получила бы 401 уже в полёте.
_TOKEN_REFRESH_MARGIN = 300


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Проверить подпись вебхука.

    GitHub подписывает тело целиком, без отметки времени, — поэтому защиты от
    повтора подпись не даёт, её обеспечивает журнал доставок.

    Сравнение через ``domain.secrets``: прямой ``compare_digest`` на строках
    падает от символов вне ASCII, а заголовок приходит снаружи (SEC-16).
    """
    if not header or not header.startswith(SIGNATURE_PREFIX):
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return secrets_domain.matches(f"{SIGNATURE_PREFIX}{expected}", header)


def _state_of(payload: dict[str, Any]) -> LinkState:
    """Определить состояние задачи по её представлению в событии.

    ``merged`` проверяется раньше ``closed``: влитый pull request закрыт тоже,
    но «влит» — это «сделано», а просто «закрыт» может означать отказ.
    """
    if payload.get("merged"):
        return LinkState.MERGED
    state = str(payload.get("state") or "")
    if state == "closed":
        return LinkState.CLOSED
    if state == "open":
        return LinkState.OPEN
    return LinkState.UNKNOWN


def parse_event(event: str, delivery_id: str, body: dict[str, Any]) -> InboundEvent:
    """Привести вебхук GitHub к общему виду.

    Разбор отделён от клиента намеренно: он чистый и проверяется словарём, без
    сети и без токенов.

    Неизвестное событие не ошибка: приложение подписано на несколько типов, и
    отказ на непонятном означал бы для GitHub неуспешную доставку и повтор.
    """
    issue = body.get("issue") or body.get("pull_request") or {}
    comment = body.get("comment") or {}
    sender = body.get("sender") or {}

    number = issue.get("number")
    kind = LinkKind.MERGE_REQUEST if "pull_request" in body else LinkKind.ISSUE

    # Автор — логин, а не числовой идентификатор: у приложения он выглядит как
    # «имя[bot]» и совпадает с тем, что мы выясняем при проверке соединения.
    author = comment.get("user") or sender
    title = issue.get("title")
    text = issue.get("body")

    return InboundEvent(
        delivery_id=delivery_id,
        event=event,
        external_id=str(number) if number is not None else None,
        kind=kind,
        state=_state_of(issue) if issue else None,
        title=title,
        url=issue.get("html_url"),
        comment=comment.get("body") if event == "issue_comment" else None,
        comment_id=str(comment["id"]) if comment.get("id") is not None else None,
        author_id=author.get("login"),
        author_name=author.get("login"),
        # Ссылки ищем и в заголовке, и в описании: «Closes HD-123» пишут
        # по-разному, а связь должна завестись в обоих случаях.
        ticket_ids=domain.find_ticket_ids(title, text),
    )


@dataclass
class _Token:
    """Кэшированный токен установки."""

    value: str
    expires_at: float


class GitHubTracker:
    """Обращения к API GitHub от имени установки приложения."""

    def __init__(
        self,
        connection: TrackerConnection,
        installation: GitHubInstallation,
        *,
        timeout: float,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._repo = connection.project
        self._installation = installation
        self._token: _Token | None = None
        self._client = client or httpx.AsyncClient(
            base_url=connection.base_url.rstrip("/"),
            timeout=timeout,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрыть клиент."""
        await self._client.aclose()

    # --- Доступ ---------------------------------------------------------- #

    def _app_jwt(self) -> str:
        """Подписать JWT приложения его приватным ключом."""
        now = int(time.time())
        try:
            return jwt.encode(
                {
                    # iat в прошлом: GitHub сверяет его со своими часами и
                    # отвергает токен, выпущенный «в будущем».
                    "iat": now - _CLOCK_SKEW,
                    "exp": now + _APP_JWT_LIFETIME,
                    "iss": self._installation.app_id,
                },
                self._installation.private_key,
                algorithm="RS256",
            )
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            # Испорченный ключ не починится повтором. Наружу уходит только тип:
            # текст исключения библиотеки цитирует само содержимое ключа.
            raise PermanentTrackerError(f"Приватный ключ не принят: {type(exc).__name__}") from None

    async def _access_token(self) -> str:
        """Получить токен установки, по возможности из кэша."""
        now = time.time()
        if self._token is not None and self._token.expires_at - _TOKEN_REFRESH_MARGIN > now:
            return self._token.value

        path = f"/app/installations/{self._installation.installation_id}/access_tokens"
        response = await self._request(
            "POST", path, headers={"Authorization": f"Bearer {self._app_jwt()}"}
        )
        document = self._document(response)
        token = document.get("token")
        if not isinstance(token, str):
            raise PermanentTrackerError("GitHub не вернул токен установки")

        self._token = _Token(value=token, expires_at=now + 3600)
        return token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Выполнить запрос, переведя отказ в наши исключения."""
        try:
            response = await self._client.request(
                method,
                path,
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": API_VERSION,
                    **(headers or {}),
                },
                json=json_body,
                params=params,
            )
        except httpx.HTTPError as exc:
            # Только тип: текст исключения содержит адрес, а в нём — путь с
            # идентификатором установки.
            raise TrackerError(f"GitHub недоступен: {type(exc).__name__}") from exc

        self._check(response)
        return response

    def _check(self, response: httpx.Response) -> None:
        """Разобрать код ответа.

        Различие между «повторим» и «не повторим» здесь и делается: 5xx и
        исчерпанный лимит частоты пройдут позже сами, а 404 и 422 не пройдут
        никогда.
        """
        code = response.status_code
        if code < httpx.codes.BAD_REQUEST:
            return

        if code in {httpx.codes.FORBIDDEN, httpx.codes.TOO_MANY_REQUESTS}:
            # Исчерпанный лимит частоты GitHub отдаёт как 403 с обнулённым
            # остатком — от отказа в доступе он отличается только заголовком.
            if response.headers.get("X-RateLimit-Remaining") == "0":
                raise TrackerError("Лимит обращений к GitHub исчерпан")
            raise PermanentTrackerError("GitHub отказал в доступе")

        if code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise TrackerError(f"GitHub ответил {code}")

        raise PermanentTrackerError(f"GitHub отверг запрос: {code}")

    @staticmethod
    def _document(response: httpx.Response) -> dict[str, Any]:
        """Разобрать тело ответа."""
        try:
            document = response.json()
        except ValueError as exc:
            raise TrackerError("GitHub вернул не JSON") from exc
        if not isinstance(document, dict):
            raise TrackerError("GitHub вернул неожиданный документ")
        return document

    async def _authorized(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Выполнить запрос от имени установки."""
        token = await self._access_token()
        response = await self._request(
            method,
            path,
            headers={"Authorization": f"Bearer {token}"},
            json_body=json_body,
            params=params,
        )
        return self._document(response)

    # --- Операции --------------------------------------------------------- #

    async def check(self) -> TrackerAccount:
        """Проверить доступ и выяснить, кем нас видит GitHub.

        Логин приложения (``имя[bot]``) сохраняется как идентификатор нашей
        учётной записи: по нему отбрасывается эхо собственных действий.
        """
        app = self._document(
            await self._request(
                "GET", "/app", headers={"Authorization": f"Bearer {self._app_jwt()}"}
            )
        )
        repository = await self._authorized("GET", f"/repos/{self._repo}")

        slug = str(app.get("slug") or "")
        login = f"{slug}[bot]" if slug else ""
        return TrackerAccount(
            account_id=login,
            login=login,
            project=str(repository.get("full_name") or self._repo),
        )

    async def find_issue(self, query: str) -> RemoteIssue | None:
        """Найти задачу по ссылке на заявку.

        Поиск ограничен репозиторием соединения: ссылка ``HD-123`` могла
        попасть и в чужой проект, и связывать заявку с ним было бы неверно.
        """
        document = await self._authorized(
            "GET",
            "/search/issues",
            params={"q": f'repo:{self._repo} in:title,body "{query}"', "per_page": "1"},
        )
        items = document.get("items") or []
        if not items:
            return None
        return self._issue(items[0])

    async def create_issue(self, *, title: str, body: str) -> RemoteIssue:
        """Завести задачу."""
        document = await self._authorized(
            "POST", f"/repos/{self._repo}/issues", json_body={"title": title, "body": body}
        )
        issue = self._issue(document)
        logger.info("GitHub: заведена задача {ref}", ref=f"{self._repo}#{issue.external_id}")
        return issue

    async def add_comment(self, external_id: str, body: str) -> str:
        """Добавить комментарий и вернуть его идентификатор."""
        document = await self._authorized(
            "POST",
            f"/repos/{self._repo}/issues/{external_id}/comments",
            json_body={"body": body},
        )
        comment_id = document.get("id")
        if comment_id is None:
            raise TrackerError("GitHub не вернул идентификатор комментария")
        return str(comment_id)

    async def close_issue(self, external_id: str, comment: str | None) -> RemoteIssue:
        """Закрыть задачу, при необходимости объяснив причину.

        Комментарий идёт первым: если закрытие не пройдёт, объяснение всё равно
        останется в задаче, а не потеряется вместе с операцией.
        """
        if comment:
            await self.add_comment(external_id, comment)

        document = await self._authorized(
            "PATCH",
            f"/repos/{self._repo}/issues/{external_id}",
            json_body={"state": "closed"},
        )
        return self._issue(document)

    @staticmethod
    def _issue(document: dict[str, Any]) -> RemoteIssue:
        """Привести задачу GitHub к нашему виду."""
        number = document.get("number")
        if number is None:
            raise TrackerError("GitHub вернул задачу без номера")
        return RemoteIssue(
            external_id=str(number),
            url=str(document.get("html_url") or ""),
            title=str(document.get("title") or ""),
            state=_state_of(document),
        )


def verify(secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
    """Проверить подлинность вебхука."""
    return verify_signature(secret, body, headers.get(SIGNATURE_HEADER))


def delivery_id(headers: Mapping[str, str]) -> str | None:
    """Взять идентификатор доставки."""
    return headers.get(DELIVERY_HEADER)


def parse(document: dict[str, Any], headers: Mapping[str, str]) -> InboundEvent:
    """Разобрать вебхук."""
    return parse_event(
        headers.get(EVENT_HEADER) or "unknown",
        headers.get(DELIVERY_HEADER) or "",
        document,
    )
