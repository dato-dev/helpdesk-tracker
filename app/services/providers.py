"""Управление настройками внешних источников личности.

Отделено от самого входа (``services.sso``, ``services.ldap``): вход происходит
десятки раз в минуту, настройка — раз в квартал, и смешивать их в одном модуле
незачем.

Секреты — ``client_secret`` у OIDC и пароль служебной записи у LDAP — принимаются
и заменяются, но не возвращаются. Обмен кода и привязка к каталогу требуют самих
секретов, а не их необратимых преобразований, поэтому в базе они лежат
открытыми: тем важнее, чтобы наружу они не уходили ни разу.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from loguru import logger

from app.core.config import settings
from app.core.errors import ConflictError, NotFoundError, RuleViolationError
from app.db.models import IdentityProvider, LdapDirectory
from app.domain.identity import ProviderKind
from app.domain.ldap import TlsMode
from app.integrations.ldap import LdapClient, LdapError
from app.repositories import identity as repo

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.integrations.oidc import OidcClient
    from app.schemas.identity import LdapSettingsIn, ProviderIn, ProviderUpdate

# Общие поля, одинаковые для любого источника личности.
_COMMON_FIELDS = (
    "name",
    "is_active",
    "group_claim",
    "default_role",
    "sync_roles",
    "allow_jit",
    "allow_link_by_email",
    "email_domains",
)


async def get_or_404(db: AsyncSession, provider_id: int) -> IdentityProvider:
    """Найти провайдера вместе с настройками подключения."""
    provider = await repo.get_with_directory(db, provider_id)
    if provider is None:
        raise NotFoundError("Провайдер не найден")
    return provider


def _check_https(url: str, what: str) -> None:
    """Проверить, что по адресу допустимо обращаться.

    По нему уходят секрет клиента и код авторизации, обмен которого даёт доступ
    к учётной записи. Незащищённый канал сводит на нет и PKCE, и подпись токена.
    """
    allowed = {"http", "https"} if settings.OIDC_ALLOW_INSECURE else {"https"}
    scheme = url.split(":", 1)[0]
    if scheme not in allowed:
        raise RuleViolationError(
            f"{what}: схема '{scheme}' недопустима; разрешены: {sorted(allowed)}"
        )


def _check_directory(payload: LdapSettingsIn) -> None:
    """Проверить настройки каталога до сохранения.

    Опечатка в адресе иначе обнаруживается первым живым пользователем, который
    не смог войти, — а не администратором, который её сделал.
    """
    scheme = payload.server_uri.split(":", 1)[0].lower()
    expected = "ldaps" if payload.tls_mode is TlsMode.LDAPS else "ldap"
    if scheme != expected:
        raise RuleViolationError(
            f"Режим {payload.tls_mode} требует адреса {expected}://, получен '{scheme}://'"
        )
    if not payload.verify_certificate and not settings.LDAP_ALLOW_INSECURE:
        raise RuleViolationError(
            "Проверка сертификата отключена, а LDAP_ALLOW_INSECURE не разрешён: "
            "серверу уходит пароль пользователя, и подменить его было бы нечем помешать"
        )


def _apply_common(provider: IdentityProvider, changes: dict[str, Any]) -> None:
    """Перенести общие поля на модель."""
    for field in _COMMON_FIELDS:
        if field in changes:
            setattr(provider, field, changes[field])
    if "role_rules" in changes and changes["role_rules"] is not None:
        provider.role_rules = json.dumps(changes["role_rules"], ensure_ascii=False)


def _apply_oidc(provider: IdentityProvider, payload: Any) -> None:
    """Перенести настройки OIDC на модель."""
    _check_https(str(payload.issuer), "issuer")
    if payload.discovery_url:
        _check_https(str(payload.discovery_url), "discovery_url")

    provider.issuer = str(payload.issuer)
    provider.discovery_url = str(payload.discovery_url) if payload.discovery_url else None
    provider.client_id = payload.client_id
    provider.client_secret = payload.client_secret
    provider.scopes = payload.scopes


def _apply_ldap(provider: IdentityProvider, payload: LdapSettingsIn) -> None:
    """Перенести настройки каталога на дочернюю запись."""
    _check_directory(payload)

    directory = provider.directory or LdapDirectory()
    for field, value in payload.model_dump().items():
        setattr(directory, field, value)
    provider.directory = directory

    # Колонки OIDC у каталога не используются, но объявлены NOT NULL: таблица
    # общая, и разделять её на две ради этого дороже, чем заполнить заглушками.
    provider.issuer = provider.issuer or f"ldap:{provider.code}"
    provider.client_id = provider.client_id or provider.code
    provider.client_secret = provider.client_secret or "-"


async def create(db: AsyncSession, payload: ProviderIn) -> IdentityProvider:
    """Завести источник личности."""
    if await repo.get_provider_by_code(db, payload.code) is not None:
        raise ConflictError("Провайдер с таким кодом уже существует")

    provider = IdentityProvider(code=payload.code, kind=payload.kind)
    _apply_common(provider, payload.model_dump(exclude={"code", "kind", "oidc", "ldap"}))

    if payload.kind is ProviderKind.OIDC and payload.oidc is not None:
        _apply_oidc(provider, payload.oidc)
    elif payload.kind is ProviderKind.LDAP and payload.ldap is not None:
        _apply_ldap(provider, payload.ldap)

    db.add(provider)
    await db.commit()

    logger.info(
        "Заведён источник личности {code} ({kind})",
        code=payload.code,
        kind=str(payload.kind),
    )
    return await get_or_404(db, provider.id)


async def update(
    db: AsyncSession, valkey: Valkey, provider_id: int, payload: ProviderUpdate
) -> IdentityProvider:
    """Изменить настройки источника."""
    provider = await get_or_404(db, provider_id)
    changes = payload.model_dump(exclude_unset=True, exclude={"oidc", "ldap"})
    _apply_common(provider, changes)

    if payload.oidc is not None:
        if provider.kind is not ProviderKind.OIDC:
            raise RuleViolationError("Параметры OIDC неприменимы к источнику этого типа")
        _apply_oidc(provider, payload.oidc)

    if payload.ldap is not None:
        if provider.kind is not ProviderKind.LDAP:
            raise RuleViolationError("Параметры каталога неприменимы к источнику этого типа")
        _apply_ldap(provider, payload.ldap)

    await db.commit()

    # Адреса и ключи могли смениться — кэш сбрасывается сразу, иначе исправленная
    # настройка вступит в силу только через час.
    await invalidate_cache(valkey, provider_id)
    return await get_or_404(db, provider_id)


async def invalidate_cache(valkey: Valkey, provider_id: int) -> None:
    """Сбросить кэш метаданных и ключей провайдера.

    Отдельной функцией: сброс нужен и при изменении настроек, и при разборе
    инцидента «провайдер сменил ключи, а вход отказал».
    """
    await valkey.delete(
        f"oidc:metadata:{provider_id}",
        f"oidc:jwks:{provider_id}",
        f"oidc:jwks:cooldown:{provider_id}",
    )


async def delete(db: AsyncSession, valkey: Valkey, provider_id: int) -> None:
    """Удалить источник вместе со связями.

    Учётные записи остаются: удаление закрывает вход через него, но заявки,
    комментарии и история этих людей никуда не деваются.
    """
    provider = await get_or_404(db, provider_id)
    linked = await repo.count_for_provider(db, provider_id)
    await db.delete(provider)
    await db.commit()
    await invalidate_cache(valkey, provider_id)

    logger.warning(
        "Удалён источник {code}; вход закрыт для {count} учётных записей",
        code=provider.code,
        count=linked,
    )


async def check_connection(
    db: AsyncSession, valkey: Valkey, client: OidcClient, provider_id: int
) -> dict[str, str]:
    """Проверить связь с источником и вернуть то, что он о себе сообщил.

    Нужна при настройке: опечатка в адресе иначе обнаруживается только первым
    живым пользователем, который не смог войти.
    """
    provider = await get_or_404(db, provider_id)
    await invalidate_cache(valkey, provider_id)

    if provider.kind is ProviderKind.LDAP:
        if provider.directory is None:
            raise RuleViolationError("Настройки каталога отсутствуют")
        ldap = LdapClient(provider.directory, allow_insecure=settings.LDAP_ALLOW_INSECURE)
        try:
            return await ldap.check()
        except LdapError as exc:
            raise RuleViolationError(str(exc)) from exc
        finally:
            await ldap.aclose()

    metadata = await client.metadata(provider)
    return {
        "issuer": metadata.issuer,
        "authorization_endpoint": metadata.authorization_endpoint,
        "token_endpoint": metadata.token_endpoint,
        "jwks_uri": metadata.jwks_uri,
        "end_session_endpoint": metadata.end_session_endpoint or "",
    }


async def sync_now(db: AsyncSession, provider_id: int) -> Any:
    """Запустить обход каталога немедленно.

    Нужна администратору при настройке: ждать очередного прохода воркера, чтобы
    убедиться, что фильтр и правила ролей работают, — значит настраивать
    вслепую.
    """
    from app.services import ldap as ldap_service  # noqa: PLC0415 — цикл импорта

    provider = await get_or_404(db, provider_id)
    if provider.kind is not ProviderKind.LDAP:
        raise RuleViolationError("Синхронизация применима только к каталогам")
    return await ldap_service.sync_directory(db, provider)


def to_out(provider: IdentityProvider, linked_accounts: int) -> dict[str, Any]:
    """Разложить провайдера в поля схемы ответа.

    Сборка ответа — единственное место, где можно один раз и навсегда убедиться,
    что секреты наружу не уходят.
    """
    try:
        rules = json.loads(provider.role_rules or "{}")
    except json.JSONDecodeError:
        rules = {}

    body: dict[str, Any] = {
        "id": provider.id,
        "code": provider.code,
        "name": provider.name,
        "kind": provider.kind,
        "is_active": provider.is_active,
        "group_claim": provider.group_claim,
        "role_rules": rules,
        "default_role": provider.default_role,
        "sync_roles": provider.sync_roles,
        "allow_jit": provider.allow_jit,
        "allow_link_by_email": provider.allow_link_by_email,
        "email_domains": provider.email_domains,
        "linked_accounts": linked_accounts,
        "created_at": provider.created_at,
        "updated_at": provider.updated_at,
        "oidc": None,
        "ldap": None,
    }

    if provider.kind is ProviderKind.OIDC:
        body["oidc"] = {
            "issuer": provider.issuer,
            "discovery_url": provider.discovery_url,
            "client_id": provider.client_id,
            "scopes": provider.scopes,
        }
    elif provider.directory is not None:
        directory = provider.directory
        body["ldap"] = {
            "server_uri": directory.server_uri,
            "tls_mode": directory.tls_mode,
            "verify_certificate": directory.verify_certificate,
            "connect_timeout_seconds": directory.connect_timeout_seconds,
            "bind_dn": directory.bind_dn,
            "user_base_dn": directory.user_base_dn,
            "user_filter": directory.user_filter,
            "uid_attribute": directory.uid_attribute,
            "email_attribute": directory.email_attribute,
            "name_attribute": directory.name_attribute,
            "group_attribute": directory.group_attribute,
            "group_base_dn": directory.group_base_dn,
            "group_filter": directory.group_filter,
            "sync_enabled": directory.sync_enabled,
            "page_size": directory.page_size,
            "last_sync_at": directory.last_sync_at,
        }
    return body
