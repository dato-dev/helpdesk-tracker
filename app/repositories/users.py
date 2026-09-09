"""Доступ к данным пользователей и ролей."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select

from app.db.models import Role, User, UserRole

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


async def get(db: AsyncSession, user_id: UUID) -> User | None:
    """Найти пользователя по идентификатору."""
    return await db.get(User, user_id)


async def get_by_email(db: AsyncSession, email: str) -> User | None:
    """Найти пользователя по адресу электронной почты."""
    rows = await db.execute(select(User).where(User.email == email))
    return rows.scalars().first()


async def paginate(db: AsyncSession, *, limit: int, offset: int) -> tuple[list[User], int]:
    """Вернуть страницу пользователей и их общее число."""
    total = await db.scalar(select(func.count()).select_from(User))
    rows = await db.execute(
        select(User).order_by(User.created_at.desc(), User.id).offset(offset).limit(limit)
    )
    return list(rows.scalars().all()), int(total or 0)


async def role_names(db: AsyncSession, user_id: UUID) -> set[str]:
    """Вернуть имена ролей пользователя."""
    rows = await db.execute(
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user_id)
    )
    return set(rows.scalars().all())


async def get_role_by_name(db: AsyncSession, name: str) -> Role | None:
    """Найти роль по имени."""
    rows = await db.execute(select(Role).where(Role.name == name))
    return rows.scalars().first()


async def list_roles(db: AsyncSession) -> list[Role]:
    """Вернуть справочник ролей. Он фиксированного размера и не пагинируется."""
    rows = await db.execute(select(Role).order_by(Role.id))
    return list(rows.scalars().all())


async def get_role(db: AsyncSession, role_id: int) -> Role | None:
    """Найти роль по идентификатору."""
    return await db.get(Role, role_id)


async def list_user_roles(db: AsyncSession, user_id: UUID) -> list[UserRole]:
    """Вернуть связи пользователя с ролями."""
    rows = await db.execute(select(UserRole).where(UserRole.user_id == user_id))
    return list(rows.scalars().all())


async def get_user_role(db: AsyncSession, user_id: UUID, role_id: int) -> UserRole | None:
    """Найти конкретную связь пользователя и роли."""
    rows = await db.execute(
        select(UserRole).where(UserRole.user_id == user_id, UserRole.role_id == role_id)
    )
    return rows.scalars().first()
