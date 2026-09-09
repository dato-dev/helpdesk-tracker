"""Схемы пользователей и ролей."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr


class UserOut(BaseModel):
    """Представление пользователя."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: EmailStr
    full_name: str
    is_active: bool


class RoleOut(BaseModel):
    """Роль из справочника."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str


class UserRoleIn(BaseModel):
    """Назначаемая роль."""

    role_id: int


class UserRoleOut(BaseModel):
    """Связь пользователя и роли."""

    model_config = ConfigDict(from_attributes=True)

    user_id: UUID
    role_id: int
