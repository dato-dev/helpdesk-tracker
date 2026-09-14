"""Общие зависимости FastAPI: сессия БД, текущий пользователь, проверка ролей."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from fastapi import Depends, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from valkey.asyncio import Valkey

from app.core.context import set_user_id
from app.core.errors import AuthenticationError, PermissionDeniedError
from app.core.security import TokenError, decode_token
from app.core.valkey import valkey_dependency
from app.db.session import SessionLocal
from app.integrations.embeddings import EmbeddingClient, get_embedding_client
from app.integrations.llm import Completer, get_completer
from app.integrations.oidc import OidcClient, get_oidc_client
from app.repositories import users as users_repo
from app.schemas.common import DEFAULT_LIMIT, MAX_LIMIT
from app.services import auth as auth_service

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

# auto_error=False: иначе FastAPI отвечает 403 на отсутствующий заголовок, тогда
# как отсутствие учётных данных — это 401 с WWW-Authenticate (RFC 9110).
_bearer = HTTPBearer(auto_error=False, description="Access-токен, выданный /api/v1/auth/login")

ROLE_ADMIN = "admin"
ROLE_AGENT = "agent"
ROLE_USER = "user"

# Роли, которым доступны чужие заявки и служебные операции.
STAFF_ROLES = frozenset({ROLE_ADMIN, ROLE_AGENT})


async def get_db() -> AsyncIterator[AsyncSession]:
    """Выдать сессию базы данных на время обработки запроса."""
    async with SessionLocal() as session:
        yield session


@dataclass(frozen=True, slots=True)
class CurrentUser:
    """Пользователь, выполняющий запрос.

    Собирается исключительно из проверенного токена и базы. Ни одно поле не
    принимается из тела запроса — именно так подделывалось авторство до M2
    (SEC-02).
    """

    id: UUID
    email: str
    full_name: str
    roles: frozenset[str]
    session_id: str
    token_id: str
    token_expires_at: float

    @property
    def is_staff(self) -> bool:
        """Признак сотрудника поддержки: доступ к чужим заявкам."""
        return bool(self.roles & STAFF_ROLES)

    @property
    def is_admin(self) -> bool:
        """Признак администратора."""
        return ROLE_ADMIN in self.roles


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[AsyncSession, Depends(get_db)],
    valkey: Annotated[Valkey, Depends(valkey_dependency)],
) -> CurrentUser:
    """Определить пользователя по access-токену.

    Проверяются последовательно: наличие токена, подпись и claim'ы, отзыв
    конкретного токена, существование сессии, наличие и активность учётной
    записи. Ошибка на любом шаге даёт 401 без указания, какой именно шаг не
    прошёл.
    """
    if credentials is None:
        raise AuthenticationError("Требуется авторизация")

    try:
        payload = decode_token(credentials.credentials, expected_type="access")
    except TokenError as exc:
        raise AuthenticationError("Недействительный токен") from exc

    token_id = str(payload["jti"])
    session_id = str(payload["sid"])

    if await auth_service.is_revoked(valkey, token_id):
        raise AuthenticationError("Токен отозван")

    # Выход из системы удаляет сессию: после него перестают действовать все
    # выданные в ней access-токены, а не только предъявленный при выходе.
    if not await auth_service.is_session_active(valkey, session_id):
        raise AuthenticationError("Сессия завершена")

    try:
        user_id = UUID(str(payload["sub"]))
    except ValueError as exc:
        raise AuthenticationError("Недействительный токен") from exc

    user = await users_repo.get(db, user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("Учётная запись недоступна")

    # С этого момента записи журнала несут владельца запроса: без него
    # разбирать инцидент по логам приходится по одному request_id.
    set_user_id(str(user.id))

    return CurrentUser(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        roles=frozenset(await users_repo.role_names(db, user_id)),
        session_id=session_id,
        token_id=token_id,
        token_expires_at=float(payload["exp"]),
    )


async def get_current_user_for_stream(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    valkey: Annotated[Valkey, Depends(valkey_dependency)],
) -> CurrentUser:
    """Опознать пользователя для долгоживущего ответа (SSE).

    Отличается от ``get_current_user`` только временем жизни сессии БД. Обычная
    зависимость держит соединение открытым до конца ответа, а ответ SSE длится
    часами: десяток открытых вкладок исчерпал бы пул. Здесь сессия закрывается
    сразу после проверки, а сам поток к базе не обращается.
    """
    async with SessionLocal() as db:
        return await get_current_user(credentials, db, valkey)


async def embedding_dependency() -> AsyncIterator[EmbeddingClient | None]:
    """Зависимость FastAPI, выдающая клиент эмбеддингов.

    ``None`` означает «поставщик не настроен»: поиск остаётся полнотекстовым.
    Отдельная зависимость нужна и ради подмены в тестах — поднимать модель
    ради проверки правил доступа незачем.
    """
    yield get_embedding_client()


async def completer_dependency() -> AsyncIterator[Completer | None]:
    """Зависимость FastAPI, выдающая клиент генеративной модели.

    ``None`` означает «поставщик не настроен»: черновик и сводка недоступны, а
    всё остальное работает как прежде.
    """
    yield get_completer()


async def oidc_dependency() -> AsyncIterator[OidcClient]:
    """Зависимость FastAPI, выдающая клиент внешних провайдеров.

    Существует ради подмены в тестах через ``dependency_overrides``: поднимать
    настоящего провайдера ради проверки правил доступа незачем.
    """
    yield get_oidc_client()


CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
StreamUserDep = Annotated[CurrentUser, Depends(get_current_user_for_stream)]
DbDep = Annotated[AsyncSession, Depends(get_db)]
ValkeyDep = Annotated[Valkey, Depends(valkey_dependency)]
OidcDep = Annotated[OidcClient, Depends(oidc_dependency)]
EmbeddingDep = Annotated[EmbeddingClient | None, Depends(embedding_dependency)]
CompleterDep = Annotated[Completer | None, Depends(completer_dependency)]


def require_roles(*allowed: str) -> Callable[[CurrentUser], CurrentUser]:
    """Построить зависимость, пропускающую только перечисленные роли.

    Отсутствие прав — это 403: пользователь опознан, но действие ему не
    разрешено. 401 означал бы «представьтесь заново» и вводил в заблуждение.
    """
    permitted = frozenset(allowed)

    def dependency(user: CurrentUserDep) -> CurrentUser:
        if not (user.roles & permitted):
            raise PermissionDeniedError("Недостаточно прав")
        return user

    return dependency


require_admin = require_roles(ROLE_ADMIN)
require_staff = require_roles(ROLE_ADMIN, ROLE_AGENT)

AdminDep = Annotated[CurrentUser, Depends(require_admin)]
StaffDep = Annotated[CurrentUser, Depends(require_staff)]


@dataclass(frozen=True, slots=True)
class Pagination:
    """Параметры постраничной выдачи."""

    limit: int
    offset: int


def pagination(
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Pagination:
    """Разобрать параметры пагинации, общие для всех списочных эндпоинтов."""
    return Pagination(limit=limit, offset=offset)


PaginationDep = Annotated[Pagination, Depends(pagination)]
