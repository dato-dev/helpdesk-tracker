"""Схемы заявок, комментариев и журнала изменений."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.reference import CategoryOut, PriorityOut, SLAOut, StatusOut
from app.schemas.users import UserOut

Subject = Annotated[str, StringConstraints(min_length=5, max_length=200)]
Body = Annotated[str, StringConstraints(min_length=5)]


class TicketCreate(BaseModel):
    """Данные для создания заявки.

    ``requester_id`` отсутствует намеренно: заявитель определяется по токену.
    Пока поле принималось из тела, заявку можно было создать от чужого имени
    (SEC-02).
    """

    subject: Subject
    body: Body
    priority_id: Annotated[int, Field(ge=1)]
    category_id: int | None = None
    sla_policy_id: int | None = None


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
    """Назначение исполнителя."""

    assignee_id: UUID | None = None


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
    requester_id: UUID
    assignee_id: UUID | None
    first_response_due_at: datetime | None
    due_at: datetime | None
    created_at: datetime
    updated_at: datetime

    status: StatusOut | None = None
    priority: PriorityOut | None = None
    category: CategoryOut | None = None
    sla_policy: SLAOut | None = None
    requester: UserOut | None = None
    assignee: UserOut | None = None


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
    """Запись журнала изменений."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    ticket_id: int
    actor_id: UUID | None
    field: str
    old_value: str | None
    new_value: str | None
    created_at: datetime
