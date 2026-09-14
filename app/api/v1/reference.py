"""Справочники: категории, статусы, приоритеты, политики SLA.

Чтение доступно любому аутентифицированному пользователю, изменение — только
администратору.
"""

from __future__ import annotations

from fastapi import APIRouter, status

from app.core.deps import AdminDep, CurrentUserDep, DbDep, ValkeyDep
from app.core.errors import ConflictError, NotFoundError, RuleViolationError
from app.db.models import Category, SLAPolicy, TicketStatus
from app.domain.tickets import TicketStatusCode
from app.repositories import calendars as calendars_repo
from app.repositories import reference as repo
from app.schemas.reference import (
    CategoryIn,
    CategoryOut,
    PriorityOut,
    SLAIn,
    SLAOut,
    StatusIn,
    StatusOut,
)
from app.services import reference as cache

categories = APIRouter()
statuses = APIRouter()
priorities = APIRouter()
sla = APIRouter()


# --- Категории ------------------------------------------------------------- #


@categories.get(
    "/", response_model=list[CategoryOut], operation_id="listCategories", summary="Категории"
)
async def list_categories(db: DbDep, valkey: ValkeyDep, _: CurrentUserDep) -> list[CategoryOut]:
    """Вернуть все категории."""
    return await cache.list_categories(db, valkey)


@categories.post(
    "/",
    response_model=CategoryOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createCategory",
    summary="Создать категорию",
)
async def create_category(
    payload: CategoryIn, db: DbDep, _: AdminDep, valkey: ValkeyDep
) -> CategoryOut:
    """Создать категорию."""
    if await repo.get_category_by_name(db, payload.name) is not None:
        raise ConflictError("Категория с таким именем уже существует")
    if payload.parent_id is not None and await repo.get_category(db, payload.parent_id) is None:
        raise RuleViolationError("Указана несуществующая родительская категория")
    created = await repo.persist(db, Category(**payload.model_dump()))
    await cache.invalidate(valkey, cache.KEY_CATEGORIES)
    return CategoryOut.model_validate(created)


@categories.patch(
    "/{category_id}",
    response_model=CategoryOut,
    operation_id="updateCategory",
    summary="Изменить категорию",
)
async def update_category(
    category_id: int, payload: CategoryIn, db: DbDep, valkey: ValkeyDep, _: AdminDep
) -> CategoryOut:
    """Изменить категорию."""
    category = await repo.get_category(db, category_id)
    if category is None:
        raise NotFoundError("Категория не найдена")
    if payload.parent_id == category_id:
        raise RuleViolationError("Категория не может быть родителем самой себе")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(category, field, value)
    updated = await repo.commit(db, category)
    await cache.invalidate(valkey, cache.KEY_CATEGORIES)
    return CategoryOut.model_validate(updated)


@categories.delete(
    "/{category_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteCategory",
    summary="Удалить категорию",
)
async def delete_category(category_id: int, db: DbDep, _: AdminDep, valkey: ValkeyDep) -> None:
    """Удалить категорию."""
    category = await repo.get_category(db, category_id)
    if category is None:
        raise NotFoundError("Категория не найдена")
    await repo.delete(db, category)
    await cache.invalidate(valkey, cache.KEY_CATEGORIES)


# --- Статусы --------------------------------------------------------------- #


@statuses.get(
    "/", response_model=list[StatusOut], operation_id="listStatuses", summary="Статусы заявок"
)
async def list_statuses(db: DbDep, valkey: ValkeyDep, _: CurrentUserDep) -> list[StatusOut]:
    """Вернуть все статусы."""
    return await cache.list_statuses(db, valkey)


@statuses.post(
    "/",
    response_model=StatusOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createStatus",
    summary="Создать статус",
)
async def create_status(payload: StatusIn, db: DbDep, _: AdminDep, valkey: ValkeyDep) -> StatusOut:
    """Создать статус.

    Код должен быть описан в модели переходов: иначе заявка, попавшая в такой
    статус, не сможет из него выйти.
    """
    if payload.code not in set(TicketStatusCode):
        known = ", ".join(sorted(TicketStatusCode))
        raise RuleViolationError(
            f"Код '{payload.code}' не описан в модели переходов. Допустимы: {known}"
        )
    if await repo.get_status_by_code(db, payload.code) is not None:
        raise ConflictError("Статус с таким кодом уже существует")
    created = await repo.persist(db, TicketStatus(code=payload.code, name=payload.name))
    await cache.invalidate(valkey, cache.KEY_STATUSES)
    return StatusOut.model_validate(created)


@statuses.patch(
    "/{status_id}",
    response_model=StatusOut,
    operation_id="updateStatus",
    summary="Переименовать статус",
)
async def update_status(
    status_id: int, payload: StatusIn, db: DbDep, _: AdminDep, valkey: ValkeyDep
) -> StatusOut:
    """Изменить название статуса.

    Код не меняется: на него завязана модель переходов, а у заявок уже
    проставлен соответствующий ``status_id``.
    """
    found = await repo.get_status(db, status_id)
    if found is None:
        raise NotFoundError("Статус не найден")
    if payload.code != found.code:
        raise RuleViolationError("Код статуса менять нельзя: на него опирается модель переходов")
    found.name = payload.name
    updated = await repo.commit(db, found)
    await cache.invalidate(valkey, cache.KEY_STATUSES)
    return StatusOut.model_validate(updated)


# --- Приоритеты ------------------------------------------------------------ #


@priorities.get(
    "/", response_model=list[PriorityOut], operation_id="listPriorities", summary="Приоритеты"
)
async def list_priorities(db: DbDep, valkey: ValkeyDep, _: CurrentUserDep) -> list[PriorityOut]:
    """Вернуть все приоритеты."""
    return await cache.list_priorities(db, valkey)


# --- Политики SLA ---------------------------------------------------------- #


@sla.get("/", response_model=list[SLAOut], operation_id="listSlaPolicies", summary="Политики SLA")
async def list_sla(db: DbDep, valkey: ValkeyDep, _: CurrentUserDep) -> list[SLAOut]:
    """Вернуть все политики SLA."""
    return await cache.list_sla(db, valkey)


async def _check_calendar(db: DbDep, calendar_id: int | None) -> None:
    """Убедиться, что указанный рабочий календарь существует (M15).

    Проверка явная, а не через внешний ключ: отказ базы пришёл бы пятисотым
    ответом, а причина — обычная опечатка администратора.
    """
    if calendar_id is None:
        return
    if await calendars_repo.get(db, calendar_id) is None:
        raise RuleViolationError("Указан несуществующий рабочий календарь")


@sla.post(
    "/",
    response_model=SLAOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createSlaPolicy",
    summary="Создать политику SLA",
)
async def create_sla(payload: SLAIn, db: DbDep, _: AdminDep, valkey: ValkeyDep) -> SLAOut:
    """Создать политику SLA."""
    if await repo.get_sla_by_name(db, payload.name) is not None:
        raise ConflictError("Политика с таким именем уже существует")
    if payload.resolution_mins < payload.first_response_mins:
        raise RuleViolationError("Срок решения не может быть раньше срока первого ответа")
    await _check_calendar(db, payload.calendar_id)
    created = await repo.persist(db, SLAPolicy(**payload.model_dump()))
    await cache.invalidate(valkey, cache.KEY_SLA)
    return SLAOut.model_validate(created)


@sla.patch(
    "/{sla_id}", response_model=SLAOut, operation_id="updateSlaPolicy", summary="Изменить политику"
)
async def update_sla(
    sla_id: int, payload: SLAIn, db: DbDep, _: AdminDep, valkey: ValkeyDep
) -> SLAOut:
    """Изменить политику SLA."""
    policy = await repo.get_sla(db, sla_id)
    if policy is None:
        raise NotFoundError("Политика SLA не найдена")
    if payload.resolution_mins < payload.first_response_mins:
        raise RuleViolationError("Срок решения не может быть раньше срока первого ответа")
    await _check_calendar(db, payload.calendar_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(policy, field, value)
    updated = await repo.commit(db, policy)
    await cache.invalidate(valkey, cache.KEY_SLA)
    return SLAOut.model_validate(updated)


@sla.delete(
    "/{sla_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteSlaPolicy",
    summary="Удалить политику",
)
async def delete_sla(sla_id: int, db: DbDep, _: AdminDep, valkey: ValkeyDep) -> None:
    """Удалить политику SLA."""
    policy = await repo.get_sla(db, sla_id)
    if policy is None:
        raise NotFoundError("Политика SLA не найдена")
    await repo.delete(db, policy)
    await cache.invalidate(valkey, cache.KEY_SLA)
