"""Аутентификация: вход, обновление токенов, выход, регистрация."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Request, Response, status
from loguru import logger

from app.core import metrics
from app.core.config import settings
from app.core.deps import ROLE_USER, CurrentUserDep, DbDep, OidcDep, ValkeyDep
from app.core.errors import (
    AuthenticationError,
    ConflictError,
    RateLimitedError,
    RuleViolationError,
)
from app.core.security import TokenError, hash_password, verify_and_update_password
from app.db.models import User, UserRole
from app.domain.channels import ChannelKind
from app.domain.identity import ProviderKind
from app.repositories import channels as channels_repo
from app.repositories import identity as identity_repo
from app.repositories import users as users_repo
from app.schemas.auth import LoginIn, MeOut, RefreshIn, RegisterIn, TokenOut
from app.schemas.identity import ExternalIdentityOut, LogoutOut
from app.schemas.integrations import ChannelLinkCodeOut, ChannelLinkOut
from app.services import auth as auth_service
from app.services import channels as channels_service
from app.services import ldap as ldap_service
from app.services import rate_limit
from app.services import sso as sso_service

router = APIRouter()

# Одинаковый ответ на несуществующего пользователя, неверный пароль и
# отключённую запись: иначе эндпоинт работает перечислителем адресов (SEC-06).
_INVALID_CREDENTIALS = "Неверный email или пароль"

# Cookie отправляется только на эндпоинты аутентификации. Прикладные запросы
# идут без неё, поэтому refresh-токен не участвует в них вовсе — ни в логах
# прокси, ни в заголовках, которые может увидеть посторонний обработчик.
REFRESH_COOKIE_PATH = "/api/v1/auth"

# Тип cookie объявлен один раз: имя ключа берётся из настроек, а FastAPI
# требует его как литерал в alias.
RefreshCookie = Annotated[str | None, Cookie(alias=settings.REFRESH_COOKIE_NAME)]


def issue_token_response(response: Response, pair: auth_service.TokenPair) -> TokenOut:
    """Собрать ответ с парой токенов и обновить cookie сессии.

    Refresh-токен уходит в httpOnly-cookie: браузерный клиент держит
    access-токен только в памяти и не может прочитать refresh скриптом, поэтому
    XSS перестаёт давать бессрочный доступ (SEC-09).

    В теле ответа он тоже остаётся: у API есть клиенты без cookie-хранилища —
    CLI (``app/cli.py``), тесты, будущие интеграции. Браузерный клиент значение
    из тела игнорирует.
    """
    response.set_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        value=pair.refresh_token,
        max_age=settings.REFRESH_TOKEN_TTL_DAYS * 86400,
        httponly=True,
        secure=settings.REFRESH_COOKIE_SECURE,
        samesite=settings.REFRESH_COOKIE_SAMESITE,
        path=REFRESH_COOKIE_PATH,
    )
    return TokenOut(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        expires_in=settings.ACCESS_TOKEN_TTL_MINUTES * 60,
    )


async def _is_directory_backed(db: DbDep, user: User) -> bool:
    """Обслуживается ли учётная запись внешним каталогом.

    Если да, локальный пароль для неё не применяется — даже когда он есть.
    Иначе увольнение, оформленное в каталоге, обходилось бы паролем, который
    когда-то был задан в системе, и весь смысл единого источника пропадал бы.
    """
    identities = await identity_repo.list_for_user(db, user.id)
    return any(item.provider.kind is ProviderKind.LDAP for item in identities)


@router.post(
    "/register",
    response_model=MeOut,
    status_code=status.HTTP_201_CREATED,
    operation_id="registerUser",
    summary="Зарегистрировать учётную запись",
)
async def register(payload: RegisterIn, db: DbDep) -> MeOut:
    """Создать учётную запись с базовой ролью.

    Заменяет публичный ``POST /users/``, позволявший заводить пользователей в
    обход парольной политики (SEC-08).
    """
    if await users_repo.get_by_email(db, payload.email) is not None:
        raise ConflictError("Email уже зарегистрирован")

    base_role = await users_repo.get_role_by_name(db, ROLE_USER)
    if base_role is None:
        raise RuleViolationError("Справочник ролей не заполнен")

    user = User(
        email=payload.email,
        full_name=payload.full_name,
        password_hash=hash_password(payload.password),
    )
    db.add(user)
    await db.flush()
    db.add(UserRole(user_id=user.id, role_id=base_role.id))
    await db.commit()
    await db.refresh(user)

    return MeOut(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=user.is_active,
        roles=[ROLE_USER],
    )


@router.post(
    "/login",
    response_model=TokenOut,
    operation_id="login",
    summary="Войти и открыть сессию",
)
async def login(
    payload: LoginIn, request: Request, response: Response, db: DbDep, valkey: ValkeyDep
) -> TokenOut:
    """Проверить учётные данные и выдать пару токенов."""
    client_ip = request.client.host if request.client else "unknown"
    if not await rate_limit.check_login_allowed(valkey, client_ip, payload.email):
        metrics.auth_failures_total.labels(reason="rate_limited").inc()
        logger.warning("Превышен лимит попыток входа", client_ip=client_ip)
        raise RateLimitedError("Слишком много попыток входа, повторите позже")

    user = await users_repo.get_by_email(db, payload.email)

    if user is not None and await rate_limit.is_locked_out(valkey, user.id):
        metrics.auth_failures_total.labels(reason="locked_out").inc()
        raise RateLimitedError(
            "Учётная запись временно заблокирована из-за неудачных попыток входа"
        )

    # Каталог имеет приоритет: он проверяет пароль сам и знает, уволен ли
    # человек. Сюда же попадает случай, когда учётной записи у нас ещё нет — она
    # заведётся при первом успешном входе.
    if user is None or await _is_directory_backed(db, user):
        found = await _login_through_directory(db, valkey, payload, user)
        if found is not None:
            return issue_token_response(response, await auth_service.issue_pair(valkey, found.id))
        metrics.auth_failures_total.labels(reason="unknown_user").inc()
        raise AuthenticationError(_INVALID_CREDENTIALS)

    if user.password_hash is None:
        # Учётная запись обслуживается внешним каталогом: локального пароля у неё
        # нет. Ответ тот же, что на неверный пароль, — иначе эндпоинт сообщал бы
        # анониму, какие адреса принадлежат сотрудникам организации (SEC-06).
        metrics.auth_failures_total.labels(reason="sso_only").inc()
        raise AuthenticationError(_INVALID_CREDENTIALS)

    verified, updated_hash = verify_and_update_password(payload.password, user.password_hash)
    if not verified:
        await rate_limit.register_failure(valkey, user.id)
        metrics.auth_failures_total.labels(reason="bad_password").inc()
        # Логируется идентификатор, а не адрес: адрес — персональные данные, и
        # в журнале ему не место.
        logger.warning("Неудачная попытка входа", user_id=str(user.id))
        raise AuthenticationError(_INVALID_CREDENTIALS)

    if not user.is_active:
        metrics.auth_failures_total.labels(reason="inactive").inc()
        raise AuthenticationError(_INVALID_CREDENTIALS)

    # Параметры Argon2 ужесточились с прошлого входа — перехэшируем прозрачно.
    if updated_hash is not None:
        user.password_hash = updated_hash
        await db.commit()

    await rate_limit.reset_failures(valkey, user.id)
    return issue_token_response(response, await auth_service.issue_pair(valkey, user.id))


async def _login_through_directory(
    db: DbDep, valkey: ValkeyDep, payload: LoginIn, user: User | None
) -> User | None:
    """Попробовать войти через каталоги. ``None`` — ни один не знает этого адреса.

    Отказ каталога считается неудачной попыткой входа: иначе блокировка учётной
    записи обходилась бы простым переключением на этот путь.
    """
    try:
        found = await ldap_service.authenticate(db, payload.email, payload.password)
    except AuthenticationError:
        if user is not None:
            await rate_limit.register_failure(valkey, user.id)
        metrics.auth_failures_total.labels(reason="directory_rejected").inc()
        raise

    if found is None:
        return None
    if user is not None:
        await rate_limit.reset_failures(valkey, user.id)
    return found


@router.post(
    "/refresh",
    response_model=TokenOut,
    operation_id="refreshTokens",
    summary="Обменять refresh-токен на новую пару",
)
async def refresh(
    response: Response,
    db: DbDep,
    valkey: ValkeyDep,
    payload: RefreshIn | None = None,
    refresh_cookie: RefreshCookie = None,
) -> TokenOut:
    """Выдать новую пару токенов.

    Токен принимается из cookie (браузер) или из тела (клиенты без cookie).
    Тело имеет приоритет: если клиент прислал токен явно, он и обменивается.

    Токен одноразовый: повторное предъявление закрывает сессию целиком, см.
    ``app.services.auth``.
    """
    token = payload.refresh_token if payload is not None else refresh_cookie
    if not token:
        raise AuthenticationError("Refresh-токен не предъявлен")

    try:
        pair, user_id = await auth_service.rotate(valkey, token)
    except TokenError as exc:
        raise AuthenticationError("Недействительный refresh-токен") from exc

    # Учётную запись могли отключить уже после выдачи токена.
    user = await users_repo.get(db, UUID(user_id))
    if user is None or not user.is_active:
        raise AuthenticationError("Учётная запись недоступна")

    return issue_token_response(response, pair)


@router.get(
    "/me",
    response_model=MeOut,
    operation_id="getCurrentUser",
    summary="Профиль текущего пользователя",
)
async def me(user: CurrentUserDep) -> MeOut:
    """Вернуть профиль и роли текущего пользователя.

    До M2 фронтенд определял себя, выгружая список всех пользователей и
    отыскивая совпадение по email (SEC-10).
    """
    return MeOut(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_active=True,
        roles=sorted(user.roles),
    )


@router.get(
    "/identities",
    response_model=list[ExternalIdentityOut],
    operation_id="listMyIdentities",
    summary="Связи с внешними каталогами",
)
async def identities(user: CurrentUserDep, db: DbDep) -> list[ExternalIdentityOut]:
    """Показать, с какими внешними каталогами связана учётная запись.

    Нужно самому пользователю: увидеть, что вход возможен и по паролю, и через
    провайдера, — и администратору при разборе обращения «не могу войти».
    """
    return [
        ExternalIdentityOut(
            provider_code=item.provider.code,
            provider_name=item.provider.name,
            subject=item.subject,
            email=item.email,
            created_at=item.created_at,
            last_login_at=item.last_login_at,
        )
        for item in await identity_repo.list_for_user(db, user.id)
    ]


@router.get(
    "/channels",
    response_model=list[ChannelLinkOut],
    operation_id="listMyChannels",
    summary="Привязанные чаты",
)
async def channels(user: CurrentUserDep, db: DbDep) -> list[ChannelLinkOut]:
    """Показать, какие чаты привязаны к учётной записи."""
    return [
        ChannelLinkOut.model_validate(item)
        for item in await channels_repo.list_for_user(db, user.id)
    ]


@router.post(
    "/channels/{channel}/code",
    response_model=ChannelLinkCodeOut,
    operation_id="issueChannelCode",
    summary="Получить код привязки чата",
)
async def channel_code(
    channel: ChannelKind, user: CurrentUserDep, valkey: ValkeyDep
) -> ChannelLinkCodeOut:
    """Выдать одноразовый код для привязки чата.

    Код выдаётся здесь, где пользователь уже вошёл, и отправляется боту: это
    единственный способ связать собеседника в мессенджере с учётной записью —
    ни адреса почты, ни телефона мессенджер боту не сообщает.
    """
    code, ttl = await channels_service.issue_code(valkey, user.id)
    return ChannelLinkCodeOut(code=code, expires_in=ttl)


@router.delete(
    "/channels/{channel}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="unlinkChannel",
    summary="Отвязать чат",
)
async def unlink_channel(channel: ChannelKind, user: CurrentUserDep, db: DbDep) -> None:
    """Снять привязку: уведомления в этот чат больше не уходят."""
    await channels_service.unlink(db, channel, user.id)


@router.post(
    "/logout",
    response_model=LogoutOut,
    operation_id="logout",
    summary="Завершить сессию",
)
async def logout(
    response: Response, user: CurrentUserDep, db: DbDep, valkey: ValkeyDep, oidc: OidcDep
) -> LogoutOut:
    """Закрыть сессию, отозвать предъявленный access-токен и убрать cookie.

    Если сессия открыта через внешнего провайдера, в ответе приходит адрес
    выхода на его стороне: без перехода по нему нажатие «Войти» немедленно
    вернёт пользователя обратно — сессия у провайдера осталась открытой.
    """
    response.delete_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=settings.REFRESH_COOKIE_SECURE,
        samesite=settings.REFRESH_COOKIE_SAMESITE,
    )
    end_session = await sso_service.end_session_url(db, valkey, oidc, user.session_id)
    await auth_service.revoke_session(
        valkey,
        {"sid": user.session_id, "jti": user.token_id, "exp": user.token_expires_at},
    )
    return LogoutOut(end_session_url=end_session)
