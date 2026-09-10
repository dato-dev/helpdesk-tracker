"""Клиент OpenID Connect: обнаружение, обмен кода, проверка ``id_token``.

Реализация провайдер-нейтральна — говорит на OIDC Core и RFC 8414, поэтому
одинаково работает с Authentik, Keycloak, GitLab, Google Workspace и Microsoft
Entra ID. Особенности провайдеров вынесены в настройки (имя claim с группами,
набор scope), а не в код.

Проверки токена перечислены явно и по одной. Каждая из них закрывает известную
атаку, и пропуск любой не проявляется ни в тестах «счастливого пути», ни в
журнале: вход продолжает работать, просто перестаёт что-то гарантировать.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
import jwt
from loguru import logger

from app.domain.identity import ALLOWED_ID_TOKEN_ALGORITHMS, at_hash_matches

if TYPE_CHECKING:
    from valkey.asyncio import Valkey

    from app.core.config import Settings
    from app.db.models import IdentityProvider

# Ключи кэша. Метаданные и ключи подписи хранятся раздельно: документ
# конфигурации меняется реже, чем ротируются ключи.
_METADATA_KEY = "oidc:metadata:{provider_id}"
_JWKS_KEY = "oidc:jwks:{provider_id}"
# Отметка недавнего перечитывания JWKS. Не даёт при неизвестном `kid` — своём
# или подставленном — уходить в провайдера на каждый запрос.
_JWKS_COOLDOWN_KEY = "oidc:jwks:cooldown:{provider_id}"
_JWKS_COOLDOWN_SECONDS = 60

_DISCOVERY_SUFFIX = "/.well-known/openid-configuration"


class OidcError(Exception):
    """Провайдер недоступен, ответил неожиданно или выдал негодный токен."""


@dataclass(frozen=True, slots=True)
class ProviderMetadata:
    """Адреса провайдера из документа конфигурации (RFC 8414)."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    end_session_endpoint: str | None = None
    userinfo_endpoint: str | None = None


@dataclass(frozen=True, slots=True)
class TokenResponse:
    """Ответ token endpoint на обмен кода авторизации."""

    id_token: str
    access_token: str | None = None
    refresh_token: str | None = None
    expires_in: int | None = None


class OidcClient:
    """Обращения к провайдеру и проверка выданных им токенов."""

    def __init__(
        self,
        settings: Settings,
        cache: Valkey,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._cache = cache
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.OIDC_HTTP_TIMEOUT_SECONDS),
            # Перенаправления не выполняются: провайдер, отвечающий редиректом
            # на token endpoint, — это либо подмена, либо ошибка настройки, и
            # отправлять секрет клиента по новому адресу нельзя.
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        """Закрыть HTTP-клиент."""
        await self._client.aclose()

    # --- Адреса провайдера -------------------------------------------------- #

    def _check_url(self, url: str, what: str) -> str:
        """Проверить, что по адресу допустимо обращаться.

        По этим адресам уходят секрет клиента и код авторизации, обмен которого
        даёт доступ к учётной записи. Незащищённый канал сводит на нет и PKCE, и
        подпись токена.
        """
        scheme = urlsplit(url).scheme
        allowed = {"http", "https"} if self._settings.OIDC_ALLOW_INSECURE else {"https"}
        if scheme not in allowed:
            raise OidcError(f"{what}: схема '{scheme}' недопустима")
        return url

    def discovery_url(self, provider: IdentityProvider) -> str:
        """Адрес документа конфигурации провайдера."""
        if provider.discovery_url:
            return provider.discovery_url
        return f"{provider.issuer.rstrip('/')}{_DISCOVERY_SUFFIX}"

    async def metadata(self, provider: IdentityProvider) -> ProviderMetadata:
        """Получить адреса провайдера, по возможности из кэша."""
        key = _METADATA_KEY.format(provider_id=provider.id)
        cached = await self._cache.get(key)
        if cached is not None:
            return ProviderMetadata(**json.loads(cached))

        url = self._check_url(self.discovery_url(provider), "discovery")
        document = await self._fetch_json(url)
        metadata = self._parse_metadata(provider, document)
        await self._cache.set(
            key,
            json.dumps(asdict(metadata)),
            ex=self._settings.OIDC_DISCOVERY_CACHE_SECONDS,
        )
        return metadata

    def _parse_metadata(
        self, provider: IdentityProvider, document: dict[str, Any]
    ) -> ProviderMetadata:
        """Разобрать документ конфигурации и проверить его согласованность."""
        issuer = str(document.get("issuer", ""))
        # RFC 8414 §3.3: издатель в документе обязан совпадать с ожидаемым.
        # Иначе достаточно подменить адрес документа, чтобы увести обмен кода на
        # свой token endpoint, сохранив вид настоящего провайдера.
        if issuer != provider.issuer:
            raise OidcError(
                f"Издатель в документе конфигурации ('{issuer}') не совпадает с настроенным"
            )

        try:
            return ProviderMetadata(
                issuer=issuer,
                authorization_endpoint=self._check_url(
                    str(document["authorization_endpoint"]), "authorization_endpoint"
                ),
                token_endpoint=self._check_url(str(document["token_endpoint"]), "token_endpoint"),
                jwks_uri=self._check_url(str(document["jwks_uri"]), "jwks_uri"),
                end_session_endpoint=_optional_url(document.get("end_session_endpoint")),
                userinfo_endpoint=_optional_url(document.get("userinfo_endpoint")),
            )
        except KeyError as exc:
            raise OidcError(f"В документе конфигурации нет обязательного поля {exc}") from exc

    async def _fetch_json(self, url: str) -> dict[str, Any]:
        """Прочитать JSON-документ провайдера."""
        try:
            response = await self._client.get(url)
            response.raise_for_status()
            document: dict[str, Any] = response.json()
        except httpx.HTTPError as exc:
            raise OidcError(f"Провайдер недоступен: {type(exc).__name__}") from exc
        except json.JSONDecodeError as exc:
            raise OidcError("Провайдер вернул не JSON") from exc
        return document

    # --- Обмен кода --------------------------------------------------------- #

    async def exchange_code(
        self,
        provider: IdentityProvider,
        metadata: ProviderMetadata,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> TokenResponse:
        """Обменять код авторизации на токены.

        ``code_verifier`` обязателен: он и есть PKCE. Без него перехваченный код
        обменивает кто угодно, знающий идентификатор клиента.
        """
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
            "client_id": provider.client_id,
            "client_secret": provider.client_secret,
        }
        try:
            response = await self._client.post(
                metadata.token_endpoint,
                data=form,
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise OidcError(f"Не удалось обменять код: {type(exc).__name__}") from exc

        if response.status_code != httpx.codes.OK:
            # Тело ответа наружу не уходит: провайдеры возвращают в нём
            # диагностику, по которой подбирают параметры клиента.
            logger.warning(
                "Провайдер {code} отверг обмен кода: HTTP {status}",
                code=provider.code,
                status=response.status_code,
            )
            raise OidcError("Провайдер отверг код авторизации")

        payload = response.json()
        if "id_token" not in payload:
            raise OidcError("Провайдер не вернул id_token")

        return TokenResponse(
            id_token=str(payload["id_token"]),
            access_token=_optional_str(payload.get("access_token")),
            refresh_token=_optional_str(payload.get("refresh_token")),
            expires_in=int(payload["expires_in"]) if "expires_in" in payload else None,
        )

    # --- Проверка id_token -------------------------------------------------- #

    async def _jwks(self, provider: IdentityProvider, metadata: ProviderMetadata) -> jwt.PyJWKSet:
        """Ключи подписи провайдера, по возможности из кэша."""
        key = _JWKS_KEY.format(provider_id=provider.id)
        cached = await self._cache.get(key)
        if cached is not None:
            return jwt.PyJWKSet.from_dict(json.loads(cached))
        return await self._refresh_jwks(provider, metadata)

    async def _refresh_jwks(
        self, provider: IdentityProvider, metadata: ProviderMetadata
    ) -> jwt.PyJWKSet:
        """Перечитать ключи подписи у провайдера."""
        document = await self._fetch_json(metadata.jwks_uri)
        await self._cache.set(
            _JWKS_KEY.format(provider_id=provider.id),
            json.dumps(document),
            ex=self._settings.OIDC_JWKS_CACHE_SECONDS,
        )
        try:
            return jwt.PyJWKSet.from_dict(document)
        except jwt.PyJWKSetError as exc:
            raise OidcError("Провайдер вернул негодный набор ключей") from exc

    async def _signing_key(
        self, provider: IdentityProvider, metadata: ProviderMetadata, kid: str | None
    ) -> jwt.PyJWK:
        """Подобрать ключ подписи по идентификатору из заголовка токена.

        Неизвестный ``kid`` — штатная ситуация: провайдер сменил ключ, а кэш ещё
        держит прежний набор. Ключи перечитываются, но не чаще раза в минуту:
        иначе подставленный `kid` превращал бы каждый запрос в обращение к
        провайдеру, то есть в усилитель отказа в обслуживании.
        """
        keys = await self._jwks(provider, metadata)
        found = _find_key(keys, kid)
        if found is not None:
            return found

        cooldown = _JWKS_COOLDOWN_KEY.format(provider_id=provider.id)
        if not await self._cache.set(cooldown, "1", ex=_JWKS_COOLDOWN_SECONDS, nx=True):
            raise OidcError("Ключ подписи не найден, ключи перечитаны недавно")

        logger.info("Провайдер {code}: перечитываем ключи подписи", code=provider.code)
        found = _find_key(await self._refresh_jwks(provider, metadata), kid)
        if found is None:
            raise OidcError("Ключ подписи токена не найден у провайдера")
        return found

    async def verify_id_token(
        self,
        provider: IdentityProvider,
        metadata: ProviderMetadata,
        id_token: str,
        *,
        nonce: str,
        access_token: str | None,
    ) -> dict[str, Any]:
        """Проверить ``id_token`` и вернуть его содержимое.

        Порядок проверок соответствует OIDC Core 3.1.3.7.
        """
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise OidcError("Заголовок id_token нечитаем") from exc

        algorithm = str(header.get("alg", ""))
        # Алгоритм берётся из заголовка, но принимается только из белого списка.
        # Без списка сюда проходит `none` (подпись не проверяется вовсе) и HS256
        # (подпись симметричным ключом, за который сойдёт публичный ключ из
        # JWKS, известный всем).
        if algorithm not in ALLOWED_ID_TOKEN_ALGORITHMS:
            raise OidcError(f"Алгоритм подписи {algorithm!r} не разрешён")

        key = await self._signing_key(provider, metadata, header.get("kid"))

        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key.key,
                algorithms=[algorithm],
                audience=provider.client_id,
                issuer=provider.issuer,
                leeway=self._settings.OIDC_CLOCK_SKEW_SECONDS,
                options={"require": ["iss", "sub", "aud", "exp", "iat"]},
            )
        except jwt.PyJWTError as exc:
            raise OidcError(f"id_token не прошёл проверку: {exc}") from exc

        self._check_authorized_party(provider, claims)
        self._check_nonce(claims, nonce)
        self._check_at_hash(claims, algorithm, access_token)
        return claims

    @staticmethod
    def _check_authorized_party(provider: IdentityProvider, claims: dict[str, Any]) -> None:
        """Проверить `azp`, когда токен выпущен для нескольких получателей.

        OIDC Core 3.1.3.7 §4: при нескольких значениях `aud` обязателен `azp`, и
        он должен указывать на нас. Иначе принимался бы токен, выпущенный для
        другого клиента того же провайдера, — и вход в чужое приложение
        открывал бы вход в это.
        """
        audience = claims.get("aud")
        several = isinstance(audience, list) and len(audience) > 1
        if several and claims.get("azp") != provider.client_id:
            raise OidcError("Токен выпущен для другого клиента (azp)")

    @staticmethod
    def _check_nonce(claims: dict[str, Any], expected: str) -> None:
        """Сверить `nonce` с загаданным при переходе к провайдеру.

        Связывает ответ провайдера с конкретной попыткой входа: без него
        принимается `id_token`, полученный в другой сессии, — в том числе
        добытый заранее и подставленный жертве.
        """
        if claims.get("nonce") != expected:
            raise OidcError("nonce не совпадает с загаданным")

    @staticmethod
    def _check_at_hash(claims: dict[str, Any], algorithm: str, access_token: str | None) -> None:
        """Сверить `at_hash`, если он есть и есть access-токен.

        В Authorization Code Flow claim необязателен, но если провайдер его
        прислал — проверить обязаны: он связывает access-токен с этим же
        `id_token`.
        """
        claimed = claims.get("at_hash")
        if claimed is None or access_token is None:
            return
        if not at_hash_matches(algorithm, access_token, str(claimed)):
            raise OidcError("at_hash не соответствует access-токену")


def _find_key(keys: jwt.PyJWKSet, kid: str | None) -> jwt.PyJWK | None:
    """Найти ключ по идентификатору.

    Единственный ключ без ``kid`` в наборе допустим: часть провайдеров его не
    проставляет, и выбирать всё равно не из чего.
    """
    if kid is None:
        return keys.keys[0] if len(keys.keys) == 1 else None
    return next((key for key in keys.keys if key.key_id == kid), None)


def _optional_str(value: object) -> str | None:
    """Привести необязательное значение ответа к строке."""
    return str(value) if value is not None else None


def _optional_url(value: object) -> str | None:
    """Необязательный адрес из документа конфигурации."""
    return str(value) if value else None


@lru_cache
def get_oidc_client() -> OidcClient:
    """Вернуть общий клиент провайдеров.

    Один на процесс: соединения и кэш ключей переиспользуются между запросами.
    Клиент на запрос устанавливал бы TLS-сессию к провайдеру заново на каждый
    вход, а это дороже самого обмена кода.
    """
    from app.core.config import settings  # noqa: PLC0415 — импорт по требованию
    from app.core.valkey import get_valkey  # noqa: PLC0415

    return OidcClient(settings, get_valkey())
