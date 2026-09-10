"""Доступ к данным команд поддержки и их состава."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.db.models import Team, TeamMember, Ticket, User
from app.domain.routing import AgentLoad

if TYPE_CHECKING:
    from collections.abc import Collection
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


async def get(db: AsyncSession, team_id: int) -> Team | None:
    """Найти команду по идентификатору."""
    return await db.get(Team, team_id)


async def get_by_code(db: AsyncSession, code: str) -> Team | None:
    """Найти команду по коду."""
    rows = await db.execute(select(Team).where(Team.code == code))
    return rows.scalars().first()


async def paginate(db: AsyncSession, *, limit: int, offset: int) -> tuple[list[Team], int]:
    """Вернуть страницу команд и их общее число."""
    total = await db.scalar(select(func.count()).select_from(Team))
    rows = await db.execute(select(Team).order_by(Team.name).offset(offset).limit(limit))
    return list(rows.scalars().all()), int(total or 0)


async def members(db: AsyncSession, team_id: int) -> list[TeamMember]:
    """Вернуть состав команды вместе с учётными записями."""
    rows = await db.execute(
        select(TeamMember)
        .where(TeamMember.team_id == team_id)
        .options(selectinload(TeamMember.user))
        .join(User, User.id == TeamMember.user_id)
        .order_by(User.full_name)
    )
    return list(rows.scalars().all())


async def get_member(db: AsyncSession, team_id: int, user_id: UUID) -> TeamMember | None:
    """Найти запись о членстве."""
    rows = await db.execute(
        select(TeamMember).where(TeamMember.team_id == team_id, TeamMember.user_id == user_id)
    )
    return rows.scalars().first()


async def agent_loads(
    db: AsyncSession, team_id: int, *, closed_status_ids: Collection[int]
) -> list[AgentLoad]:
    """Вернуть загрузку активных участников команды.

    Загрузка — число незакрытых заявок, назначенных сотруднику, по всем
    командам сразу: человек, разрывающийся между двумя направлениями, свободнее
    от этого не становится.

    ``LEFT JOIN``, а не ``JOIN``: сотрудник без единой заявки обязан попасть в
    выборку с нулём — именно он и должен получить следующую.
    """
    workload = (
        select(Ticket.assignee_id.label("user_id"), func.count(Ticket.id).label("open_tickets"))
        .where(Ticket.assignee_id.isnot(None), Ticket.status_id.notin_(closed_status_ids))
        .group_by(Ticket.assignee_id)
        .subquery()
    )
    rows = await db.execute(
        select(TeamMember.user_id, func.coalesce(workload.c.open_tickets, 0))
        .join(User, User.id == TeamMember.user_id)
        .outerjoin(workload, workload.c.user_id == TeamMember.user_id)
        .where(TeamMember.team_id == team_id, User.is_active.is_(True))
    )
    return [AgentLoad(user_id=user_id, open_tickets=int(count)) for user_id, count in rows.all()]
