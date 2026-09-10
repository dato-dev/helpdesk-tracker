"""Настройка внешних источников личности.

Раздел целиком закрыт ролью администратора: провайдер решает, кто и с какими
правами входит в систему, и заводить его вправе не всякий сотрудник.
"""

from __future__ import annotations

from fastapi import APIRouter, status

from app.core.deps import AdminDep, DbDep, OidcDep, PaginationDep, ValkeyDep
from app.core.errors import RuleViolationError
from app.integrations.oidc import OidcError
from app.repositories import identity as repo
from app.schemas.common import Page
from app.schemas.identity import ProviderIn, ProviderOut, ProviderUpdate, SyncReportOut
from app.services import providers as service

router = APIRouter()


async def _out(db: DbDep, provider_id: int) -> ProviderOut:
    """Собрать ответ по провайдеру вместе с числом связанных записей."""
    provider = await service.get_or_404(db, provider_id)
    linked = await repo.count_for_provider(db, provider_id)
    return ProviderOut(**service.to_out(provider, linked))


@router.get(
    "/",
    response_model=Page[ProviderOut],
    operation_id="listIdentityProviders",
    summary="Список провайдеров",
)
async def list_providers(db: DbDep, page: PaginationDep, _: AdminDep) -> Page[ProviderOut]:
    """Вернуть страницу настроенных провайдеров. Секреты не возвращаются."""
    items, total = await repo.paginate(db, limit=page.limit, offset=page.offset)
    return Page[ProviderOut](
        items=[
            ProviderOut(**service.to_out(item, await repo.count_for_provider(db, item.id)))
            for item in items
        ],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/",
    response_model=ProviderOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="createIdentityProvider",
    summary="Завести провайдера",
)
async def create_provider(payload: ProviderIn, db: DbDep, _: AdminDep) -> ProviderOut:
    """Завести внешний источник личности.

    Секрет клиента принимается, но обратно не отдаётся ни разу: он нужен для
    обмена кода и потому хранится открытым — тем важнее, чтобы наружу он не
    уходил. Забытый секрет заменяется новым здесь же.
    """
    created = await service.create(db, payload)
    return await _out(db, created.id)


@router.get(
    "/{provider_id}",
    response_model=ProviderOut,
    operation_id="getIdentityProvider",
    summary="Провайдер по идентификатору",
)
async def get_provider(provider_id: int, db: DbDep, _: AdminDep) -> ProviderOut:
    """Вернуть настройки провайдера."""
    return await _out(db, provider_id)


@router.patch(
    "/{provider_id}",
    response_model=ProviderOut,
    operation_id="updateIdentityProvider",
    summary="Изменить провайдера",
)
async def update_provider(
    provider_id: int, payload: ProviderUpdate, db: DbDep, valkey: ValkeyDep, _: AdminDep
) -> ProviderOut:
    """Изменить настройки. Кэш адресов и ключей сбрасывается сразу."""
    await service.update(db, valkey, provider_id, payload)
    return await _out(db, provider_id)


@router.post(
    "/{provider_id}/check",
    response_model=dict[str, str],
    operation_id="checkIdentityProvider",
    summary="Проверить связь с источником",
)
async def check_provider(
    provider_id: int, db: DbDep, valkey: ValkeyDep, oidc: OidcDep, _: AdminDep
) -> dict[str, str]:
    """Обратиться к источнику и вернуть то, что он о себе сообщил.

    Для OIDC это адреса из документа конфигурации, для каталога — параметры
    соединения и число найденных записей. Проверка при настройке: опечатка в
    адресе иначе обнаружится только первым живым пользователем, который не смог
    войти.
    """
    try:
        return await service.check_connection(db, valkey, oidc, provider_id)
    except OidcError as exc:
        raise RuleViolationError(str(exc)) from exc


@router.post(
    "/{provider_id}/sync",
    response_model=SyncReportOut,
    operation_id="syncIdentityProvider",
    summary="Синхронизировать каталог",
)
async def sync_provider(provider_id: int, db: DbDep, _: AdminDep) -> SyncReportOut:
    """Свести состав учётных записей и ролей с содержимым каталога прямо сейчас.

    Тот же проход, что выполняет воркер по расписанию. Нужен при настройке:
    ждать очередного прохода, чтобы проверить фильтр и правила ролей, значит
    настраивать вслепую.
    """
    report = await service.sync_now(db, provider_id)
    return SyncReportOut(
        provider_code=report.provider_code,
        seen=report.seen,
        linked=report.linked,
        deactivated=report.deactivated,
        failed=report.failed,
    )


@router.delete(
    "/{provider_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="deleteIdentityProvider",
    summary="Удалить провайдера",
)
async def delete_provider(provider_id: int, db: DbDep, valkey: ValkeyDep, _: AdminDep) -> None:
    """Удалить провайдера и связи с ним. Учётные записи остаются."""
    await service.delete(db, valkey, provider_id)
