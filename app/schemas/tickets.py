"""Схемы заявок, комментариев и журнала изменений."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.domain.audit import AuditAction
from app.schemas.reference import CategoryOut, PriorityOut, SLAOut, StatusOut
from app.schemas.teams import TeamOut
from app.schemas.users import UserOut

Subject = Annotated[str, StringConstraints(min_length=5, max_length=200)]
Body = Annotated[str, StringConstraints(min_length=5)]


class TicketCreate(BaseModel):
    """Данные для создания заявки.

    ``requester_id`` отсутствует намеренно: заявитель определяется по токену.
    Пока поле принималось из тела, заявку можно было создать от чужого имени
    (SEC-02).
    """

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "subject": "Не открывается корпоративный портал",
                    "body": "При входе появляется ошибка 502. Воспроизводится с трёх машин.",
                    "priority_id": 2,
                    "category_id": 1,
                    "sla_policy_id": 1,
                }
            ]
        }
    )

    subject: Subject = Field(description="Краткая формулировка проблемы")
    body: Body = Field(description="Подробное описание: что сделали и что получили")
    priority_id: Annotated[int, Field(ge=1, description="Идентификатор из справочника приоритетов")]
    category_id: int | None = Field(
        default=None,
        description="Категория. Определяет команду, в очередь которой попадёт заявка",
    )
    sla_policy_id: int | None = Field(
        default=None, description="Политика SLA. Задаёт сроки первого ответа и решения"
    )


class TicketUpdate(BaseModel):
    """Изменяемые поля заявки.

    Отдельная схема, а не переиспользование ``TicketCreate``: обновление не
    должно иметь возможности переписать заявителя или сменить статус в обход
    проверки перехода (SEC-11).
    """

    subject: Subject | None = None
    body: Body | None = None
    priority_id: Annotated[int, Field(ge=1)] | None = None
    category_id: int | None = None
    sla_policy_id: int | None = None


class TicketStatusChange(BaseModel):
    """Смена статуса заявки.

    ``actor_id`` отсутствует: автор изменения берётся из токена, иначе запись в
    журнале подделывается тривиально (SEC-02).
    """

    status_id: int


class TicketAssign(BaseModel):
    """Назначение исполнителя.

    ``null`` снимает исполнителя и возвращает заявку в очередь команды.
    """

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"assignee_id": "6f1b0d2e-6a4c-4f3f-9c5e-2b0a1d7c8e93"}]}
    )

    assignee_id: UUID | None = Field(
        default=None, description="Сотрудник поддержки; null — снять исполнителя"
    )


class TicketOut(BaseModel):
    """Представление заявки.

    Идентификаторы сохранены, а связанные объекты добавлены рядом (DATA-06):
    раньше API отдавал только ``status_id``/``priority_id``, и клиент подтягивал
    справочники отдельными запросами, чтобы показать названия.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    subject: str
    body: str
    status_id: int
    priority_id: int
    category_id: int | None
    sla_policy_id: int | None
    team_id: int | None
    requester_id: UUID
    assignee_id: UUID | None
    first_response_due_at: datetime | None
    due_at: datetime | None
    # Момент первого ответа сотрудника: по нему видно, соблюдён ли первый срок
    # SLA, без обращения к переписке.
    first_responded_at: datetime | None
    # Проставлены, если нарушение срока зафиксировано воркером эскалации.
    first_response_breached_at: datetime | None
    resolution_breached_at: datetime | None
    created_at: datetime
    updated_at: datetime

    status: StatusOut | None = None
    priority: PriorityOut | None = None
    category: CategoryOut | None = None
    sla_policy: SLAOut | None = None
    requester: UserOut | None = None
    assignee: UserOut | None = None
    team: TeamOut | None = None


class CommentCreate(BaseModel):
    """Новый комментарий. ``author_id`` берётся из токена (SEC-02)."""

    body: Annotated[str, StringConstraints(min_length=1)]
    is_internal: bool = False


class CommentOut(BaseModel):
    """Представление комментария."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    ticket_id: int
    author_id: UUID
    body: str
    is_internal: bool
    created_at: datetime


class HistoryOut(BaseModel):
    """Запись журнала изменений.

    Одна запись — одно изменившееся поле. Правки, внесённые одной операцией,
    несут общий ``changeset_id`` (DATA-08).
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    ticket_id: int
    actor_id: UUID | None = Field(description="Автор изменения; null — изменение внесла система")
    action: AuditAction = Field(description="Что произошло: создание, правка, смена статуса, ...")
    changeset_id: UUID | None = Field(description="Пакет правок, внесённых одной операцией")
    field: str
    old_value: str | None
    new_value: str | None
    created_at: datetime
