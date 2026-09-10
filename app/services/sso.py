"""Вход через внешнего провайдера: Authorization Code Flow + PKCE.

Порядок шагов и то, что каждый из них защищает:

1. **Начало.** Загадываются три случайных значения: ``state`` связывает ответ
   провайдера с этой попыткой входа, ``nonce`` — с этим же ``id_token``,
   ``code_verifier`` не даёт обменять перехваченный код (PKCE, RFC 7636).
   Все три кладутся в Valkey под ключом ``state`` и живут минуты.
2. **Возврат.** Запись по ``state`` читается и удаляется одной операцией. Это и
   есть одноразовость: повторный запрос с тем же ``state`` не найдёт ничего, а
   значит, перехваченный ответ провайдера нельзя проиграть второй раз.
3. **Обмен.** Код меняется на токены с предъявлением ``code_verifier``.
4. **Проверка.** ``id_token`` проверяется целиком — см. ``integrations.oidc``.
5. **Сопоставление.** Личность превращается в учётную запись, роли
   пересчитываются по группам каталога — см. ``services.identity``.

Собственная сессия открывается только после всего этого и живёт по правилам
системы: провайдер отвечает за то, кто вы, а не за то, сколько действует ваш
доступ.
"""

from __future__ import annotations

import base64
import json
import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlencode

from loguru import logger

from app.core import metrics
from app.core.config import settings
from app.core.errors import AuthenticationError
from app.domain.identity import ProviderKind, pkce_challenge
from app.integrations.oidc import OidcError
from app.repositories import identity as repo
from app.services import identity as identity_service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import IdentityProvider, User
    from app.integrations.oidc import OidcClient

# Незавершённая попытка входа. Ключ — сам `state`, поэтому найти запись можно
# только предъявив его.
_STATE_KEY = "oidc:state:{state}"
# Данные, нужные для выхода на стороне провайдера. Привязаны к нашей сессии и
# живут ровно столько же.
_SESSION_KEY = "oidc:session:{sid}"

# Длина случайных значений в байтах до кодирования. 32 байта — 256 бит
# энтропии: перебор `state` или `code_verifier` невозможен.
_ENTROPY_BYTES = 32

# RFC 7636 §4.1 ограничивает code_verifier 43–128 символами; 32 байта в
# base64url дают 43 — нижняя граница диапазона и достаточная стойкость.


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    """Куда отправить пользователя, чтобы он представился провайдеру."""

    authorization_url: str
    state: str


@dataclass(frozen=True, slots=True)
class SsoLogin:
    """Итог успешного входа через провайдера."""

    user: User
    provider: IdentityProvider
    id_token: str


def _random_value() -> str:
    """Случайное значение для state, nonce и code_verifier."""
    return base64.urlsafe_b64encode(secrets.token_bytes(_ENTROPY_BYTES)).decode().rstrip("=")


async def get_provider(db: AsyncSession, code: str) -> IdentityProvider:
    """Найти включённого OIDC-провайдера по коду.

    Отключённый провайдер неотличим от несуществующего: отключение должно
    прекращать вход немедленно и не сообщать, что настройки ещё живы.
    """
    provider = await repo.get_provider_by_code(db, code)
    if provider is None or not provider.is_active or provider.kind is not ProviderKind.OIDC:
        raise AuthenticationError("Провайдер не найден или отключён")
    return provider


async def begin(
    valkey: Valkey, client: OidcClient, provider: IdentityProvider
) -> AuthorizationRequest:
    """Подготовить переход к провайдеру."""
    metadata = await client.metadata(provider)

    state = _random_value()
    nonce = _random_value()
    verifier = _random_value()

    await valkey.set(
        _STATE_KEY.format(state=state),
        json.dumps({"provider_id": provider.id, "nonce": nonce, "verifier": verifier}),
        ex=settings.OIDC_STATE_TTL_SECONDS,
    )

    query = urlencode(
        {
            "response_type": "code",
            "client_id": provider.client_id,
            # Адрес возврата берётся из настроек, а не из запроса: принятый от
            # клиента `redirect_uri` — это открытое перенаправление, по которому
            # код авторизации уезжает на чужой адрес.
            "redirect_uri": settings.oidc_redirect_uri,
            "scope": provider.scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
        }
    )
    logger.info("Начат вход через провайдера {code}", code=provider.code)
    return AuthorizationRequest(f"{metadata.authorization_endpoint}?{query}", state)


async def _take_state(valkey: Valkey, state: str) -> dict[str, Any]:
    """Прочитать и погасить запись о начатой попытке входа.

    Чтение с удалением одной командой: две операции оставили бы окно, в котором
    один и тот же ``state`` проходит дважды, а это ровно то, от чего он защищает.
    """
    raw = cast("str | None", await valkey.getdel(_STATE_KEY.format(state=state)))
    if raw is None:
        raise AuthenticationError("Попытка входа не найдена или истекла")
    parsed: dict[str, Any] = json.loads(raw)
    return parsed


async def complete(
    db: AsyncSession, valkey: Valkey, client: OidcClient, *, code: str, state: str
) -> SsoLogin:
    """Завершить вход: обменять код, проверить токен, найти учётную запись."""
    stored = await _take_state(valkey, state)

    provider = await repo.get_provider(db, int(stored["provider_id"]))
    if provider is None or not provider.is_active:
        raise AuthenticationError("Провайдер не найден или отключён")

    try:
        metadata = await client.metadata(provider)
        tokens = await client.exchange_code(
            provider,
            metadata,
            code=code,
            code_verifier=str(stored["verifier"]),
            redirect_uri=settings.oidc_redirect_uri,
        )
        claims = await client.verify_id_token(
            provider,
            metadata,
            tokens.id_token,
            nonce=str(stored["nonce"]),
            access_token=tokens.access_token,
        )
    except OidcError as exc:
        metrics.auth_failures_total.labels(reason="sso_rejected").inc()
        logger.warning("Провайдер {code}: вход отклонён — {reason}", code=provider.code, reason=exc)
        raise AuthenticationError("Провайдер не подтвердил вход") from exc

    user = await identity_service.resolve_user(db, provider, claims)
    logger.info(
        "Вход через провайдера {code}: пользователь {user_id}",
        code=provider.code,
        user_id=str(user.id),
    )
    return SsoLogin(user=user, provider=provider, id_token=tokens.id_token)


async def remember_session(
    valkey: Valkey, session_id: str, provider_id: int, id_token: str, ttl_seconds: int
) -> None:
    """Запомнить, что сессия открыта через провайдера.

    ``id_token`` нужен как ``id_token_hint`` при выходе: без него провайдер не
    знает, чью сессию закрывать, и по спецификации вправе спросить об этом
    пользователя. Запись живёт столько же, сколько наша сессия.
    """
    await valkey.set(
        _SESSION_KEY.format(sid=session_id),
        json.dumps({"provider_id": provider_id, "id_token": id_token}),
        ex=ttl_seconds,
    )


async def end_session_url(
    db: AsyncSession, valkey: Valkey, client: OidcClient, session_id: str
) -> str | None:
    """Собрать адрес выхода на стороне провайдера (RP-initiated logout).

    ``None`` означает «сессия локальная либо провайдер выхода не поддерживает»:
    закрытие нашей сессии на этом и заканчивается.

    Без этого шага выход выглядит выполненным, но нажатие «Войти» немедленно
    возвращает пользователя обратно — сессия у провайдера-то осталась.
    """
    raw = cast("str | None", await valkey.getdel(_SESSION_KEY.format(sid=session_id)))
    if raw is None:
        return None

    stored = json.loads(raw)
    provider = await repo.get_provider(db, int(stored["provider_id"]))
    if provider is None:
        return None

    try:
        metadata = await client.metadata(provider)
    except OidcError as exc:
        # Недоступность провайдера не должна мешать выйти у нас: наша сессия уже
        # закрыта, а его — закроется по истечении срока.
        logger.warning(
            "Провайдер {code}: адрес выхода недоступен — {reason}",
            code=provider.code,
            reason=exc,
        )
        return None

    if not metadata.end_session_endpoint:
        return None

    query = urlencode(
        {
            "id_token_hint": str(stored["id_token"]),
            "post_logout_redirect_uri": f"{settings.public_base_url}/login",
            "client_id": provider.client_id,
        }
    )
    return f"{metadata.end_session_endpoint}?{query}"
