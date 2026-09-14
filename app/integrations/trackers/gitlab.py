"""Клиент GitLab и разбор его вебхуков (M12).

**Токен проекта, а не персональный.** Персональный принадлежит человеку и
уходит вместе с ним; токен проекта принадлежит проекту, и права у него
ограничиваются при выпуске.

**Подлинность вебхука проверяется иначе, чем у GitHub.** GitLab не подписывает
тело, а присылает сам секрет в заголовке ``X-Gitlab-Token``. Отсюда два
следствия: секрет виден любому, кто видит запрос (значит, только TLS), и
подмена тела при известном секрете ничем не ограничена. Ни того, ни другого мы
изменить не можем — так устроен GitLab.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx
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

    from app.db.models import GitLabProject, TrackerConnection

# Заголовки вебхука GitLab.
TOKEN_HEADER = "X-Gitlab-Token"  # noqa: S105 — имя заголовка, а не значение
DELIVERY_HEADER = "X-Gitlab-Event-UUID"
EVENT_HEADER = "X-Gitlab-Event"

# Виды события, которые нас касаются. Остальные приходят и отбрасываются.
ISSUE_KINDS = frozenset({"issue", "work_item"})


def verify_token(secret: str, header: str | None) -> bool:
    """Сверить общий секрет вебхука.

    Сравнение через ``domain.secrets``: прямой ``compare_digest`` на строках
    падает от символов вне ASCII, а заголовок приходит снаружи (SEC-16).
    """
    return secrets_domain.matches(secret, header or "")


def _state_of(attributes: dict[str, Any]) -> LinkState:
    """Определить состояние задачи по её представлению в событии.

    ``merged`` проверяется первым: влитый merge request закрыт тоже, но «влит»
    означает «сделано», а просто «закрыт» — скорее отказ.
    """
    state = str(attributes.get("state") or "")
    if state == "merged":
        return LinkState.MERGED
    if state in {"closed", "locked"}:
        return LinkState.CLOSED
    if state in {"opened", "reopened"}:
        return LinkState.OPEN
    return LinkState.UNKNOWN


def _noteworthy(body: dict[str, Any]) -> tuple[dict[str, Any], LinkKind]:
    """Достать объект, к которому относится комментарий.

    GitLab кладёт комментируемое в отдельное поле рядом с самим комментарием:
    ``issue`` у задачи, ``merge_request`` у запроса на слияние.
    """
    if "merge_request" in body:
        return body["merge_request"] or {}, LinkKind.MERGE_REQUEST
    return body.get("issue") or {}, LinkKind.ISSUE


def parse_event(event: str, delivery_id: str, body: dict[str, Any]) -> InboundEvent:
    """Привести вебхук GitLab к общему виду.

    Разбор чистый: проверяется словарём, без сети и без токенов. Незнакомое
    событие не ошибка — отказ означал бы для GitLab неуспешную доставку и
    повтор того, что мы никогда не разберём.
    """
    kind_name = str(body.get("object_kind") or "")
    attributes: dict[str, Any] = body.get("object_attributes") or {}
    user: dict[str, Any] = body.get("user") or {}

    if kind_name == "note":
        target, link_kind = _noteworthy(body)
        number = target.get("iid")
        return InboundEvent(
            delivery_id=delivery_id,
            event=event,
            external_id=str(number) if number is not None else None,
            kind=link_kind,
            # Состояние из комментария не берём: GitLab присылает его снимок, а
            # событие — про текст, а не про переход.
            state=None,
            title=target.get("title"),
            url=attributes.get("url"),
            comment=attributes.get("note"),
            comment_id=str(attributes["id"]) if attributes.get("id") is not None else None,
            author_id=user.get("username"),
            author_name=user.get("name") or user.get("username"),
            ticket_ids=domain.find_ticket_ids(target.get("title"), target.get("description")),
        )

    if kind_name in ISSUE_KINDS or kind_name == "merge_request":
        number = attributes.get("iid")
        link_kind = LinkKind.MERGE_REQUEST if kind_name == "merge_request" else LinkKind.ISSUE
        return InboundEvent(
            delivery_id=delivery_id,
            event=event,
            external_id=str(number) if number is not None else None,
            kind=link_kind,
            state=_state_of(attributes),
            title=attributes.get("title"),
            url=attributes.get("url"),
            author_id=user.get("username"),
            author_name=user.get("name") or user.get("username"),
            ticket_ids=domain.find_ticket_ids(
                attributes.get("title"), attributes.get("description")
            ),
        )

    return InboundEvent(delivery_id=delivery_id, event=event)


class GitLabTracker:
    """Обращения к API GitLab от имени токена проекта."""

    def __init__(
        self,
        connection: TrackerConnection,
        project: GitLabProject,
        *,
        timeout: float,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        # Путь проекта уходит в адрес и потому кодируется: «group/project»
        # обязан стать «group%2Fproject», иначе GitLab увидит два сегмента.
        self._project = quote(connection.project, safe="")
        self._raw_project = connection.project
        self._token = project.token
        self._client = client or httpx.AsyncClient(
            base_url=connection.base_url.rstrip("/"),
            timeout=timeout,
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрыть клиент."""
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> Any:
        """Выполнить запрос, переведя отказ в наши исключения."""
        try:
            response = await self._client.request(
                method,
                path,
                headers={"PRIVATE-TOKEN": self._token},
                json=json_body,
                params=params,
            )
        except httpx.HTTPError as exc:
            # Только тип: текст исключения содержит адрес, а вместе с ним путь
            # проекта и параметры запроса.
            raise TrackerError(f"GitLab недоступен: {type(exc).__name__}") from exc

        self._check(response)
        try:
            return response.json()
        except ValueError as exc:
            raise TrackerError("GitLab вернул не JSON") from exc

    def _check(self, response: httpx.Response) -> None:
        """Разобрать код ответа.

        Различие между «повторим» и «не повторим»: 5xx и исчерпанный лимит
        частоты пройдут позже сами, а 401, 403 и 404 не пройдут никогда.
        """
        code = response.status_code
        if code < httpx.codes.BAD_REQUEST:
            return

        if code == httpx.codes.TOO_MANY_REQUESTS:
            raise TrackerError("Лимит обращений к GitLab исчерпан")
        if code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise TrackerError(f"GitLab ответил {code}")
        if code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            raise PermanentTrackerError("GitLab отказал в доступе: проверьте токен и его права")
        raise PermanentTrackerError(f"GitLab отверг запрос: {code}")

    async def check(self) -> TrackerAccount:
        """Проверить доступ и выяснить, кем нас видит GitLab.

        Имя учётной записи токена сохраняется: по нему отбрасывается эхо
        собственных действий. У токена проекта это бот вида
        ``project_<id>_bot``.
        """
        account = await self._request("GET", "/api/v4/user")
        project = await self._request("GET", f"/api/v4/projects/{self._project}")

        if not isinstance(account, dict) or not isinstance(project, dict):
            raise TrackerError("GitLab вернул неожиданный документ")

        username = str(account.get("username") or "")
        return TrackerAccount(
            account_id=username,
            login=username,
            project=str(project.get("path_with_namespace") or self._raw_project),
        )

    async def find_issue(self, query: str) -> RemoteIssue | None:
        """Найти задачу по ссылке на заявку.

        Поиск ограничен проектом соединения: ссылка ``HD-123`` могла попасть и
        в чужой проект, и связывать заявку с ним было бы неверно.
        """
        found = await self._request(
            "GET",
            f"/api/v4/projects/{self._project}/issues",
            params={"search": query, "in": "title,description", "per_page": "1"},
        )
        if not isinstance(found, list) or not found:
            return None
        return self._issue(found[0])

    async def create_issue(self, *, title: str, body: str) -> RemoteIssue:
        """Завести задачу."""
        document = await self._request(
            "POST",
            f"/api/v4/projects/{self._project}/issues",
            json_body={"title": title, "description": body},
        )
        issue = self._issue(document)
        logger.info("GitLab: заведена задача {ref}", ref=f"{self._raw_project}#{issue.external_id}")
        return issue

    async def add_comment(self, external_id: str, body: str) -> str:
        """Добавить комментарий и вернуть его идентификатор."""
        document = await self._request(
            "POST",
            f"/api/v4/projects/{self._project}/issues/{external_id}/notes",
            json_body={"body": body},
        )
        if not isinstance(document, dict) or document.get("id") is None:
            raise TrackerError("GitLab не вернул идентификатор комментария")
        return str(document["id"])

    async def close_issue(self, external_id: str, comment: str | None) -> RemoteIssue:
        """Закрыть задачу, при необходимости объяснив причину.

        Комментарий идёт первым: если закрытие не пройдёт, объяснение всё равно
        останется в задаче, а не потеряется вместе с операцией.
        """
        if comment:
            await self.add_comment(external_id, comment)

        document = await self._request(
            "PUT",
            f"/api/v4/projects/{self._project}/issues/{external_id}",
            json_body={"state_event": "close"},
        )
        return self._issue(document)

    @staticmethod
    def _issue(document: Any) -> RemoteIssue:
        """Привести задачу GitLab к нашему виду."""
        if not isinstance(document, dict) or document.get("iid") is None:
            raise TrackerError("GitLab вернул задачу без номера")
        return RemoteIssue(
            external_id=str(document["iid"]),
            url=str(document.get("web_url") or ""),
            title=str(document.get("title") or ""),
            state=_state_of(document),
        )


def verify(secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
    """Проверить подлинность вебхука.

    Тело не участвует: GitLab его не подписывает.
    """
    return verify_token(secret, headers.get(TOKEN_HEADER))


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
