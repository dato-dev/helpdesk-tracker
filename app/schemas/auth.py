"""Схемы аутентификации."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, StringConstraints, field_validator

from app.core.config import settings

# Пароли, отбрасываемые независимо от длины. Полноценная проверка по словарю
# утечек (Have I Been Pwned, k-anonymity) — задача M10.
WEAK_PASSWORDS = frozenset(
    {
        "password",
        "passw0rd",
        "qwertyuiop",
        "123456789012",
        "qwerty123456",
        "adminadmin",
        "helpdesk123",
        "пароль123456",
    }
)


class LoginIn(BaseModel):
    """Учётные данные для входа."""

    email: EmailStr
    password: str


class RegisterIn(BaseModel):
    """Данные для регистрации новой учётной записи."""

    email: EmailStr
    full_name: Annotated[str, StringConstraints(min_length=2, max_length=255)]
    # Верхняя граница не косметическая: без неё запрос с мегабайтным паролем
    # заставит Argon2 молоть его целиком.
    password: Annotated[str, Field(min_length=1, max_length=128)]

    @field_validator("password")
    @classmethod
    def _check_password_policy(cls, value: str) -> str:
        """Проверить пароль на длину и очевидную предсказуемость (SEC-08)."""
        if len(value) < settings.PASSWORD_MIN_LENGTH:
            raise ValueError(f"Пароль короче {settings.PASSWORD_MIN_LENGTH} символов")
        if value.lower() in WEAK_PASSWORDS:
            raise ValueError("Пароль слишком распространён")
        return value


class RefreshIn(BaseModel):
    """Запрос на обновление пары токенов."""

    refresh_token: str


class TokenOut(BaseModel):
    """Выданная пара токенов."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105 — название схемы, не секрет
    expires_in: int = Field(description="Время жизни access-токена в секундах")


class MeOut(BaseModel):
    """Профиль текущего пользователя."""

    id: UUID
    email: EmailStr
    full_name: str
    is_active: bool
    roles: list[str]
