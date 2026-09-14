"""Клиент Jira и разбор её вебхуков (M12).

**API версии 2, а не 3.** Третья версия принимает описание только в формате
Atlassian Document Format — дереве JSON вместо текста. Вторая принимает
обычный текст и поддерживается и облаком, и Data Center, поэтому переносить
описание заявки в неё можно как есть.

**Аутентификация зависит от установки.** Облако принимает Basic из адреса
почты и API-токена; Data Center — тот же токен как Bearer. Различает их
заполненный адрес почты, а не отдельная настройка: две настройки, означающие
одно, рассогласуются.

**У Jira нет действия «закрыть».** Есть переходы рабочего процесса со своими
идентификаторами в каждом проекте. Поэтому закрытие — это выбор перехода:
заданного на соединении либо найденного по категории целевого статуса.
"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any

import httpx
from loguru import logger

from app.domain import trackers as domain
from app.domain.trackers import LinkKind, LinkState
from app.integrations.trackers.base import (
    InboundEvent,
    PermanentTrackerError,
    RemoteIssue,
    TrackerAccount,
    TrackerError,
)
from app.integrations.trackers.github import verify_signature

if TYPE_CHECKING:
    from collections.abc import Mapping

    from app.db.models import JiraProject, TrackerConnection

# Заголовки вебхука Jira. Подпись — та же схема, что у GitHub, только имя
# заголовка без «-256»: обе следуют WebSub.
SIGNATURE_HEADER = "X-Hub-Signature"
# Не меняется между повторами доставки — ровно то, что нужно журналу.
DELIVERY_HEADER = "X-Atlassian-Webhook-Identifier"
EVENT_FIELD = "webhookEvent"

# Категория статуса — единственный признак «сделано», не зависящий от рабочего
# процесса проекта. Сами статусы называют как угодно.
DONE_CATEGORY = "done"


def _state_of(fields: dict[str, Any]) -> LinkState:
    """Определить состояние задачи по категории её статуса.

    По названию статуса судить нельзя: в каждом проекте свой рабочий процесс, и
    «Готово» там может называться «Выкачено», «Принято» или «Закрыто клиентом».
    Категория же одна на всю установку.
    """
    status = fields.get("status") or {}
    category = (status.get("statusCategory") or {}).get("key")
    if category == DONE_CATEGORY:
        return LinkState.CLOSED
    if category in {"new", "indeterminate"}:
        return LinkState.OPEN
    return LinkState.UNKNOWN


def parse_event(event: str, delivery_id: str, body: dict[str, Any]) -> InboundEvent:
    """Привести вебхук Jira к общему виду.

    Незнакомое событие не ошибка: Jira шлёт их десятками видов, и отказ означал
    бы для неё неуспешную доставку и повтор того, что мы никогда не разберём.
    """
    issue: dict[str, Any] = body.get("issue") or {}
    fields: dict[str, Any] = issue.get("fields") or {}
    comment: dict[str, Any] = body.get("comment") or {}
    actor: dict[str, Any] = comment.get("author") or body.get("user") or {}

    key = issue.get("key")
    kind_name = str(body.get(EVENT_FIELD) or event)

    # Автор — идентификатор учётной записи: в облаке имя показывается не всем,
    # а accountId стабилен. В Data Center его нет, там остаётся имя.
    author = actor.get("accountId") or actor.get("name") or actor.get("key")

    return InboundEvent(
        delivery_id=delivery_id,
        event=kind_name,
        # Ключ задачи и есть её внешний идентификатор: он в адресе, в поиске и
        # в разговоре. Числовой id знает только API.
        external_id=str(key) if key else None,
        kind=LinkKind.ISSUE,
        state=_state_of(fields) if fields else None,
        title=fields.get("summary"),
        url=issue.get("self"),
        comment=comment.get("body") if comment else None,
        comment_id=str(comment["id"]) if comment.get("id") is not None else None,
        author_id=str(author) if author else None,
        author_name=actor.get("displayName") or actor.get("name"),
        ticket_ids=domain.find_ticket_ids(fields.get("summary"), fields.get("description")),
    )


class JiraTracker:
    """Обращения к API Jira."""

    def __init__(
        self,
        connection: TrackerConnection,
        project: JiraProject,
        *,
        timeout: float,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._key = connection.project
        self._base = connection.base_url.rstrip("/")
        self._close_transition = project.close_transition
        self._client = client or httpx.AsyncClient(
            base_url=self._base, timeout=timeout, follow_redirects=False
        )
        self._auth = self._authorization(project)

    @staticmethod
    def _authorization(project: JiraProject) -> str:
        """Собрать заголовок аутентификации.

        Адрес почты заполнен — облако, Basic из него и токена. Пусто — Data
        Center, токен предъявляется как Bearer.
        """
        if not project.email:
            return f"Bearer {project.token}"
        pair = f"{project.email}:{project.token}".encode()
        return f"Basic {base64.b64encode(pair).decode()}"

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
                headers={"Authorization": self._auth, "Accept": "application/json"},
                json=json_body,
                params=params,
            )
        except httpx.HTTPError as exc:
            # Только тип: текст исключения содержит адрес установки.
            raise TrackerError(f"Jira недоступна: {type(exc).__name__}") from exc

        self._check(response)
        if response.status_code == httpx.codes.NO_CONTENT or not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise TrackerError("Jira вернула не JSON") from exc

    def _check(self, response: httpx.Response) -> None:
        """Разобрать код ответа."""
        code = response.status_code
        if code < httpx.codes.BAD_REQUEST:
            return

        if code == httpx.codes.TOO_MANY_REQUESTS:
            raise TrackerError("Лимит обращений к Jira исчерпан")
        if code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise TrackerError(f"Jira ответила {code}")
        if code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            raise PermanentTrackerError("Jira отказала в доступе: проверьте токен и права")
        raise PermanentTrackerError(f"Jira отвергла запрос: {code}")

    async def check(self) -> TrackerAccount:
        """Проверить доступ и выяснить, кем нас видит Jira."""
        account = await self._request("GET", "/rest/api/2/myself")
        project = await self._request("GET", f"/rest/api/2/project/{self._key}")

        if not isinstance(account, dict) or not isinstance(project, dict):
            raise TrackerError("Jira вернула неожиданный документ")

        # accountId в облаке, name в Data Center: по нему отбрасывается эхо.
        identifier = account.get("accountId") or account.get("name") or ""
        return TrackerAccount(
            account_id=str(identifier),
            login=str(account.get("displayName") or identifier),
            project=str(project.get("key") or self._key),
        )

    async def find_issue(self, query: str) -> RemoteIssue | None:
        """Найти задачу по ссылке на заявку.

        Поиск ограничен проектом соединения и идёт по JQL: ссылка ``HD-123``
        могла попасть и в чужой проект.
        """
        found = await self._request(
            "GET",
            "/rest/api/2/search",
            params={
                "jql": f'project = "{self._key}" AND text ~ "{query}" ORDER BY created DESC',
                "maxResults": "1",
                "fields": "summary,status",
            },
        )
        issues = (found or {}).get("issues") or []
        if not issues:
            return None
        return self._issue(issues[0])

    async def create_issue(self, *, title: str, body: str) -> RemoteIssue:
        """Завести задачу.

        Тип задачи не задаётся: берётся умолчание проекта. Требовать его
        настройкой значило бы заставлять администратора выяснять внутренний
        идентификатор типа, ничего не давая взамен.
        """
        created = await self._request(
            "POST",
            "/rest/api/2/issue",
            json_body={
                "fields": {
                    "project": {"key": self._key},
                    "summary": title,
                    "description": body,
                    "issuetype": {"name": "Task"},
                }
            },
        )
        key = (created or {}).get("key")
        if not key:
            raise TrackerError("Jira не вернула ключ задачи")

        logger.info("Jira: заведена задача {key}", key=key)
        return RemoteIssue(
            external_id=str(key),
            url=f"{self._base}/browse/{key}",
            title=title,
            state=LinkState.OPEN,
        )

    async def add_comment(self, external_id: str, body: str) -> str:
        """Добавить комментарий и вернуть его идентификатор."""
        created = await self._request(
            "POST", f"/rest/api/2/issue/{external_id}/comment", json_body={"body": body}
        )
        if not isinstance(created, dict) or created.get("id") is None:
            raise TrackerError("Jira не вернула идентификатор комментария")
        return str(created["id"])

    async def close_issue(self, external_id: str, comment: str | None) -> RemoteIssue:
        """Перевести задачу в завершающий статус.

        Комментарий идёт первым: если переход не пройдёт, объяснение всё равно
        останется в задаче, а не потеряется вместе с операцией.
        """
        if comment:
            await self.add_comment(external_id, comment)

        transition = await self._closing_transition(external_id)
        await self._request(
            "POST",
            f"/rest/api/2/issue/{external_id}/transitions",
            json_body={"transition": {"id": transition}},
        )

        issue = await self._request(
            "GET", f"/rest/api/2/issue/{external_id}", params={"fields": "summary,status"}
        )
        return self._issue(issue)

    async def _closing_transition(self, external_id: str) -> str:
        """Выбрать переход, завершающий задачу.

        Заданный на соединении принимается и по идентификатору, и по имени:
        администратор видит в Jira имена, а идентификаторы ему искать негде.
        """
        document = await self._request(
            "GET", f"/rest/api/2/issue/{external_id}/transitions", params={"expand": "transitions"}
        )
        transitions = (document or {}).get("transitions") or []
        if not transitions:
            raise PermanentTrackerError("У задачи нет доступных переходов")

        wanted = (self._close_transition or "").strip().casefold()
        if wanted:
            for item in transitions:
                if wanted in {str(item.get("id")).casefold(), str(item.get("name", "")).casefold()}:
                    return str(item["id"])
            raise PermanentTrackerError(
                f"Переход «{self._close_transition}» недоступен у задачи {external_id}"
            )

        for item in transitions:
            target = (item.get("to") or {}).get("statusCategory") or {}
            if target.get("key") == DONE_CATEGORY:
                return str(item["id"])

        raise PermanentTrackerError(
            "Не найден переход в завершающий статус: укажите его на подключении"
        )

    def _issue(self, document: Any) -> RemoteIssue:
        """Привести задачу Jira к нашему виду."""
        if not isinstance(document, dict) or not document.get("key"):
            raise TrackerError("Jira вернула задачу без ключа")
        fields = document.get("fields") or {}
        key = str(document["key"])
        return RemoteIssue(
            external_id=key,
            url=f"{self._base}/browse/{key}",
            title=str(fields.get("summary") or ""),
            state=_state_of(fields),
        )


def verify(secret: str, body: bytes, headers: Mapping[str, str]) -> bool:
    """Проверить подпись вебхука.

    Схема та же, что у GitHub (WebSub), отличается только имя заголовка —
    поэтому и проверка переиспользуется, а не переписывается.
    """
    return verify_signature(secret, body, headers.get(SIGNATURE_HEADER))


def delivery_id(headers: Mapping[str, str]) -> str | None:
    """Взять идентификатор доставки.

    Jira не меняет его между повторами — ровно то, что нужно журналу.
    """
    return headers.get(DELIVERY_HEADER)


def parse(document: dict[str, Any], headers: Mapping[str, str]) -> InboundEvent:
    """Разобрать вебхук.

    Вид события Jira кладёт в тело, а не в заголовок, — в отличие от GitHub и
    GitLab.
    """
    return parse_event(
        str(document.get(EVENT_FIELD) or "unknown"),
        headers.get(DELIVERY_HEADER) or "",
        document,
    )
