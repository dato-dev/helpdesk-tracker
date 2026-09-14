"""Подключения к трекерам задач и связи заявок с ними (M12).

Настройка соединений закрыта ролью администратора: подключение — это канал, по
которому данные заявок уходят наружу, и заводить его вправе не всякий
сотрудник. Связывание конкретной заявки, наоборот, доступно сотруднику
поддержки: решать, что обращение пора отдать разработчикам, — его работа.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, status

from app.core.config import settings
from app.core.deps import AdminDep, CurrentUserDep, DbDep, StaffDep, ValkeyDep
from app.core.errors import NotFoundError
from app.integrations.trackers.registry import SupportedTrackers
from app.repositories import trackers as repo
from app.schemas.trackers import (
    GitHubSettingsOut,
    JiraSettingsOut,
    LinkIn,
    LinkOut,
    TrackerCheckOut,
    TrackerIn,
    TrackerOut,
    TrackerUpdate,
)
from app.services import tickets as tickets_service
from app.services import trackers as service

if TYPE_CHECKING:
    from app.db.models import TicketLink, TrackerConnection

router = APIRouter()


def _out(connection: TrackerConnection) -> TrackerOut:
    """Собрать представление соединения без секретов."""
    return TrackerOut(
        id=connection.id,
        code=connection.code,
        name=connection.name,
        kind=connection.kind,
        is_active=connection.is_active,
        base_url=connection.base_url,
        project=connection.project,
        # Сам секрет не отдаётся ни разу: администратору нужно знать, задан ли
        # он, а значение для этого не нужно.
        has_webhook_secret=bool(connection.webhook_secret),
        account_id=connection.account_id,
        comments_internal=connection.comments_internal,
        sync_status=connection.sync_status,
        github=(
            GitHubSettingsOut.model_validate(connection.github)
            if connection.github is not None
            else None
        ),
        has_gitlab_token=connection.gitlab is not None,
        jira=(
            JiraSettingsOut.model_validate(connection.jira) if connection.jira is not None else None
        ),
        created_at=connection.created_at,
        updated_at=connection.updated_at,
    )


def _link_out(link: TicketLink, name: str) -> LinkOut:
    """Собрать представление связи."""
    return LinkOut(
        id=link.id,
        connection_id=link.connection_id,
        tracker_name=name,
        kind=link.kind,
        state=link.state,
        external_id=link.external_id,
        url=link.url,
        title=link.title,
        last_synced_at=link.last_synced_at,
        created_at=link.created_at,
    )


# --- Настройка соединений ------------------------------------------------------ #


@router.get(
    "/",
    response_model=list[TrackerOut],
    operation_id="listTrackers",
    summary="Подключённые трекеры",
)
async def list_trackers(db: DbDep, _: AdminDep) -> list[TrackerOut]:
    """Вернуть подключения. Секреты не возвращаются."""
    return [_out(item) for item in await repo.list_connections(db)]


@router.post(
    "/",
    response_model=TrackerOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createTracker",
    summary="Подключить трекер",
)
async def create_tracker(payload: TrackerIn, db: DbDep, _: AdminDep) -> TrackerOut:
    """Завести подключение.

    Адрес вебхука, который надо прописать в трекере, собирается из кода:
    ``{PUBLIC_BASE_URL}/api/v1/integrations/trackers/{code}``.
    """
    return _out(await service.create_connection(db, payload))


@router.patch(
    "/{connection_id}",
    response_model=TrackerOut,
    operation_id="updateTracker",
    summary="Изменить подключение",
)
async def update_tracker(
    connection_id: int, payload: TrackerUpdate, db: DbDep, _: AdminDep
) -> TrackerOut:
    """Изменить подключение. Пустой приватный ключ означает «оставить прежний»."""
    return _out(await service.update_connection(db, connection_id, payload))


@router.delete(
    "/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteTracker",
    summary="Удалить подключение",
)
async def delete_tracker(connection_id: int, db: DbDep, _: AdminDep) -> None:
    """Удалить подключение вместе со связями и очередью его операций.

    Задачи в трекере при этом остаются: удалять чужие данные из-за отключения
    интеграции система не вправе.
    """
    await service.delete_connection(db, connection_id)


@router.post(
    "/{connection_id}/check",
    response_model=TrackerCheckOut,
    operation_id="checkTracker",
    summary="Проверить соединение",
)
async def check_tracker(connection_id: int, db: DbDep, _: AdminDep) -> TrackerCheckOut:
    """Обратиться к трекеру и запомнить, кем он нас видит.

    Проверка не только показывает, что доступ есть: идентификатор учётной
    записи участвует в защите от петли, и без неё она работает вполсилы.
    """
    trackers = SupportedTrackers(settings)
    try:
        account = await service.check_connection(db, connection_id, trackers)
    finally:
        await trackers.aclose()
    return TrackerCheckOut(
        account_id=account.account_id, login=account.login, project=account.project
    )


# --- Связи заявки --------------------------------------------------------------- #


@router.get(
    "/links/{ticket_id}",
    response_model=list[LinkOut],
    operation_id="listTicketLinks",
    summary="Связанные задачи заявки",
)
async def list_links(ticket_id: int, db: DbDep, user: CurrentUserDep) -> list[LinkOut]:
    """Вернуть задачи, связанные с заявкой.

    Видимость проверяется по самой заявке: список связей чужого обращения — это
    те же чужие данные, только в другом разрезе.
    """
    await tickets_service.get_visible(db, ticket_id, user)

    names = {item.id: item.name for item in await repo.list_connections(db)}
    return [
        _link_out(link, names.get(link.connection_id, ""))
        for link in await repo.links_for_ticket(db, ticket_id)
    ]


@router.post(
    "/links/{ticket_id}",
    response_model=LinkOut,
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="linkTicket",
    summary="Завести задачу по заявке",
)
async def link_ticket(
    ticket_id: int, payload: LinkIn, db: DbDep, valkey: ValkeyDep, user: StaffDep
) -> LinkOut:
    """Поставить заявку в очередь на заведение задачи.

    Ответ 202, а не 201: задача появится, когда до операции дойдёт воркер, — до
    тех пор связь существует в состоянии ``pending``. Отдавать 201 значило бы
    обещать созданную задачу, которой ещё нет.
    """
    link = await service.link_ticket(
        db, valkey, ticket_id=ticket_id, connection_id=payload.connection_id, user=user
    )
    connection = await repo.get_connection(db, payload.connection_id)
    if connection is None:  # pragma: no cover — проверено сервисом
        raise NotFoundError("Трекер не найден")
    return _link_out(link, connection.name)
