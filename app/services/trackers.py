"""Синхронизация заявок с трекерами задач (M12).

Здесь живёт всё, что не зависит от того, какой трекер подключён: постановка
операций в очередь и разбор уже приведённого к общему виду события.

Разделение владения — из [ADR-0012](../../docs/adr/0012-issue-tracker-links.md).
Трекер владеет состоянием задачи, мы — состоянием заявки, поэтому вебхук
*предлагает* переход, а применяет его ``services.tickets.change_status`` со
своими проверками. Внешняя система не получает права обходить модель переходов.
"""

from __future__ import annotations

import contextlib
import json
from enum import StrEnum
from typing import TYPE_CHECKING

from loguru import logger

from app.core import metrics
from app.core.config import settings
from app.core.deps import ROLE_AGENT
from app.core.errors import ConflictError, NotFoundError, RuleViolationError
from app.db.models import GitHubInstallation, GitLabProject, JiraProject, TrackerConnection
from app.domain import trackers as domain
from app.domain.channels import TicketSource
from app.domain.tickets import TicketStatusCode
from app.domain.trackers import LinkKind, LinkState, OperationKind
from app.repositories import reference as reference_repo
from app.repositories import tickets as tickets_repo
from app.repositories import trackers as repo
from app.schemas.tickets import TicketStatusChange
from app.services import intake
from app.services import queue as queue_service
from app.services import tickets as tickets_service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.core.deps import CurrentUser
    from app.db.models import TicketLink, TicketStatus
    from app.integrations.trackers.base import InboundEvent, TrackerAccount, TrackerResolver
    from app.schemas.trackers import (
        GitHubSettingsIn,
        GitLabSettingsIn,
        JiraSettingsIn,
        TrackerIn,
        TrackerUpdate,
    )

# Ключ журнала для созданного нами комментария. Пространство идентификаторов
# доставки у трекеров — UUID, поэтому пересечься они не могут.
COMMENT_REF = "comment:{external_id}"


class Outcome(StrEnum):
    """Чем кончился разбор события.

    Перечисление, а не булев ответ: у «ничего не сделано» пять разных причин, и
    в журнале они различаются — иначе молчащую синхронизацию не отладить.
    """

    DUPLICATE = "duplicate"
    ECHO = "echo"
    UNKNOWN_ISSUE = "unknown_issue"
    LINKED = "linked"
    COMMENT = "comment"
    STATUS = "status"
    NOTHING = "nothing"
    DISABLED = "disabled"


# --- Настройка соединений ------------------------------------------------------ #


async def create_connection(db: AsyncSession, payload: TrackerIn) -> TrackerConnection:
    """Завести подключение к трекеру."""
    if await repo.connection_by_code(db, payload.code) is not None:
        raise ConflictError("Трекер с таким кодом уже заведён")

    connection = TrackerConnection(
        code=payload.code,
        name=payload.name,
        kind=payload.kind,
        base_url=payload.base_url.rstrip("/"),
        project=payload.project,
        webhook_secret=payload.webhook_secret,
        comments_internal=payload.comments_internal,
        sync_status=payload.sync_status,
    )
    db.add(connection)
    await db.flush()

    if payload.github is not None and payload.github.private_key:
        db.add(
            GitHubInstallation(
                connection_id=connection.id,
                app_id=payload.github.app_id,
                installation_id=payload.github.installation_id,
                private_key=payload.github.private_key,
            )
        )
    if payload.gitlab is not None and payload.gitlab.token:
        db.add(GitLabProject(connection_id=connection.id, token=payload.gitlab.token))
    if payload.jira is not None and payload.jira.token:
        db.add(
            JiraProject(
                connection_id=connection.id,
                email=payload.jira.email,
                token=payload.jira.token,
                close_transition=payload.jira.close_transition,
            )
        )
    await db.commit()

    logger.info("Заведено подключение к трекеру {code}", code=connection.code)
    found = await repo.get_connection(db, connection.id)
    if found is None:  # pragma: no cover — запись только что зафиксирована
        raise NotFoundError("Трекер не найден")
    return found


async def update_connection(
    db: AsyncSession, connection_id: int, payload: TrackerUpdate
) -> TrackerConnection:
    """Изменить подключение.

    Вид трекера не меняется: вместе с ним поменялся бы смысл дочерних
    параметров и всех уже заведённых связей.
    """
    connection = await repo.get_connection(db, connection_id)
    if connection is None:
        raise NotFoundError("Трекер не найден")

    fields = payload.model_dump(exclude_unset=True, exclude={"github", "gitlab", "jira"})
    for name, value in fields.items():
        if value is not None:
            setattr(connection, name, value)

    if payload.github is not None:
        _apply_github(connection, payload.github)
    if payload.gitlab is not None:
        _apply_gitlab(connection, payload.gitlab)
    if payload.jira is not None:
        _apply_jira(connection, payload.jira)

    await db.commit()
    found = await repo.get_connection(db, connection_id)
    if found is None:  # pragma: no cover — запись только что зафиксирована
        raise NotFoundError("Трекер не найден")
    return found


def _apply_github(connection: TrackerConnection, payload: GitHubSettingsIn) -> None:
    """Обновить параметры приложения.

    Пустой приватный ключ означает «оставить прежний»: наружу он не
    возвращается, и требовать вводить его заново при каждой правке названия
    значило бы подталкивать к хранению ключа в переписке.
    """
    installation = connection.github
    if installation is None:
        if not payload.private_key:
            raise RuleViolationError("Для GitHub обязателен приватный ключ приложения")
        connection.github = GitHubInstallation(
            connection_id=connection.id,
            app_id=payload.app_id,
            installation_id=payload.installation_id,
            private_key=payload.private_key,
        )
        return

    installation.app_id = payload.app_id
    installation.installation_id = payload.installation_id
    if payload.private_key:
        installation.private_key = payload.private_key


def _apply_gitlab(connection: TrackerConnection, payload: GitLabSettingsIn) -> None:
    """Обновить токен проекта.

    Пустой токен означает «оставить прежний»: наружу он не возвращается, и
    требовать вводить его заново при каждой правке названия значило бы
    подталкивать к хранению токена в переписке.
    """
    project = connection.gitlab
    if project is None:
        if not payload.token:
            raise RuleViolationError("Для GitLab обязателен токен проекта")
        connection.gitlab = GitLabProject(connection_id=connection.id, token=payload.token)
        return

    if payload.token:
        project.token = payload.token


def _apply_jira(connection: TrackerConnection, payload: JiraSettingsIn) -> None:
    """Обновить параметры доступа к Jira.

    Пустой токен означает «оставить прежний»; остальные поля перезаписываются,
    в том числе в пустое — сбросить переход обратно на автоподбор иначе было бы
    нечем.
    """
    project = connection.jira
    if project is None:
        if not payload.token:
            raise RuleViolationError("Для Jira обязателен API-токен")
        connection.jira = JiraProject(
            connection_id=connection.id,
            email=payload.email,
            token=payload.token,
            close_transition=payload.close_transition,
        )
        return

    project.email = payload.email
    project.close_transition = payload.close_transition
    if payload.token:
        project.token = payload.token


async def delete_connection(db: AsyncSession, connection_id: int) -> None:
    """Удалить подключение вместе со связями и очередью его операций."""
    connection = await repo.get_connection(db, connection_id)
    if connection is None:
        raise NotFoundError("Трекер не найден")
    await db.delete(connection)
    await db.commit()


async def check_connection(
    db: AsyncSession, connection_id: int, trackers: TrackerResolver
) -> TrackerAccount:
    """Обратиться к трекеру и запомнить, кем он нас видит.

    Идентификатор учётной записи нужен не для показа: по нему отбрасывается эхо
    собственных действий, и без проверки соединения защита от петли работала бы
    вполсилы.
    """
    connection = await repo.get_connection(db, connection_id)
    if connection is None:
        raise NotFoundError("Трекер не найден")

    account = await trackers.resolve(connection).check()
    connection.account_id = account.account_id
    await db.commit()
    return account


# --- Наружу ------------------------------------------------------------------- #


async def link_ticket(
    db: AsyncSession,
    valkey: Valkey,
    *,
    ticket_id: int,
    connection_id: int,
    user: CurrentUser,
) -> TicketLink:
    """Завести задачу в трекере по заявке.

    Возвращает связь в состоянии ``pending``: задача появится, когда до
    операции дойдёт воркер. Интерфейс обязан это показывать — «поставлено в
    очередь», а не «создано».
    """
    ticket = await tickets_service.get_visible(db, ticket_id, user)

    connection = await repo.get_connection(db, connection_id)
    if connection is None:
        raise NotFoundError("Трекер не найден")
    if not connection.is_active:
        raise RuleViolationError("Интеграция с этим трекером отключена")

    existing = await repo.pending_link(db, ticket.id, connection.id)
    if existing is not None:
        # Вторая кнопка, нажатая пока первая в очереди, завела бы в трекере
        # вторую задачу об одном и том же.
        raise ConflictError("Задача по этой заявке уже создаётся")

    link = await repo.create_link(
        db,
        ticket_id=ticket.id,
        connection_id=connection.id,
        kind=LinkKind.ISSUE,
        created_by=user.id,
    )
    operation = await repo.enqueue(
        db,
        link_id=link.id,
        kind=OperationKind.CREATE_ISSUE,
        payload=json.dumps({"subject": ticket.subject, "body": ticket.body}, ensure_ascii=False),
    )
    await db.commit()

    await _wake(valkey, operation.id)
    logger.info(
        "Трекер {kind}: заявка #{ticket_id} поставлена в очередь на создание задачи",
        kind=str(connection.kind),
        ticket_id=ticket.id,
    )
    return link


async def push_comment(db: AsyncSession, valkey: Valkey, *, link: TicketLink, body: str) -> None:
    """Отправить комментарий в связанную задачу."""
    operation = await repo.enqueue(
        db,
        link_id=link.id,
        kind=OperationKind.ADD_COMMENT,
        payload=json.dumps({"body": body}, ensure_ascii=False),
    )
    await db.commit()
    await _wake(valkey, operation.id)


async def _wake(valkey: Valkey, operation_id: int) -> None:
    """Разбудить воркера.

    Недоступность Valkey не отменяет уже записанную операцию и не роняет
    действие пользователя: строка остаётся в ``queued``, и следующий проход
    воркера подберёт её как осиротевшую.
    """
    with contextlib.suppress(*queue_service.TRANSPORT_ERRORS):
        await queue_service.TRACKERS.push_ready(valkey, [operation_id])


async def remember_comment(db: AsyncSession, connection_id: int, external_id: str) -> None:
    """Запомнить созданный нами комментарий.

    Первый рубеж против петли: вебхук об этом же комментарии придёт наравне с
    чужими, и без записи мы завели бы его у себя вторично.
    """
    await repo.record_event(
        db,
        connection_id=connection_id,
        delivery_id=COMMENT_REF.format(external_id=external_id),
        event="outbound",
        skipped_reason=None,
    )


# --- Внутрь ------------------------------------------------------------------- #


async def apply_event(
    db: AsyncSession,
    valkey: Valkey,
    connection: TrackerConnection,
    event: InboundEvent,
) -> Outcome:
    """Применить событие трекера к заявке.

    Событие уже приведено к общему виду разбором своего трекера: дальше
    синхронизация не знает, откуда оно пришло.
    """
    outcome = await _decide(db, valkey, connection, event)

    recorded = await repo.record_event(
        db,
        connection_id=connection.id,
        delivery_id=event.delivery_id,
        event=event.event,
        skipped_reason=None if outcome in {Outcome.COMMENT, Outcome.STATUS} else str(outcome),
    )
    if not recorded:
        # Повторная доставка: трекер шлёт её при любом сомнении в успехе.
        return Outcome.DUPLICATE

    metrics.tracker_events_total.labels(kind=str(connection.kind), outcome=str(outcome)).inc()
    return outcome


async def _decide(
    db: AsyncSession,
    valkey: Valkey,
    connection: TrackerConnection,
    event: InboundEvent,
) -> Outcome:
    """Разобрать событие и вернуть, что с ним сделали."""
    if domain.is_echo(event.author_id, our_account_id=connection.account_id):
        return Outcome.ECHO

    if event.external_id is None:
        return Outcome.NOTHING

    link = await repo.link_by_external(db, connection.id, event.external_id)
    if link is None:
        return await _autolink(db, connection, event)

    if event.comment is not None:
        return await _import_comment(db, valkey, connection, link, event)

    if event.state is not None:
        return await _apply_state(db, valkey, connection, link, event)

    return Outcome.NOTHING


async def _autolink(
    db: AsyncSession, connection: TrackerConnection, event: InboundEvent
) -> Outcome:
    """Связать заявку с задачей, на которую она сослалась сама.

    Разработчик пишет «Closes HD-123» в задаче, которую заводил не портал.
    Связь при этом заводим мы, а не он, — и ссылка в тексте единственный способ
    об этом узнать.
    """
    if not event.ticket_ids or event.external_id is None:
        return Outcome.UNKNOWN_ISSUE

    linked = False
    for ticket_id in event.ticket_ids:
        if await tickets_repo.get(db, ticket_id) is None:
            continue
        await repo.create_link(
            db,
            ticket_id=ticket_id,
            connection_id=connection.id,
            kind=event.kind or LinkKind.ISSUE,
            created_by=None,
            external_id=event.external_id,
            url=event.url,
            title=event.title,
            state=event.state or LinkState.UNKNOWN,
        )
        linked = True
        # Одна задача — одна связь: уникальный индекс не даст записать вторую,
        # и остальные упомянутые номера остаются без связи намеренно.
        break

    if not linked:
        return Outcome.UNKNOWN_ISSUE

    await db.commit()
    return Outcome.LINKED


async def _import_comment(
    db: AsyncSession,
    valkey: Valkey,
    connection: TrackerConnection,
    link: TicketLink,
    event: InboundEvent,
) -> Outcome:
    """Перенести комментарий из задачи в заявку."""
    if event.comment_id is not None:
        ours = not await repo.record_event(
            db,
            connection_id=connection.id,
            delivery_id=COMMENT_REF.format(external_id=event.comment_id),
            event="inbound",
            skipped_reason=None,
        )
        if ours:
            return Outcome.ECHO

    author = event.author_name or "разработчик"
    body = f"[{connection.name}] {author}:\n\n{event.comment}"

    await tickets_service.add_comment(
        db,
        valkey,
        link.ticket_id,
        body,
        # Обсуждение разработчиков заявителю чаще вредно, чем полезно. Ошибка в
        # эту сторону исправляется словами, в обратную — уже нет.
        is_internal=connection.comments_internal,
        user=await _actor(db),
        source=TicketSource.WEB,
    )
    return Outcome.COMMENT


async def _apply_state(
    db: AsyncSession,
    valkey: Valkey,
    connection: TrackerConnection,
    link: TicketLink,
    event: InboundEvent,
) -> Outcome:
    """Перенести состояние задачи на заявку."""
    if event.state is None:
        return Outcome.NOTHING

    await repo.update_state(db, link, event.state)
    if not connection.sync_status:
        return Outcome.DISABLED

    status = await _target_status(db, link.ticket_id, event.state)
    if status is None:
        return Outcome.NOTHING

    try:
        await tickets_service.change_status(
            db,
            valkey,
            link.ticket_id,
            TicketStatusChange(status_id=status.id),
            await _actor(db),
        )
    except RuleViolationError as exc:
        # Переход недопустим: заявка ушла дальше, чем предлагает трекер.
        # Внешняя система не вправе обходить модель переходов, и настаивать
        # здесь не на чем — в журнале остаётся причина отказа.
        logger.info(
            "Трекер {kind}: переход заявки #{ticket_id} отклонён — {reason}",
            kind=str(connection.kind),
            ticket_id=link.ticket_id,
            reason=exc.detail,
        )
        return Outcome.NOTHING

    return Outcome.STATUS


async def _target_status(db: AsyncSession, ticket_id: int, state: LinkState) -> TicketStatus | None:
    """Подобрать статус, который предлагает состояние задачи.

    ``None`` — менять нечего: заявка уже там, состояние не завершающее либо
    справочник статусов не содержит предложенного кода.
    """
    ticket = await tickets_repo.get(db, ticket_id)
    if ticket is None:
        return None

    current = await reference_repo.get_status(db, ticket.status_id)
    if current is None:
        return None

    try:
        current_code = TicketStatusCode(current.code)
    except ValueError:
        return None

    target = domain.proposed_status(state, current=current_code)
    if target is None:
        return None
    return await reference_repo.get_status_by_code(db, str(target))


async def _actor(db: AsyncSession) -> CurrentUser:
    """Актор для действий, пришедших из трекера.

    Отдельная служебная запись, а не сотрудник, который когда-то настроил
    интеграцию: комментарий и смену статуса совершила система, и в журнале
    изменений это должно быть видно так, как есть. Своя, а не общая с
    Alertmanager: «alertmanager@» в истории заявки про закрытый issue сбивает с
    толку сильнее, чем помогает.
    """
    user = await intake.ensure_user(
        db,
        settings.TRACKER_ACTOR_EMAIL,
        "Интеграция с трекером",
        create=True,
        # Роль сотрудника, а не заявителя: комментарий и смена статуса — это
        # действия поддержки, и с ролью `user` служебная запись не увидела бы
        # заявку, к которой её позвали.
        role=ROLE_AGENT,
    )
    if user is None:  # pragma: no cover — create=True всегда возвращает запись
        raise RuntimeError("Не удалось подготовить учётную запись для интеграции")
    return await intake.actor_for(db, user)
