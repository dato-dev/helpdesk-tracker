"""Команды поддержки и их состав.

Команда — очередь, в которую попадают заявки категории. Чтение доступно
сотрудникам: агент должен видеть, куда уходят заявки его направления. Изменение —
только администратору.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status

from app.core.deps import AdminDep, DbDep, PaginationDep, StaffDep
from app.repositories import teams as repo
from app.schemas.common import Page
from app.schemas.teams import TeamIn, TeamMemberIn, TeamMemberOut, TeamOut, TeamUpdate
from app.services import teams as service

router = APIRouter()


@router.get("/", response_model=Page[TeamOut], operation_id="listTeams", summary="Список команд")
async def list_teams(db: DbDep, page: PaginationDep, _: StaffDep) -> Page[TeamOut]:
    """Вернуть страницу команд поддержки."""
    items, total = await repo.paginate(db, limit=page.limit, offset=page.offset)
    return Page[TeamOut](
        items=[TeamOut.model_validate(item) for item in items],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/",
    response_model=TeamOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createTeam",
    summary="Создать команду",
)
async def create_team(payload: TeamIn, db: DbDep, _: AdminDep) -> TeamOut:
    """Создать команду поддержки."""
    return TeamOut.model_validate(await service.create(db, payload))


@router.get(
    "/{team_id}",
    response_model=TeamOut,
    operation_id="getTeam",
    summary="Команда по идентификатору",
)
async def get_team(team_id: int, db: DbDep, _: StaffDep) -> TeamOut:
    """Вернуть команду."""
    return TeamOut.model_validate(await service.get_or_404(db, team_id))


@router.patch(
    "/{team_id}", response_model=TeamOut, operation_id="updateTeam", summary="Изменить команду"
)
async def update_team(team_id: int, payload: TeamUpdate, db: DbDep, _: AdminDep) -> TeamOut:
    """Изменить команду."""
    return TeamOut.model_validate(await service.update(db, team_id, payload))


@router.delete(
    "/{team_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteTeam",
    summary="Удалить команду",
)
async def delete_team(team_id: int, db: DbDep, _: AdminDep) -> None:
    """Удалить команду. Её заявки возвращаются в общую очередь."""
    await service.delete(db, team_id)


@router.get(
    "/{team_id}/members",
    response_model=list[TeamMemberOut],
    operation_id="listTeamMembers",
    summary="Состав команды",
)
async def list_members(team_id: int, db: DbDep, _: StaffDep) -> list[TeamMemberOut]:
    """Вернуть участников команды.

    Справочник фиксированного размера: команда из сотен человек перестаёт быть
    очередью, поэтому пагинация здесь избыточна.
    """
    return [
        TeamMemberOut(
            user_id=member.user_id,
            full_name=member.user.full_name,
            email=member.user.email,
            created_at=member.created_at,
        )
        for member in await service.members(db, team_id)
    ]


@router.post(
    "/{team_id}/members",
    response_model=TeamMemberOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="addTeamMember",
    summary="Включить сотрудника в команду",
)
async def add_member(team_id: int, payload: TeamMemberIn, db: DbDep, _: AdminDep) -> TeamMemberOut:
    """Включить сотрудника в команду."""
    member = await service.add_member(db, team_id, payload.user_id)
    found = next(item for item in await repo.members(db, team_id) if item.user_id == member.user_id)
    return TeamMemberOut(
        user_id=found.user_id,
        full_name=found.user.full_name,
        email=found.user.email,
        created_at=found.created_at,
    )


@router.delete(
    "/{team_id}/members/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="removeTeamMember",
    summary="Исключить сотрудника из команды",
)
async def remove_member(team_id: int, user_id: UUID, db: DbDep, _: AdminDep) -> None:
    """Исключить сотрудника из команды. Его заявки остаются за ним."""
    await service.remove_member(db, team_id, user_id)
