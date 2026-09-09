"""Схемы справочников: категории, статусы, приоритеты, политики SLA."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.domain.notifications import NotificationChannel, NotificationStatus


class CategoryIn(BaseModel):
    """Категория заявок."""

    name: Annotated[str, StringConstraints(min_length=2, max_length=100)]
    parent_id: int | None = None


class CategoryOut(CategoryIn):
    """Категория с идентификатором."""

    model_config = ConfigDict(from_attributes=True)

    id: int


class StatusIn(BaseModel):
    """Статус заявки."""

    code: Annotated[str, StringConstraints(min_length=2, max_length=32)]
    name: Annotated[str, StringConstraints(min_length=2, max_length=64)]


class StatusOut(StatusIn):
    """Статус с идентификатором."""

    model_config = ConfigDict(from_attributes=True)

    id: int


class PriorityOut(BaseModel):
    """Приоритет из справочника."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    weight: int


class SLAIn(BaseModel):
    """Политика SLA."""

    name: Annotated[str, StringConstraints(min_length=2, max_length=100)]
    first_response_mins: Annotated[int, Field(gt=0)]
    resolution_mins: Annotated[int, Field(gt=0)]


class SLAOut(SLAIn):
    """Политика SLA с идентификатором."""

    model_config = ConfigDict(from_attributes=True)

    id: int


class NotificationIn(BaseModel):
    """Постановка уведомления в очередь."""

    ticket_id: int | None = None
    # Перечисление, а не свободная строка: в очередь попадал произвольный текст,
    # и воркер получил бы несуществующий канал (DATA-09).
    channel: NotificationChannel
    payload: str


class NotificationOut(BaseModel):
    """Уведомление в очереди."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    ticket_id: int | None
    channel: NotificationChannel
    payload: str
    status: NotificationStatus
    error: str | None
    created_at: datetime
