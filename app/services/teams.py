"""Команды поддержки: состав и правила работы с ним."""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from app.core.errors import ConflictError, NotFoundError, RuleViolationError
from app.db.models import Team, TeamMember
from app.repositories import teams as repo
from app.repositories import users as users_repo

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.schemas.teams import TeamIn, TeamUpdate

# Кого можно включить в команду поддержки. Заявитель в очереди исполнителей
# оказаться не должен: он не сможет ни увидеть чужую заявку, ни работать с ней.
_ELIGIBLE_ROLES = frozenset({"admin", "agent"})


async def get_or_404(db: AsyncSession, team_id: int) -> Team:
    """Найти команду или сообщить, что её нет."""
    team = await repo.get(db, team_id)
    if team is None:
        raise NotFoundError("Команда не найдена")
    return team


async def create(db: AsyncSession, payload: TeamIn) -> Team:
    """Создать команду."""
    if await repo.get_by_code(db, payload.code) is not None:
        raise ConflictError("Команда с таким кодом уже существует")

    team = Team(**payload.model_dump())
    db.add(team)
    await db.commit()
    await db.refresh(team)
    logger.info("Создана команда {code}", code=team.code)
    return team


async def update(db: AsyncSession, team_id: int, payload: TeamUpdate) -> Team:
    """Изменить команду."""
    team = await get_or_404(db, team_id)
    changes = payload.model_dump(exclude_unset=True)

    new_code = changes.get("code")
    if new_code is not None and new_code != team.code:
        existing = await repo.get_by_code(db, new_code)
        if existing is not None:
            raise ConflictError("Команда с таким кодом уже существует")

    for field, value in changes.items():
        setattr(team, field, value)
    await db.commit()
    await db.refresh(team)
    return team


async def delete(db: AsyncSession, team_id: int) -> None:
    """Удалить команду.

    Заявки при этом не теряются: внешний ключ объявлен с ``ON DELETE SET NULL``,
    и они возвращаются в общую очередь.
    """
    team = await get_or_404(db, team_id)
    await db.delete(team)
    await db.commit()


async def members(db: AsyncSession, team_id: int) -> list[TeamMember]:
    """Вернуть состав команды."""
    await get_or_404(db, team_id)
    return await repo.members(db, team_id)


async def add_member(db: AsyncSession, team_id: int, user_id: UUID) -> TeamMember:
    """Включить сотрудника в команду."""
    await get_or_404(db, team_id)

    user = await users_repo.get(db, user_id)
    if user is None or not user.is_active:
        raise NotFoundError("Пользователь не найден")
    if not (await users_repo.role_names(db, user_id) & _ELIGIBLE_ROLES):
        raise RuleViolationError("В команду поддержки включаются только сотрудники")
    if await repo.get_member(db, team_id, user_id) is not None:
        raise ConflictError("Пользователь уже состоит в команде")

    member = TeamMember(team_id=team_id, user_id=user_id)
    db.add(member)
    await db.commit()
    logger.info("Команда {team_id}: добавлен участник {user_id}", team_id=team_id, user_id=user_id)
    return member


async def remove_member(db: AsyncSession, team_id: int, user_id: UUID) -> None:
    """Исключить сотрудника из команды.

    Назначенные ему заявки остаются за ним: снимать исполнителя автоматически
    означало бы разом обезличить десятки заявок в работе.
    """
    member = await repo.get_member(db, team_id, user_id)
    if member is None:
        raise NotFoundError("Пользователь не состоит в команде")
    await db.delete(member)
    await db.commit()
