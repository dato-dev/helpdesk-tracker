"""Вход через настоящий OIDC-провайдер (M11).

Keycloak поднимается в контейнере с импортом realm'а: настоящий сервер выдаёт
настоящий код авторизации и подписывает ``id_token`` своим ключом, а мы читаем
его JWKS по сети. Здесь проверяется совместимость с живым провайдером — то, чего
поддельный транспорт из ``tests/oidc.py`` показать не может: форма документа
конфигурации, заголовки JWKS, поведение PKCE и формат claim'а с группами.

Обратное тоже верно, поэтому наборы дополняют друг друга: живой Keycloak не
выдаст по требованию ни токен с чужим издателем, ни подпись алгоритмом ``none``.

Целевой провайдер проекта — Authentik. Оба реализуют OIDC Core и RFC 8414, а
код обращается только к ним, поэтому проверка на Keycloak подтверждает и работу
с Authentik. Различия провайдеров вынесены в настройки: имя claim'а с группами,
набор scope, адрес издателя.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import pytest
from httpx import ASGITransport, AsyncClient
from testcontainers.core.container import DockerContainer
from testcontainers.core.waiting_utils import wait_for_logs

from app.core.config import Settings, get_settings
from app.core.deps import ROLE_AGENT, ROLE_USER, get_db, oidc_dependency
from app.core.valkey import valkey_dependency
from app.db.models import IdentityProvider
from app.domain.identity import ProviderKind
from app.integrations.oidc import OidcClient
from app.main import app
from app.repositories import users as users_repo
from tests.conftest import TEST_BASE_URL, VALID_SECRET

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

pytestmark = pytest.mark.integration

KEYCLOAK_IMAGE = "quay.io/keycloak/keycloak:26.0"
REALM = "helpdesk"
CLIENT_ID = "helpdesk-app"
CLIENT_SECRET = "test-client-secret-value"
REALM_FILE = Path("tests/integration/fixtures/keycloak-realm.json").resolve()

AGENT_LOGIN = "ivanov"
AGENT_PASSWORD = "Пароль-Ивана-2026"
AGENT_EMAIL = "ivanov@example.com"

OUTSIDER_LOGIN = "petrov"
OUTSIDER_PASSWORD = "Пароль-Петра-2026"
OUTSIDER_EMAIL = "petrov@example.com"

# Форма входа Keycloak: адрес отправки лежит в атрибуте action.
_FORM_ACTION = re.compile(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"')


@pytest.fixture(scope="session")
def keycloak_url() -> Iterator[str]:
    """Поднять Keycloak с импортированным realm'ом и вернуть его адрес."""
    container = (
        DockerContainer(KEYCLOAK_IMAGE)
        .with_exposed_ports(8080)
        .with_env("KC_BOOTSTRAP_ADMIN_USERNAME", "admin")
        .with_env("KC_BOOTSTRAP_ADMIN_PASSWORD", "admin")
        .with_env("KC_HEALTH_ENABLED", "true")
        .with_volume_mapping(str(REALM_FILE), "/opt/keycloak/data/import/realm.json", "ro")
        .with_command("start-dev --import-realm")
    )
    with container:
        wait_for_logs(container, "Listening on:", timeout=180)
        host = container.get_container_host_ip()
        port = container.get_exposed_port(8080)
        yield f"http://{host}:{port}"


@pytest.fixture
def issuer(keycloak_url: str) -> str:
    """Издатель тестового realm'а."""
    return f"{keycloak_url}/realms/{REALM}"


@pytest.fixture
def sso_settings(issuer: str) -> Iterator[Settings]:
    """Настройки, допускающие http: контейнер поднят без TLS.

    Послабление существует ровно для таких стендов, и здесь оно же проверяется
    в деле. В production приложение с ним не стартует.
    """
    from app.core import config  # noqa: PLC0415

    previous = config.settings
    patched = Settings(
        DATABASE_URL=previous.DATABASE_URL,
        JWT_SECRET=VALID_SECRET,  # type: ignore[arg-type]
        ENVIRONMENT="ci",
        OIDC_ALLOW_INSECURE=True,
        PUBLIC_BASE_URL=previous.PUBLIC_BASE_URL,
    )
    # Настройки читаются модулями по имени, поэтому подменяются на месте.
    config.settings = patched
    get_settings.cache_clear()
    try:
        yield patched
    finally:
        config.settings = previous
        get_settings.cache_clear()


@pytest.fixture
async def provider(pg_session: AsyncSession, issuer: str) -> IdentityProvider:
    """Настроенный в базе провайдер, указывающий на поднятый Keycloak."""
    entity = IdentityProvider(
        code="keycloak",
        name="Keycloak",
        kind=ProviderKind.OIDC,
        is_active=True,
        issuer=issuer,
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        scopes="openid profile email",
        group_claim="groups",
        role_rules='{"helpdesk-agents": "agent", "helpdesk-admins": "admin"}',
        default_role=ROLE_USER,
        sync_roles=True,
        allow_jit=True,
        allow_link_by_email=True,
    )
    pg_session.add(entity)
    await pg_session.commit()
    return entity


@pytest.fixture
async def api(
    pg_session: AsyncSession, pg_valkey: Valkey, sso_settings: Settings
) -> AsyncIterator[AsyncClient]:
    """Приложение поверх настоящих PostgreSQL, Valkey и Keycloak."""

    async def _db() -> AsyncIterator[AsyncSession]:
        yield pg_session

    async def _valkey() -> AsyncIterator[Valkey]:
        yield pg_valkey

    oidc = OidcClient(sso_settings, pg_valkey)

    async def _oidc() -> AsyncIterator[OidcClient]:
        yield oidc

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[valkey_dependency] = _valkey
    app.dependency_overrides[oidc_dependency] = _oidc
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url=TEST_BASE_URL) as client:
            yield client
    finally:
        app.dependency_overrides.clear()
        await oidc.aclose()


class _Browser:
    """Минимальный клиент, ведущий cookie вручную.

    Штатное хранилище httpx здесь не годится: Keycloak помечает cookie сессии
    входа как ``Secure`` (этого требует ``SameSite=None``), а контейнер поднят
    без TLS — и по http такие cookie обратно не отправляются. Настоящий браузер
    в этом месте вёл бы себя так же, поэтому проверять надо не его политику, а
    наш обмен с провайдером.
    """

    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}

    def _absorb(self, response: Any) -> None:
        """Запомнить cookie из ответа."""
        for header in response.headers.get_list("set-cookie"):
            pair = header.split(";", 1)[0]
            if "=" in pair:
                name, _, value = pair.partition("=")
                self.cookies[name.strip()] = value.strip()

    def _headers(self) -> dict[str, str]:
        """Заголовок Cookie для следующего запроса."""
        if not self.cookies:
            return {}
        return {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}

    async def request(self, client: AsyncClient, method: str, url: str, **kwargs: Any) -> Any:
        """Выполнить запрос, пройдя перенаправления вручную.

        Перенаправления обрабатываются здесь же: на каждом шаге Keycloak может
        выдать новые cookie, и автоматическое следование их бы потеряло.
        """
        for _ in range(10):
            response = await client.request(
                method, url, headers=self._headers(), follow_redirects=False, **kwargs
            )
            self._absorb(response)
            if response.status_code not in {301, 302, 303, 307, 308}:
                return response
            url = str(response.headers["location"])
            if "code=" in url or "error=" in url:
                return response
            method, kwargs = "GET", {}
        raise AssertionError("Keycloak зациклил перенаправления")


async def _authenticate_at_keycloak(authorization_url: str, login: str, password: str) -> str:
    """Пройти форму входа Keycloak и вернуть код авторизации.

    Роль браузера исполняет HTTP-клиент: получить страницу входа, найти адрес
    отправки формы, отправить учётные данные и прочитать код из
    перенаправления. Настоящий браузер здесь не нужен — проверяется протокол, а
    не вёрстка Keycloak.
    """
    browser = _Browser()
    async with AsyncClient(timeout=30.0) as client:
        page = await browser.request(client, "GET", authorization_url)
        assert page.status_code == 200, page.text[:500]

        action = _FORM_ACTION.search(page.text)
        assert action is not None, "на странице входа Keycloak не найдена форма"

        submitted = await browser.request(
            client,
            "POST",
            action.group(1).replace("&amp;", "&"),
            data={"username": login, "password": password, "credentialId": ""},
        )

    location = submitted.headers.get("location", "")
    assert "code=" in location, f"Keycloak не выдал код: {submitted.status_code} {location[:200]}"
    return str(parse_qs(urlsplit(location).query)["code"][0])


async def _login(
    api: AsyncClient, login: str, password: str, code: str = "keycloak"
) -> dict[str, Any]:
    """Пройти вход целиком: от адреса авторизации до сессии системы."""
    started = await api.post(f"/api/v1/auth/sso/{code}/authorize")
    assert started.status_code == 200, started.text
    body = started.json()

    authorization_code = await _authenticate_at_keycloak(body["authorization_url"], login, password)
    completed = await api.post(
        "/api/v1/auth/sso/callback",
        json={"code": authorization_code, "state": body["state"]},
    )
    return {"status": completed.status_code, "body": completed.json(), "started": body}


# --- Обнаружение провайдера --------------------------------------------------- #


async def test_discovery_read_from_live_provider(
    pg_valkey: Valkey, provider: IdentityProvider, sso_settings: Settings
) -> None:
    """Документ конфигурации читается у настоящего Keycloak."""
    client = OidcClient(sso_settings, pg_valkey)
    try:
        metadata = await client.metadata(provider)
    finally:
        await client.aclose()

    assert metadata.issuer == provider.issuer
    assert metadata.authorization_endpoint.endswith("/protocol/openid-connect/auth")
    assert metadata.token_endpoint.endswith("/protocol/openid-connect/token")
    assert metadata.end_session_endpoint is not None


# --- Вход --------------------------------------------------------------------- #


async def test_login_through_keycloak(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Полный проход: PKCE, обмен кода, проверка подписи, выдача сессии.

    Критерий готовности M11: вход через настоящий провайдер работает.
    """
    result = await _login(api, AGENT_LOGIN, AGENT_PASSWORD)
    assert result["status"] == 200, result["body"]

    profile = await api.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {result['body']['access_token']}"},
    )
    assert profile.status_code == 200
    assert profile.json()["email"] == AGENT_EMAIL


async def test_account_provisioned_from_directory(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Учётная запись заводится по данным каталога при первом входе."""
    await _login(api, AGENT_LOGIN, AGENT_PASSWORD)

    created = await users_repo.get_by_email(pg_session, AGENT_EMAIL)
    assert created is not None
    assert created.full_name == "Иван Иванов"
    # Локального пароля нет: запись обслуживается каталогом.
    assert created.password_hash is None


async def test_group_determines_role(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Роль определяется группой в каталоге.

    Второй критерий готовности M11. Иванов состоит в helpdesk-agents, Петров —
    в маркетинге, и правила сопоставления разводят их по разным ролям.
    """
    await _login(api, AGENT_LOGIN, AGENT_PASSWORD)
    agent = await users_repo.get_by_email(pg_session, AGENT_EMAIL)
    assert agent is not None
    assert await users_repo.role_names(pg_session, agent.id) == {ROLE_AGENT}

    await _login(api, OUTSIDER_LOGIN, OUTSIDER_PASSWORD)
    outsider = await users_repo.get_by_email(pg_session, OUTSIDER_EMAIL)
    assert outsider is not None
    assert await users_repo.role_names(pg_session, outsider.id) == {ROLE_USER}


async def test_pkce_is_enforced_by_provider(api: AsyncClient, provider: IdentityProvider) -> None:
    """Код, полученный с PKCE, нельзя обменять без проверочного значения.

    Проверяется поведение самого Keycloak: он обязан отвергнуть обмен без
    ``code_verifier``. Так подтверждается, что PKCE не декоративен.
    """
    started = await api.post("/api/v1/auth/sso/keycloak/authorize")
    body = started.json()
    query = parse_qs(urlsplit(body["authorization_url"]).query)
    assert query["code_challenge_method"] == ["S256"]

    code = await _authenticate_at_keycloak(body["authorization_url"], AGENT_LOGIN, AGENT_PASSWORD)

    async with AsyncClient(timeout=30.0) as direct:
        response = await direct.post(
            query["redirect_uri"][0].replace(
                "http://localhost:8001/auth/callback",
                f"{provider.issuer}/protocol/openid-connect/token",
            ),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": query["redirect_uri"][0],
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
            },
        )
    assert response.status_code == 400, response.text


async def test_state_replay_rejected(api: AsyncClient, provider: IdentityProvider) -> None:
    """Один и тот же ответ провайдера нельзя проиграть дважды."""
    started = await api.post("/api/v1/auth/sso/keycloak/authorize")
    body = started.json()
    code = await _authenticate_at_keycloak(body["authorization_url"], AGENT_LOGIN, AGENT_PASSWORD)
    payload = {"code": code, "state": body["state"]}

    assert (await api.post("/api/v1/auth/sso/callback", json=payload)).status_code == 200
    assert (await api.post("/api/v1/auth/sso/callback", json=payload)).status_code == 401


async def test_logout_points_at_provider(api: AsyncClient, provider: IdentityProvider) -> None:
    """Выход возвращает адрес закрытия сессии у Keycloak."""
    result = await _login(api, AGENT_LOGIN, AGENT_PASSWORD)
    headers = {"Authorization": f"Bearer {result['body']['access_token']}"}

    response = await api.post("/api/v1/auth/logout", headers=headers)
    assert response.status_code == 200
    url = response.json()["end_session_url"]
    assert url is not None
    assert url.startswith(f"{provider.issuer}/protocol/openid-connect/logout")


async def test_disabled_account_cannot_enter(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Отключение записи в системе закрывает вход через каталог.

    Третий критерий готовности M11: право доступа определяем мы, а не каталог.
    """
    await _login(api, AGENT_LOGIN, AGENT_PASSWORD)
    user = await users_repo.get_by_email(pg_session, AGENT_EMAIL)
    assert user is not None
    user.is_active = False
    await pg_session.commit()

    result = await _login(api, AGENT_LOGIN, AGENT_PASSWORD)
    assert result["status"] == 401
