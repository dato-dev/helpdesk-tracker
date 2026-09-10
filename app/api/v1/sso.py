"""Вход через внешнего провайдера (OIDC).

Раздел открыт без аутентификации: это и есть вход. Публичность здесь —
осознанное решение, а не следствие забытой зависимости, и она подтверждается
явным списком в ``tests/api/test_authentication_required.py``.

Провайдер возвращает пользователя не сюда, а на адрес фронтенда: код
авторизации в адресной строке попадает в журнал прокси, в историю браузера и в
заголовок Referer. Фронтенд немедленно пересылает его сюда телом запроса и
очищает адрес.
"""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.api.v1.auth import issue_token_response
from app.core.config import settings
from app.core.deps import DbDep, OidcDep, ValkeyDep
from app.core.errors import RateLimitedError
from app.domain.identity import ProviderKind
from app.repositories import identity as repo
from app.schemas.auth import TokenOut
from app.schemas.identity import AuthorizeOut, CallbackIn, ProviderPublicOut
from app.services import auth as auth_service
from app.services import rate_limit
from app.services import sso as service

router = APIRouter()

# Начало входа создаёт запись в Valkey со сроком жизни в минуты. Без ограничения
# поток запросов заполняет память сервера ключами, каждый из которых придётся
# ждать до истечения.
_AUTHORIZE_LIMIT = 30
_AUTHORIZE_WINDOW_SECONDS = 300


@router.get(
    "/providers",
    response_model=list[ProviderPublicOut],
    operation_id="listSsoProviders",
    summary="Провайдеры, доступные для входа",
)
async def list_providers(db: DbDep) -> list[ProviderPublicOut]:
    """Вернуть включённых провайдеров для кнопок на экране входа.

    Отдаётся без токена — иначе экран входа не смог бы его показать. Наружу
    уходят только код и подпись кнопки: ни издателя, ни идентификатора клиента
    анониму знать незачем.
    """
    return [
        ProviderPublicOut.model_validate(item)
        for item in await repo.list_active(db, ProviderKind.OIDC)
    ]


@router.post(
    "/{code}/authorize",
    response_model=AuthorizeOut,
    operation_id="startSsoLogin",
    summary="Начать вход через провайдера",
)
async def authorize(
    code: str, request: Request, db: DbDep, valkey: ValkeyDep, oidc: OidcDep
) -> AuthorizeOut:
    """Подготовить переход к провайдеру и вернуть адрес авторизации.

    Возвращается адрес, а не перенаправление: переход выполняет фронтенд, и ему
    же принадлежит решение, открывать провайдера в этой вкладке или в новой.
    """
    client_ip = request.client.host if request.client else "unknown"
    if not await rate_limit.allow(
        valkey, "sso", client_ip, _AUTHORIZE_LIMIT, _AUTHORIZE_WINDOW_SECONDS
    ):
        raise RateLimitedError("Слишком много попыток входа, повторите позже")

    provider = await service.get_provider(db, code)
    started = await service.begin(valkey, oidc, provider)
    return AuthorizeOut(authorization_url=started.authorization_url, state=started.state)


@router.post(
    "/callback",
    response_model=TokenOut,
    operation_id="completeSsoLogin",
    summary="Завершить вход через провайдера",
)
async def callback(
    payload: CallbackIn, response: Response, db: DbDep, valkey: ValkeyDep, oidc: OidcDep
) -> TokenOut:
    """Обменять код авторизации на сессию системы.

    Провайдер здесь не указывается: он определяется по ``state``, который был
    выдан в начале и живёт в Valkey. Принимать его параметром означало бы
    позволить обменять код одного провайдера настройками другого.

    Сессия открывается по правилам системы: провайдер отвечает за то, кто вы, а
    не за то, сколько действует ваш доступ.
    """
    login = await service.complete(db, valkey, oidc, code=payload.code, state=payload.state)
    pair = await auth_service.issue_pair(valkey, login.user.id)

    # Сессия у провайдера остаётся открытой и после выдачи наших токенов: чтобы
    # выход был настоящим, её придётся закрыть, а для этого нужен id_token.
    await service.remember_session(
        valkey,
        pair.session_id,
        login.provider.id,
        login.id_token,
        settings.REFRESH_TOKEN_TTL_DAYS * 86400,
    )
    return issue_token_response(response, pair)
