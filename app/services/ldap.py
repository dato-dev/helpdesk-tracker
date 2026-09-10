"""Вход через каталог LDAP и синхронизация с ним.

Разделение то же, что и с OIDC: каталог отвечает за то, кто вы и в каких вы
группах, система — за то, что вам доступно. Проверку пароля выполняет сам
каталог привязкой (bind); собственного сравнения хэшей здесь нет и быть не
должно — оно обошло бы и политику паролей организации, и её блокировки, и её
журнал неудачных попыток.

Учётная запись, отключённая у нас, не входит через каталог, даже если там она
активна: право доступа определяем мы.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.core.clock import utcnow
from app.core.config import settings
from app.core.errors import AuthenticationError
from app.integrations.ldap import DirectoryUser, LdapAuthError, LdapClient, LdapError
from app.repositories import identity as repo
from app.services import identity as identity_service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db.models import IdentityProvider, LdapDirectory, User


@dataclass(frozen=True, slots=True)
class SyncReport:
    """Итог обхода каталога."""

    provider_code: str
    seen: int = 0
    linked: int = 0
    deactivated: int = 0
    failed: str | None = None


def build_client(directory: LdapDirectory) -> LdapClient:
    """Собрать клиент каталога по его настройкам."""
    return LdapClient(directory, allow_insecure=settings.LDAP_ALLOW_INSECURE)


def to_claims(provider: IdentityProvider, found: DirectoryUser) -> dict[str, Any]:
    """Привести запись каталога к тому же виду, что и содержимое ``id_token``.

    Так сопоставление личности с учётной записью остаётся одним на оба
    источника (``services.identity.resolve_user``): различаются способы
    убедиться, кто перед нами, а правила заведения записи и выдачи ролей — нет.

    ``email_verified`` выставляется всегда: адрес взят из корпоративного
    каталога, а не введён самим человеком, — подтверждать тут нечего.
    """
    return {
        "sub": found.subject,
        "email": found.email,
        "email_verified": True,
        "name": found.full_name,
        provider.group_claim: list(found.groups),
    }


async def authenticate(db: AsyncSession, login: str, password: str) -> User | None:
    """Попробовать войти через настроенные каталоги.

    ``None`` означает «ни один каталог этого человека не знает» — тогда решение
    остаётся за локальным паролем. Отказ конкретного каталога, знающего
    пользователя, прерывает вход: перебирать дальше значило бы разрешить вход
    по учётным данным из другого каталога.
    """
    for provider in await repo.list_ldap(db):
        directory = provider.directory
        if directory is None:  # pragma: no cover — гарантируется выборкой
            continue

        client = build_client(directory)
        try:
            found = await client.authenticate(login, password)
        except LdapAuthError as exc:
            # Каталог знает адрес, но отверг учётные данные либо запись
            # отключена. Идти в следующий каталог нельзя.
            logger.info("Каталог {code} отклонил вход: {reason}", code=provider.code, reason=exc)
            raise AuthenticationError("Неверный email или пароль") from exc
        except LdapError as exc:
            # Недоступность каталога не должна закрывать вход остальным: у
            # локальных учётных записей свой пароль, у другого каталога — своя
            # доступность.
            logger.warning("Каталог {code} недоступен: {reason}", code=provider.code, reason=exc)
            continue
        finally:
            await client.aclose()

        logger.info("Вход через каталог {code}", code=provider.code)
        return await identity_service.resolve_user(db, provider, to_claims(provider, found))

    return None


async def sync_directory(db: AsyncSession, provider: IdentityProvider) -> SyncReport:
    """Свести состав учётных записей и ролей с содержимым каталога.

    Нужна потому, что вход — событие редкое: сотрудник, уволенный в понедельник,
    иначе сохранял бы доступ до своей следующей попытки войти, то есть навсегда.

    Записи, пропавшие из каталога или отключённые в нём, деактивируются у нас.
    Обратное неверно: включать обратно синхронизация не станет — отключение в
    системе может быть решением администратора, а не следствием каталога.
    """
    directory = provider.directory
    if directory is None:  # pragma: no cover — гарантируется выборкой
        return SyncReport(provider_code=provider.code, failed="настройки каталога отсутствуют")

    client = build_client(directory)
    try:
        entries = await client.list_users()
    except LdapError as exc:
        logger.warning(
            "Синхронизация {code} не выполнена: {reason}", code=provider.code, reason=exc
        )
        return SyncReport(provider_code=provider.code, failed=str(exc))
    finally:
        await client.aclose()

    linked = 0
    present: set[str] = set()
    for entry in entries:
        present.add(entry.subject)
        if entry.email is None:
            continue
        if await _refresh(db, provider, entry):
            linked += 1

    deactivated = await _deactivate_missing(db, provider, present)

    directory.last_sync_at = utcnow()
    await db.commit()

    logger.info(
        "Каталог {code}: записей {seen}, обновлено {linked}, отключено {deactivated}",
        code=provider.code,
        seen=len(entries),
        linked=linked,
        deactivated=deactivated,
    )
    return SyncReport(
        provider_code=provider.code,
        seen=len(entries),
        linked=linked,
        deactivated=deactivated,
    )


async def _refresh(db: AsyncSession, provider: IdentityProvider, entry: DirectoryUser) -> bool:
    """Обновить роли уже связанной записи.

    Синхронизация не заводит новых пользователей: каталог организации содержит
    всех сотрудников, а система нужна не всем. Учётная запись появляется при
    первом входе — тогда человек и обозначил намерение ею пользоваться.
    """
    identity = await repo.get_identity(db, provider.id, entry.subject)
    if identity is None:
        return False

    user = identity.user
    if entry.disabled:
        if user.is_active:
            user.is_active = False
            logger.info(
                "Запись {user_id} отключена: отключена в каталоге {code}",
                user_id=str(user.id),
                code=provider.code,
            )
        return True

    identity.email = entry.email or identity.email
    if provider.sync_roles:
        await identity_service.sync_roles(db, provider, user, list(entry.groups))
    return True


async def _deactivate_missing(
    db: AsyncSession, provider: IdentityProvider, present: set[str]
) -> int:
    """Отключить записи, исчезнувшие из каталога.

    Исчезновение из выборки — это и есть увольнение: администратор каталога
    удаляет учётную запись либо переносит её в подразделение, не попадающее под
    поисковый фильтр.
    """
    deactivated = 0
    for identity in await repo.list_identities_for_provider(db, provider.id):
        if identity.subject in present or not identity.user.is_active:
            continue
        identity.user.is_active = False
        deactivated += 1
        logger.info(
            "Запись {user_id} отключена: исчезла из каталога {code}",
            user_id=str(identity.user_id),
            code=provider.code,
        )
    return deactivated
