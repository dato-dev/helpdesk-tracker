"""Аутентификация: вход, обновление токенов, выход, регистрация."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Cookie, Request, Response, status
from loguru import logger

from app.core import metrics
from app.core.config import settings
from app.core.deps import ROLE_USER, CurrentUserDep, DbDep, ValkeyDep
from app.core.errors import (
    AuthenticationError,
    ConflictError,
    RateLimitedError,
    RuleViolationError,
)
from app.core.security import TokenError, hash_password, verify_and_update_password
from app.db.models import User, UserRole
from app.repositories import users as users_repo
from app.schemas.auth import LoginIn, MeOut, RefreshIn, RegisterIn, TokenOut
from app.services import auth as auth_service
from app.services import rate_limit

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


def _token_response(response: Response, pair: auth_service.TokenPair) -> TokenOut:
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
    if user is None:
        metrics.auth_failures_total.labels(reason="unknown_user").inc()
        raise AuthenticationError(_INVALID_CREDENTIALS)

    if await rate_limit.is_locked_out(valkey, user.id):
        metrics.auth_failures_total.labels(reason="locked_out").inc()
        raise RateLimitedError(
            "Учётная запись временно заблокирована из-за неудачных попыток входа"
        )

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
    return _token_response(response, await auth_service.issue_pair(valkey, user.id))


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

    return _token_response(response, pair)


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


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="logout",
    summary="Завершить сессию",
)
async def logout(response: Response, user: CurrentUserDep, valkey: ValkeyDep) -> None:
    """Закрыть сессию, отозвать предъявленный access-токен и убрать cookie."""
    response.delete_cookie(
        key=settings.REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=settings.REFRESH_COOKIE_SECURE,
        samesite=settings.REFRESH_COOKIE_SAMESITE,
    )
    await auth_service.revoke_session(
        valkey,
        {"sid": user.session_id, "jti": user.token_id, "exp": user.token_expires_at},
    )
