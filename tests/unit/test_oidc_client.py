"""Проверка ``id_token`` и работы с провайдером (M11).

Каждый тест здесь соответствует одной проверке из OIDC Core 3.1.3.7. Пропуск
любой из них не проявляется ни в журнале, ни в тестах «счастливого пути»: вход
продолжает работать, просто перестаёт что-либо гарантировать.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import TYPE_CHECKING, Any

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.config import Settings
from app.db.models import IdentityProvider
from app.domain.identity import ProviderKind
from app.integrations.oidc import OidcClient, OidcError
from tests import oidc as fake
from tests.conftest import VALID_DB_URL, VALID_SECRET

if TYPE_CHECKING:
    from fakeredis import FakeAsyncValkey

NONCE = "nonce-загаданный-при-переходе"


def _b64(value: dict[str, Any]) -> str:
    """Сегмент JWT в base64url без выравнивания."""
    raw = json.dumps(value, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _settings(**overrides: Any) -> Settings:
    """Настройки с обязательными полями и точечными изменениями.

    ``_env_file=None``: иначе значения подтягиваются из ``.env`` разработчика, и
    результат зависит от того, что настроено у него на машине.
    """
    return Settings(
        _env_file=None,
        DATABASE_URL=VALID_DB_URL,  # type: ignore[arg-type]
        JWT_SECRET=VALID_SECRET,  # type: ignore[arg-type]
        ENVIRONMENT="ci",
        **overrides,
    )


def _provider(**overrides: Any) -> IdentityProvider:
    """Настроенный провайдер, не сохранённый в базе."""
    fields: dict[str, Any] = {
        "id": 1,
        "code": "authentik",
        "name": "Authentik",
        "kind": ProviderKind.OIDC,
        "is_active": True,
        "issuer": fake.ISSUER,
        "client_id": fake.CLIENT_ID,
        "client_secret": fake.CLIENT_SECRET,
        "scopes": "openid profile email",
        "group_claim": "groups",
        "role_rules": "{}",
        "default_role": "user",
        "sync_roles": True,
        "allow_jit": True,
        "allow_link_by_email": True,
    }
    return IdentityProvider(**{**fields, **overrides})


@pytest.fixture
def provider_stub() -> fake.FakeProvider:
    """Провайдер с настоящими ключами и подписью."""
    return fake.FakeProvider()


@pytest.fixture
def client(provider_stub: fake.FakeProvider, valkey: FakeAsyncValkey) -> OidcClient:
    """Клиент, обращающийся к поддельному провайдеру."""
    return OidcClient(_settings(), valkey, provider_stub.client())


async def _verify(client: OidcClient, token: str, **overrides: Any) -> dict[str, Any]:
    """Проверить токен со стандартными параметрами."""
    provider = overrides.pop("provider", None) or _provider()
    metadata = await client.metadata(provider)
    return await client.verify_id_token(
        provider,
        metadata,
        token,
        nonce=overrides.pop("nonce", NONCE),
        access_token=overrides.pop("access_token", fake.ACCESS_TOKEN),
    )


# --- Документ конфигурации --------------------------------------------------- #


async def test_metadata_read_from_provider(client: OidcClient) -> None:
    """Адреса берутся из документа конфигурации."""
    metadata = await client.metadata(_provider())
    assert metadata.issuer == fake.ISSUER
    assert metadata.token_endpoint.endswith("/token")
    assert metadata.end_session_endpoint is not None


async def test_metadata_is_cached(client: OidcClient, provider_stub: fake.FakeProvider) -> None:
    """Документ читается один раз: он меняется реже, чем происходят входы."""
    await client.metadata(_provider())
    await client.metadata(_provider())
    assert provider_stub.count("/.well-known/openid-configuration") == 1


async def test_issuer_mismatch_in_document_rejected(valkey: FakeAsyncValkey) -> None:
    """Издатель в документе обязан совпадать с настроенным (RFC 8414 §3.3).

    Иначе достаточно подменить адрес документа, чтобы увести обмен кода на свой
    token endpoint, сохранив вид настоящего провайдера.
    """
    stub = fake.FakeProvider(discovery_document=fake.discovery("https://evil.test/"))
    client = OidcClient(_settings(), valkey, stub.client())
    with pytest.raises(OidcError, match="не совпадает"):
        await client.metadata(_provider())


async def test_insecure_endpoints_rejected(valkey: FakeAsyncValkey) -> None:
    """Незащищённый адрес не принимается.

    По нему уходят секрет клиента и код авторизации: обмен кода даёт полный
    доступ к учётной записи.
    """
    document = {**fake.discovery(), "token_endpoint": "http://id.test/token"}
    stub = fake.FakeProvider(discovery_document=document)
    client = OidcClient(_settings(), valkey, stub.client())
    with pytest.raises(OidcError, match="недопустима"):
        await client.metadata(_provider())


async def test_insecure_allowed_for_local_stand(valkey: FakeAsyncValkey) -> None:
    """Послабление существует и включается осознанно."""
    issuer = "http://id.test/application/o/helpdesk/"
    stub = fake.FakeProvider(issuer=issuer, discovery_document=fake.discovery(issuer))
    client = OidcClient(_settings(OIDC_ALLOW_INSECURE=True), valkey, stub.client())
    metadata = await client.metadata(_provider(issuer=issuer))
    assert metadata.token_endpoint.startswith("http://")


async def test_incomplete_document_reported(valkey: FakeAsyncValkey) -> None:
    """Документ без обязательного адреса — понятная ошибка, а не KeyError."""
    document = {key: value for key, value in fake.discovery().items() if key != "jwks_uri"}
    stub = fake.FakeProvider(discovery_document=document)
    client = OidcClient(_settings(), valkey, stub.client())
    with pytest.raises(OidcError, match="обязательного поля"):
        await client.metadata(_provider())


# --- Обмен кода --------------------------------------------------------------- #


async def test_code_exchanged_with_pkce(
    client: OidcClient, provider_stub: fake.FakeProvider
) -> None:
    """При обмене уходят проверочное значение PKCE и адрес возврата."""
    provider_stub.set_token_response(
        id_token=fake.id_token(nonce=NONCE), access_token=fake.ACCESS_TOKEN
    )
    provider = _provider()
    metadata = await client.metadata(provider)

    await client.exchange_code(
        provider,
        metadata,
        code="код-авторизации",
        code_verifier="проверочное-значение",
        redirect_uri="https://helpdesk.test/auth/callback",
    )

    form = provider_stub.form("/token")
    assert form["grant_type"] == "authorization_code"
    assert form["code_verifier"] == "проверочное-значение"
    assert form["redirect_uri"] == "https://helpdesk.test/auth/callback"
    assert form["client_secret"] == fake.CLIENT_SECRET


async def test_rejected_code_reported(valkey: FakeAsyncValkey) -> None:
    """Отказ провайдера не превращается в исключение сервера."""
    stub = fake.FakeProvider(token_status=400)
    client = OidcClient(_settings(), valkey, stub.client())
    provider = _provider()
    with pytest.raises(OidcError, match="отверг код"):
        await client.exchange_code(
            provider,
            await client.metadata(provider),
            code="c",
            code_verifier="v",
            redirect_uri="https://helpdesk.test/auth/callback",
        )


async def test_missing_id_token_reported(
    client: OidcClient, provider_stub: fake.FakeProvider
) -> None:
    """Ответ без ``id_token`` бесполезен: личность подтвердить нечем."""
    provider_stub.set_token_response(access_token=fake.ACCESS_TOKEN)
    provider = _provider()
    with pytest.raises(OidcError, match="не вернул id_token"):
        await client.exchange_code(
            provider,
            await client.metadata(provider),
            code="c",
            code_verifier="v",
            redirect_uri="https://helpdesk.test/auth/callback",
        )


# --- Проверка id_token -------------------------------------------------------- #


async def test_valid_token_accepted(client: OidcClient) -> None:
    """Правильный токен проходит все проверки."""
    claims = await _verify(client, fake.id_token(nonce=NONCE, groups=["helpdesk-agents"]))
    assert claims["sub"] == fake.SUBJECT
    assert claims["email"] == fake.EMAIL
    assert claims["groups"] == ["helpdesk-agents"]


async def test_foreign_issuer_rejected(client: OidcClient) -> None:
    """Токен другого издателя не принимается."""
    with pytest.raises(OidcError, match="не прошёл проверку"):
        await _verify(client, fake.id_token(nonce=NONCE, issuer="https://evil.test/"))


async def test_foreign_audience_rejected(client: OidcClient) -> None:
    """Токен, выпущенный для другого клиента, не принимается."""
    with pytest.raises(OidcError, match="не прошёл проверку"):
        await _verify(client, fake.id_token(nonce=NONCE, audience="другое-приложение"))


async def test_expired_token_rejected(client: OidcClient) -> None:
    """Истёкший токен не принимается."""
    with pytest.raises(OidcError, match="не прошёл проверку"):
        await _verify(client, fake.id_token(nonce=NONCE, issued_at=1_700_000_000))


async def test_wrong_nonce_rejected(client: OidcClient) -> None:
    """Токен, полученный в другой попытке входа, не принимается.

    Без сверки принимается `id_token`, добытый заранее и подставленный жертве.
    """
    with pytest.raises(OidcError, match="nonce"):
        await _verify(client, fake.id_token(nonce="чужой-nonce"))


async def test_missing_nonce_rejected(client: OidcClient) -> None:
    """Токен без ``nonce`` не связан ни с какой попыткой входа."""
    with pytest.raises(OidcError, match="nonce"):
        await _verify(client, fake.id_token(nonce=NONCE, omit=("nonce",)))


async def test_tampered_signature_rejected(client: OidcClient) -> None:
    """Токен, подписанный чужим ключом, не принимается."""
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(OidcError, match="не прошёл проверку"):
        await _verify(client, fake.id_token(nonce=NONCE, key=other))


async def test_unsigned_token_rejected(client: OidcClient) -> None:
    """Алгоритм ``none`` отвергается до обращения к ключам.

    Он и есть отсутствие подписи: приняв его, система поверила бы любому телу
    токена, собранному кем угодно.
    """
    with pytest.raises(OidcError, match="не разрешён"):
        await _verify(client, fake.id_token(nonce=NONCE, algorithm="none"))


async def test_symmetric_algorithm_rejected(client: OidcClient) -> None:
    """Подпись HS256 публичным ключом провайдера отвергается.

    Классическая подмена алгоритма: ключи из JWKS известны всем, и приняв
    симметричный алгоритм, мы бы проверяли подпись общедоступным секретом.
    """
    # Токен собирается вручную: PyJWT сам отказывается подписывать HMAC ключом в
    # формате PEM. Нападающий такой заботы лишён, поэтому проверять надо именно
    # нашу реакцию на готовую подделку.
    claims = {
        "iss": fake.ISSUER,
        "sub": fake.SUBJECT,
        "aud": fake.CLIENT_ID,
        "exp": 4_000_000_000,
        "iat": 1_800_000_000,
        "nonce": NONCE,
        "email": "attacker@example.com",
    }
    header = _b64({"alg": "HS256", "typ": "JWT", "kid": fake.KEY_ID})
    body = _b64(claims)
    signature = hmac.new(
        fake.public_key_pem().encode(), f"{header}.{body}".encode(), hashlib.sha256
    ).digest()
    forged = f"{header}.{body}.{base64.urlsafe_b64encode(signature).decode().rstrip('=')}"
    with pytest.raises(OidcError, match="не разрешён"):
        await _verify(client, forged)


async def test_at_hash_mismatch_rejected(client: OidcClient) -> None:
    """Access-токен из другой выдачи не принимается."""
    token = fake.id_token(nonce=NONCE, access_token="другой-access-токен")
    with pytest.raises(OidcError, match="at_hash"):
        await _verify(client, token, access_token=fake.ACCESS_TOKEN)


async def test_at_hash_absent_is_allowed(client: OidcClient) -> None:
    """В Authorization Code Flow claim необязателен."""
    token = fake.id_token(nonce=NONCE, access_token=None)
    assert await _verify(client, token, access_token=fake.ACCESS_TOKEN)


async def test_azp_required_for_several_audiences(client: OidcClient) -> None:
    """При нескольких получателях `azp` должен указывать на нас.

    Иначе принимался бы токен, выпущенный для другого клиента того же
    провайдера, и вход в чужое приложение открывал бы вход в это.
    """
    token = fake.id_token(
        nonce=NONCE,
        audience=[fake.CLIENT_ID, "другое-приложение"],
        extra={"azp": "другое-приложение"},
    )
    with pytest.raises(OidcError, match="azp"):
        await _verify(client, token)


async def test_azp_pointing_at_us_accepted(client: OidcClient) -> None:
    """Токен с несколькими получателями и верным `azp` проходит."""
    token = fake.id_token(
        nonce=NONCE,
        audience=[fake.CLIENT_ID, "другое-приложение"],
        extra={"azp": fake.CLIENT_ID},
    )
    assert await _verify(client, token)


async def test_token_without_subject_rejected(client: OidcClient) -> None:
    """Без ``sub`` личность не опознать."""
    with pytest.raises(OidcError, match="не прошёл проверку"):
        await _verify(client, fake.id_token(nonce=NONCE, omit=("sub",)))


# --- Ключи подписи ------------------------------------------------------------ #


async def test_jwks_is_cached(client: OidcClient, provider_stub: fake.FakeProvider) -> None:
    """Ключи читаются один раз на несколько входов."""
    await _verify(client, fake.id_token(nonce=NONCE))
    await _verify(client, fake.id_token(nonce=NONCE))
    assert provider_stub.count("/jwks") == 1


async def test_rotated_key_is_picked_up(
    client: OidcClient, provider_stub: fake.FakeProvider
) -> None:
    """Смена ключа провайдером не ломает вход.

    Неизвестный ``kid`` — штатная ситуация: набор перечитывается.
    """
    await _verify(client, fake.id_token(nonce=NONCE))
    provider_stub.jwks_document = fake.jwks("test-key-2")

    assert await _verify(client, fake.id_token(nonce=NONCE, key_id="test-key-2"))
    assert provider_stub.count("/jwks") == 2


async def test_unknown_key_does_not_hammer_provider(
    client: OidcClient, provider_stub: fake.FakeProvider
) -> None:
    """Подставленный ``kid`` не превращает каждый запрос в обращение к провайдеру.

    Иначе вход становится усилителем отказа в обслуживании: один запрос к нам —
    один запрос к провайдеру, и защищать приходится уже его.
    """
    await _verify(client, fake.id_token(nonce=NONCE))
    before = provider_stub.count("/jwks")

    for _ in range(5):
        with pytest.raises(OidcError):
            await _verify(client, fake.id_token(nonce=NONCE, key_id="несуществующий"))

    assert provider_stub.count("/jwks") == before + 1
