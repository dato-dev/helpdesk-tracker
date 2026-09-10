"""Схемы команд поддержки."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

TeamCode = Annotated[str, StringConstraints(min_length=2, max_length=32, pattern=r"^[a-z0-9_-]+$")]
TeamName = Annotated[str, StringConstraints(min_length=2, max_length=100)]


class TeamIn(BaseModel):
    """Данные для создания команды."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "code": "infra",
                    "name": "Инфраструктура",
                    "description": "Серверы, сеть, доступы",
                    "is_active": True,
                }
            ]
        }
    )

    # Код латиницей: он попадает в фильтры интерфейса и в URL, где кириллица
    # превращается в процентное кодирование и перестаёт читаться.
    code: TeamCode
    name: TeamName
    description: str | None = None
    is_active: bool = True


class TeamUpdate(BaseModel):
    """Изменяемые поля команды."""

    code: TeamCode | None = None
    name: TeamName | None = None
    description: str | None = None
    is_active: bool | None = None


class TeamOut(BaseModel):
    """Представление команды."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str
    description: str | None
    is_active: bool
    created_at: datetime


class TeamMemberIn(BaseModel):
    """Включение сотрудника в команду."""

    user_id: UUID


class TeamMemberOut(BaseModel):
    """Участник команды.

    Возвращает и имя с адресом: без них интерфейс на каждый идентификатор
    запрашивал бы карточку пользователя отдельно.
    """

    model_config = ConfigDict(from_attributes=True)

    user_id: UUID
    full_name: str
    email: str
    created_at: datetime


class TeamAssignment(BaseModel):
    """Привязка категории к команде — правило автомаршрутизации."""

    team_id: Annotated[int, Field(ge=1)] | None = None
