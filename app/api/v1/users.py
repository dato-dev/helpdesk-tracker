"""Пользователи и их роли.

Создание учётной записи — в ``POST /api/v1/auth/register``: публичный
``POST /users/`` позволял заводить пользователей в обход парольной политики
(SEC-08).
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status

from app.core.deps import ROLE_ADMIN, AdminDep, CurrentUserDep, DbDep, PaginationDep, StaffDep
from app.core.errors import ConflictError, NotFoundError, PermissionDeniedError, RuleViolationError
from app.db.models import UserRole
from app.repositories import users as users_repo
from app.schemas.common import Page
from app.schemas.users import RoleOut, UserOut, UserRoleIn, UserRoleOut

router = APIRouter()

# Справочник ролей смонтирован отдельно: под /users/ путь "/{user_id}" уже занят,
# а сам справочник к конкретному пользователю не относится.
roles = APIRouter()


@router.get(
    "/",
    response_model=Page[UserOut],
    operation_id="listUsers",
    summary="Список пользователей",
)
async def list_users(db: DbDep, page: PaginationDep, _: StaffDep) -> Page[UserOut]:
    """Вернуть страницу пользователей.

    Доступен только сотрудникам: раньше полный список отдавался анониму и
    служил готовым словарём адресов для перебора паролей (SEC-01, SEC-06).
    """
    items, total = await users_repo.paginate(db, limit=page.limit, offset=page.offset)
    return Page[UserOut](
        items=[UserOut.model_validate(item) for item in items],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/{user_id}",
    response_model=UserOut,
    operation_id="getUser",
    summary="Профиль пользователя",
)
async def get_user(user_id: UUID, db: DbDep, user: CurrentUserDep) -> UserOut:
    """Вернуть профиль. Обычный пользователь видит только собственную запись."""
    if user_id != user.id and not user.is_staff:
        raise PermissionDeniedError("Недостаточно прав")
    found = await users_repo.get(db, user_id)
    if found is None:
        raise NotFoundError("Пользователь не найден")
    return UserOut.model_validate(found)


@router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deactivateUser",
    summary="Отключить учётную запись",
)
async def deactivate_user(user_id: UUID, db: DbDep, admin: AdminDep) -> None:
    """Отключить учётную запись.

    Мягкое отключение вместо удаления: на пользователя ссылаются заявки и
    комментарии, а история должна сохранять авторство (DATA-07).
    """
    found = await users_repo.get(db, user_id)
    if found is None:
        raise NotFoundError("Пользователь не найден")
    if found.id == admin.id:
        raise RuleViolationError("Нельзя отключить собственную запись")
    found.is_active = False
    await db.commit()


@router.get(
    "/{user_id}/roles",
    response_model=list[UserRoleOut],
    operation_id="listUserRoles",
    summary="Роли пользователя",
)
async def list_user_roles(user_id: UUID, db: DbDep, _: AdminDep) -> list[UserRoleOut]:
    """Вернуть роли пользователя."""
    if await users_repo.get(db, user_id) is None:
        raise NotFoundError("Пользователь не найден")
    links = await users_repo.list_user_roles(db, user_id)
    return [UserRoleOut.model_validate(link) for link in links]


@router.post(
    "/{user_id}/roles",
    response_model=UserRoleOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="grantUserRole",
    summary="Назначить роль",
)
async def grant_user_role(
    user_id: UUID, payload: UserRoleIn, db: DbDep, _: AdminDep
) -> UserRoleOut:
    """Назначить пользователю роль."""
    if await users_repo.get(db, user_id) is None:
        raise NotFoundError("Пользователь не найден")
    if await users_repo.get_role(db, payload.role_id) is None:
        raise RuleViolationError("Указана несуществующая роль")
    if await users_repo.get_user_role(db, user_id, payload.role_id) is not None:
        raise ConflictError("Роль уже назначена")

    link = UserRole(user_id=user_id, role_id=payload.role_id)
    db.add(link)
    await db.commit()
    await db.refresh(link)
    return UserRoleOut.model_validate(link)


@router.delete(
    "/{user_id}/roles/{role_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="revokeUserRole",
    summary="Снять роль",
)
async def revoke_user_role(user_id: UUID, role_id: int, db: DbDep, admin: AdminDep) -> None:
    """Снять роль с пользователя."""
    link = await users_repo.get_user_role(db, user_id, role_id)
    if link is None:
        raise NotFoundError("Роль не назначена")

    # Администратор, снявший роль сам с себя, потеряет доступ к этому эндпоинту
    # и вернуть её уже не сможет.
    role = await users_repo.get_role(db, role_id)
    if user_id == admin.id and role is not None and role.name == ROLE_ADMIN:
        raise RuleViolationError("Нельзя снять роль администратора с самого себя")

    await db.delete(link)
    await db.commit()


@roles.get(
    "/",
    response_model=list[RoleOut],
    operation_id="listRoles",
    summary="Справочник ролей",
)
async def list_roles(db: DbDep, _: AdminDep) -> list[RoleOut]:
    """Вернуть все роли системы.

    Нужен админ-панели: ``GET /users/{id}/roles`` отдаёт только идентификаторы,
    и без справочника показать их названия нечем.
    """
    return [RoleOut.model_validate(role) for role in await users_repo.list_roles(db)]
