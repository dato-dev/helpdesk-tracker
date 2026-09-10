"""Провайдер OIDC для тестов.

Не заглушка: настоящие ключи RSA, настоящая подпись, настоящие документы
конфигурации и JWKS по HTTP. Подменён только транспорт — вместо сети запросы
обслуживает ``httpx.MockTransport``.

Поднимать ради этих проверок настоящий Keycloak бессмысленно: он не выдаст по
требованию ни токен с чужим издателем, ни подпись алгоритмом ``none``, ни
рассогласованный ``at_hash``. Именно эти случаи и надо проверять — «счастливый
путь» проверяется отдельно, на живом провайдере в ``tests/integration``.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.domain.identity import access_token_hash

ISSUER = "https://id.test/application/o/helpdesk/"
CLIENT_ID = "helpdesk"
CLIENT_SECRET = "provider-client-secret-value"
SUBJECT = "1f2e3d4c-5b6a-7988-9a0b-1c2d3e4f5061"
EMAIL = "ivanov@example.com"
ACCESS_TOKEN = "provider-access-token-value"

# Ключ генерируется один раз на прогон: 2048 бит — это доли секунды, но на сотню
# тестов набежало бы заметно.
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KEY_ID = "test-key-1"


def jwks(key_id: str = KEY_ID) -> dict[str, Any]:
    """Набор ключей провайдера."""
    public = RSAAlgorithm.to_jwk(_KEY.public_key(), as_dict=True)
    return {"keys": [{**public, "kid": key_id, "use": "sig", "alg": "RS256"}]}


def public_key_pem() -> str:
    """Открытый ключ в PEM — для проверки подмены алгоритма на симметричный."""
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

    return (
        _KEY.public_key()
        .public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


def discovery(issuer: str = ISSUER) -> dict[str, Any]:
    """Документ конфигурации провайдера (RFC 8414)."""
    base = issuer.rstrip("/")
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{base}/authorize",
        "token_endpoint": f"{base}/token",
        "jwks_uri": f"{base}/jwks",
        "end_session_endpoint": f"{base}/end-session",
        "userinfo_endpoint": f"{base}/userinfo",
    }


def id_token(
    *,
    nonce: str,
    issuer: str = ISSUER,
    audience: Any = CLIENT_ID,
    subject: str = SUBJECT,
    email: str | None = EMAIL,
    email_verified: bool = True,
    groups: list[str] | None = None,
    algorithm: str = "RS256",
    key: Any = None,
    key_id: str | None = KEY_ID,
    access_token: str | None = ACCESS_TOKEN,
    expires_in: int = 300,
    issued_at: int | None = None,
    extra: dict[str, Any] | None = None,
    omit: tuple[str, ...] = (),
) -> str:
    """Подписать ``id_token``.

    Все отклонения от правильного токена задаются параметрами: подменённый
    издатель, чужая аудитория, истёкший срок, другой алгоритм. Так тест на
    отказ отличается от теста на успех ровно одним аргументом.
    """
    now = issued_at if issued_at is not None else int(time.time())
    claims: dict[str, Any] = {
        "iss": issuer,
        "sub": subject,
        "aud": audience,
        "iat": now,
        "exp": now + expires_in,
        "nonce": nonce,
        "name": "Иван Иванов",
    }
    if email is not None:
        claims["email"] = email
        claims["email_verified"] = email_verified
    if groups is not None:
        claims["groups"] = groups
    if access_token is not None and algorithm != "none":
        claims["at_hash"] = access_token_hash(algorithm, access_token)
    if extra:
        claims.update(extra)
    for name in omit:
        claims.pop(name, None)

    headers = {"kid": key_id} if key_id is not None else {}
    if algorithm == "none":
        # Подпись отсутствует: заголовок и полезная нагрузка с пустым третьим
        # сегментом. PyJWT такой токен подписать откажется, собираем вручную.
        import base64  # noqa: PLC0415

        def segment(value: dict[str, Any]) -> str:
            raw = json.dumps(value, separators=(",", ":")).encode()
            return base64.urlsafe_b64encode(raw).decode().rstrip("=")

        return f"{segment({'alg': 'none', 'typ': 'JWT'})}.{segment(claims)}."

    return jwt.encode(claims, key or _KEY, algorithm=algorithm, headers=headers)


class FakeProvider:
    """Транспорт, отвечающий на запросы к провайдеру."""

    def __init__(
        self,
        *,
        issuer: str = ISSUER,
        discovery_document: dict[str, Any] | None = None,
        jwks_document: dict[str, Any] | None = None,
        token_response: dict[str, Any] | None = None,
        token_status: int = 200,
    ) -> None:
        self.issuer = issuer
        self.discovery_document = discovery_document or discovery(issuer)
        self.jwks_document = jwks_document or jwks()
        self.token_response = token_response
        self.token_status = token_status
        # Журнал обращений: по нему тест проверяет, что ключи кэшируются, а
        # PKCE и redirect_uri действительно уходят провайдеру.
        self.requests: list[httpx.Request] = []

    def set_token_response(self, **payload: Any) -> None:
        """Задать ответ token endpoint."""
        self.token_response = payload

    def count(self, suffix: str) -> int:
        """Сколько раз запрашивали адрес, оканчивающийся на ``suffix``."""
        return sum(1 for item in self.requests if item.url.path.endswith(suffix))

    def form(self, suffix: str) -> dict[str, str]:
        """Тело последнего запроса к адресу."""
        request = next(item for item in reversed(self.requests) if item.url.path.endswith(suffix))
        return dict(httpx.QueryParams(request.content.decode()))

    def handler(self, request: httpx.Request) -> httpx.Response:
        """Обслужить запрос к провайдеру."""
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(200, json=self.discovery_document)
        if path.endswith("/jwks"):
            return httpx.Response(200, json=self.jwks_document)
        if path.endswith("/token"):
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            return httpx.Response(200, json=self.token_response or {})
        return httpx.Response(404, json={"error": "not_found"})

    def client(self) -> httpx.AsyncClient:
        """HTTP-клиент, обслуживаемый этим провайдером."""
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
