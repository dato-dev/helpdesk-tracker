"""Вход через внешнего провайдера от начала до конца (M11).

Провайдер поддельный только транспортом: ключи, подпись и документы настоящие
(см. ``tests/oidc.py``). Проверяется наш код целиком — от адреса авторизации до
выданной сессии и назначенных ролей.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import pytest

from app.core.deps import ROLE_AGENT, ROLE_USER, oidc_dependency
from app.db.models import IdentityProvider
from app.domain.identity import ProviderKind, pkce_challenge
from app.integrations.oidc import OidcClient
from app.main import app
from app.repositories import users as users_repo
from tests import factories
from tests import oidc as fake

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fakeredis import FakeAsyncValkey
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

PROVIDER_CODE = "authentik"
ROLE_RULES = '{"helpdesk-agents": "agent", "helpdesk-admins": "admin"}'


@pytest.fixture
def provider_stub() -> fake.FakeProvider:
    """Провайдер с настоящими ключами и подписью."""
    return fake.FakeProvider()


@pytest.fixture
async def sso(
    client: AsyncClient,
    seeded_db: AsyncSession,
    valkey: FakeAsyncValkey,
    provider_stub: fake.FakeProvider,
) -> AsyncIterator[fake.FakeProvider]:
    """Подключить провайдера к приложению и подменить транспорт к нему."""
    seeded_db.add(_provider())
    await seeded_db.commit()

    oidc = OidcClient(_settings(), valkey, provider_stub.client())

    async def _oidc() -> AsyncIterator[OidcClient]:
        yield oidc

    app.dependency_overrides[oidc_dependency] = _oidc
    try:
        yield provider_stub
    finally:
        app.dependency_overrides.pop(oidc_dependency, None)


def _settings() -> Any:
    """Настройки приложения — провайдеру нужны только таймауты и кэш."""
    from app.core.config import settings  # noqa: PLC0415

    return settings


def _provider(**overrides: Any) -> IdentityProvider:
    """Настроенный провайдер для базы."""
    fields: dict[str, Any] = {
        "code": PROVIDER_CODE,
        "name": "Authentik",
        "kind": ProviderKind.OIDC,
        "is_active": True,
        "issuer": fake.ISSUER,
        "client_id": fake.CLIENT_ID,
        "client_secret": fake.CLIENT_SECRET,
        "scopes": "openid profile email",
        "group_claim": "groups",
        "role_rules": ROLE_RULES,
        "default_role": ROLE_USER,
        "sync_roles": True,
        "allow_jit": True,
        "allow_link_by_email": True,
    }
    return IdentityProvider(**{**fields, **overrides})


async def _authorize(client: AsyncClient, code: str = PROVIDER_CODE) -> dict[str, str]:
    """Начать вход и разобрать адрес перехода к провайдеру."""
    response = await client.post(f"/api/v1/auth/sso/{code}/authorize")
    assert response.status_code == 200, response.text
    body = response.json()
    parsed = parse_qs(urlsplit(body["authorization_url"]).query)
    query = {key: value[0] for key, value in parsed.items()}
    return {**query, "state": body["state"], "url": body["authorization_url"]}


async def _login(client: AsyncClient, stub: fake.FakeProvider, **token: Any) -> dict[str, Any]:
    """Пройти вход целиком и вернуть ответ обмена кода."""
    started = await _authorize(client)
    # Загаданное значение можно подменить: так тест на чужой nonce отличается от
    # успешного входа ровно одним аргументом.
    nonce = token.pop("nonce", started["nonce"])
    stub.set_token_response(
        id_token=fake.id_token(nonce=nonce, **token),
        access_token=fake.ACCESS_TOKEN,
    )
    response = await client.post(
        "/api/v1/auth/sso/callback", json={"code": "код-от-провайдера", "state": started["state"]}
    )
    return {"status": response.status_code, "body": response.json(), "response": response}


# --- Список провайдеров -------------------------------------------------------- #


async def test_providers_listed_without_token(client: AsyncClient, sso: fake.FakeProvider) -> None:
    """Экран входа получает список провайдеров без аутентификации.

    Иначе кнопку «войти через ...» нарисовать нечем: токена на этом шаге ещё нет.
    """
    response = await client.get("/api/v1/auth/sso/providers")
    assert response.status_code == 200
    assert [item["code"] for item in response.json()] == [PROVIDER_CODE]


async def test_public_list_hides_configuration(client: AsyncClient, sso: fake.FakeProvider) -> None:
    """Анониму не сообщается ни издатель, ни идентификатор клиента."""
    body = await client.get("/api/v1/auth/sso/providers")
    payload = str(body.json())
    assert fake.CLIENT_ID not in payload
    assert fake.CLIENT_SECRET not in payload
    assert fake.ISSUER not in payload


async def test_disabled_provider_is_hidden(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Отключённый провайдер исчезает с экрана входа."""
    from sqlalchemy import update  # noqa: PLC0415

    await seeded_db.execute(update(IdentityProvider).values(is_active=False))
    await seeded_db.commit()

    assert (await client.get("/api/v1/auth/sso/providers")).json() == []


# --- Начало входа --------------------------------------------------------------- #


async def test_authorization_url_carries_pkce_and_nonce(
    client: AsyncClient, sso: fake.FakeProvider
) -> None:
    """В адресе перехода есть проверочное значение PKCE и nonce."""
    started = await _authorize(client)

    assert started["response_type"] == "code"
    assert started["client_id"] == fake.CLIENT_ID
    assert started["code_challenge_method"] == "S256"
    assert started["code_challenge"]
    assert started["nonce"]
    assert started["scope"] == "openid profile email"


async def test_redirect_uri_comes_from_settings(
    client: AsyncClient, sso: fake.FakeProvider
) -> None:
    """Адрес возврата берётся из настроек, а не из запроса.

    Принятый от клиента `redirect_uri` — открытое перенаправление: по нему код
    авторизации уезжает на чужой адрес.
    """
    from app.core.config import settings  # noqa: PLC0415

    started = await _authorize(client)
    assert started["redirect_uri"] == settings.oidc_redirect_uri


async def test_challenge_matches_stored_verifier(
    client: AsyncClient, valkey: FakeAsyncValkey, sso: fake.FakeProvider
) -> None:
    """Отправленное проверочное значение соответствует сохранённому секрету."""
    import json  # noqa: PLC0415

    started = await _authorize(client)
    stored = json.loads(await valkey.get(f"oidc:state:{started['state']}"))
    assert pkce_challenge(stored["verifier"]) == started["code_challenge"]
    assert stored["nonce"] == started["nonce"]


async def test_unknown_provider_rejected(client: AsyncClient, sso: fake.FakeProvider) -> None:
    """Несуществующий провайдер — отказ во входе."""
    assert (await client.post("/api/v1/auth/sso/неизвестный/authorize")).status_code == 401


async def test_disabled_provider_refuses_login(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Отключение провайдера прекращает вход немедленно."""
    from sqlalchemy import update  # noqa: PLC0415

    await seeded_db.execute(update(IdentityProvider).values(is_active=False))
    await seeded_db.commit()

    response = await client.post(f"/api/v1/auth/sso/{PROVIDER_CODE}/authorize")
    assert response.status_code == 401


# --- Завершение входа ----------------------------------------------------------- #


async def test_first_login_creates_account(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Учётная запись заводится при первом входе (JIT-provisioning)."""
    result = await _login(client, sso, groups=["helpdesk-agents"])
    assert result["status"] == 200, result["body"]

    created = await users_repo.get_by_email(seeded_db, fake.EMAIL)
    assert created is not None
    assert created.full_name == "Иван Иванов"
    assert await users_repo.role_names(seeded_db, created.id) == {ROLE_AGENT}


async def test_login_issues_session(client: AsyncClient, sso: fake.FakeProvider) -> None:
    """Вход выдаёт токены системы, а не токены провайдера.

    Провайдер отвечает за то, кто вы, а не за то, сколько действует ваш доступ.
    """
    result = await _login(client, sso, groups=["helpdesk-agents"])
    token = result["body"]["access_token"]

    profile = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert profile.status_code == 200
    assert profile.json()["email"] == fake.EMAIL
    assert result["body"]["access_token"] != fake.ACCESS_TOKEN


async def test_second_login_reuses_account(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Повторный вход не заводит вторую запись."""
    await _login(client, sso, groups=["helpdesk-agents"])
    await _login(client, sso, groups=["helpdesk-agents"])

    from sqlalchemy import func, select  # noqa: PLC0415

    from app.db.models import User  # noqa: PLC0415

    total = await seeded_db.scalar(
        select(func.count()).select_from(User).where(User.email == fake.EMAIL)
    )
    assert total == 1


async def test_state_is_single_use(client: AsyncClient, sso: fake.FakeProvider) -> None:
    """Повторный обмен по тому же ``state`` не проходит.

    Это и есть защита от проигрывания: перехваченный ответ провайдера нельзя
    использовать второй раз.
    """
    started = await _authorize(client)
    sso.set_token_response(
        id_token=fake.id_token(nonce=started["nonce"]), access_token=fake.ACCESS_TOKEN
    )
    body = {"code": "код", "state": started["state"]}

    assert (await client.post("/api/v1/auth/sso/callback", json=body)).status_code == 200
    assert (await client.post("/api/v1/auth/sso/callback", json=body)).status_code == 401


async def test_unknown_state_rejected(client: AsyncClient, sso: fake.FakeProvider) -> None:
    """Обмен без начатой попытки входа не проходит."""
    response = await client.post(
        "/api/v1/auth/sso/callback", json={"code": "код", "state": "выдуманное-значение"}
    )
    assert response.status_code == 401


async def test_provider_rejection_is_not_server_error(
    client: AsyncClient, sso: fake.FakeProvider
) -> None:
    """Отказ провайдера — 401, а не 500."""
    started = await _authorize(client)
    sso.token_status = 400
    response = await client.post(
        "/api/v1/auth/sso/callback", json={"code": "код", "state": started["state"]}
    )
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/problem+json"


async def test_token_from_other_attempt_rejected(
    client: AsyncClient, sso: fake.FakeProvider
) -> None:
    """Токен с чужим ``nonce`` не принимается."""
    result = await _login(client, sso, nonce="подставленный-nonce")
    assert result["status"] == 401


# --- Заведение и связывание ----------------------------------------------------- #


async def test_jit_disabled_refuses_unknown_person(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Без автоматического заведения незнакомец не входит."""
    from sqlalchemy import update  # noqa: PLC0415

    await seeded_db.execute(update(IdentityProvider).values(allow_jit=False))
    await seeded_db.commit()

    result = await _login(client, sso, groups=["helpdesk-agents"])
    assert result["status"] == 401
    assert await users_repo.get_by_email(seeded_db, fake.EMAIL) is None


async def test_verified_email_links_existing_account(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Подтверждённый адрес связывает вход с существующей записью."""
    existing = await factories.create_user(seeded_db, email=fake.EMAIL, role=ROLE_USER)
    await seeded_db.commit()

    result = await _login(client, sso, groups=["helpdesk-agents"])
    assert result["status"] == 200

    token = result["body"]["access_token"]
    profile = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert profile.json()["id"] == str(existing.id)


async def test_unverified_email_does_not_link(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Без подтверждения адреса связывание не выполняется.

    Провайдер, не проверяющий почту, иначе позволил бы захватить чужую учётную
    запись — достаточно назваться её адресом.
    """
    await factories.create_user(seeded_db, email=fake.EMAIL, role=ROLE_USER)
    await seeded_db.commit()

    result = await _login(client, sso, email_verified=False)
    assert result["status"] == 401


async def test_linking_can_be_forbidden(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Связывание по адресу отключается настройкой провайдера."""
    from sqlalchemy import update  # noqa: PLC0415

    await factories.create_user(seeded_db, email=fake.EMAIL, role=ROLE_USER)
    await seeded_db.execute(update(IdentityProvider).values(allow_link_by_email=False))
    await seeded_db.commit()

    assert (await _login(client, sso))["status"] == 401


async def test_foreign_domain_refused(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Адрес постороннего домена не входит.

    Ограничение нужно провайдерам с открытой регистрацией: без него в систему
    войдёт любой владелец учётной записи в этом облаке.
    """
    from sqlalchemy import update  # noqa: PLC0415

    await seeded_db.execute(update(IdentityProvider).values(email_domains="corp.example.com"))
    await seeded_db.commit()

    assert (await _login(client, sso))["status"] == 401


async def test_token_without_email_refused(client: AsyncClient, sso: fake.FakeProvider) -> None:
    """Без адреса запись не завести и уведомление не отправить."""
    assert (await _login(client, sso, email=None))["status"] == 401


# --- Роли ------------------------------------------------------------------------ #


async def test_roles_follow_directory_groups(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Смена группы в каталоге меняет роль при следующем входе."""
    await _login(client, sso, groups=["helpdesk-admins"])
    user = await users_repo.get_by_email(seeded_db, fake.EMAIL)
    assert user is not None
    user_id = user.id
    assert await users_repo.role_names(seeded_db, user_id) == {"admin"}

    await _login(client, sso, groups=["helpdesk-agents"])
    assert await users_repo.role_names(seeded_db, user_id) == {ROLE_AGENT}


async def test_default_role_when_no_group_matched(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Без совпавших групп выдаётся роль по умолчанию."""
    await _login(client, sso, groups=["маркетинг"])
    user = await users_repo.get_by_email(seeded_db, fake.EMAIL)
    assert user is not None
    assert await users_repo.role_names(seeded_db, user.id) == {ROLE_USER}


async def test_unmanaged_role_survives_sync(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Роль, не упомянутую в правилах, синхронизация не снимает.

    Иначе первый же вход администратора через SSO лишил бы его прав, выданных до
    подключения провайдера.
    """
    from sqlalchemy import update  # noqa: PLC0415

    # Правила распоряжаются только ролью agent; admin остаётся ручной.
    await seeded_db.execute(
        update(IdentityProvider).values(
            role_rules='{"helpdesk-agents": "agent"}', default_role=None
        )
    )
    existing = await factories.create_user(seeded_db, email=fake.EMAIL, role="admin")
    await seeded_db.commit()
    user_id = existing.id

    await _login(client, sso, groups=["helpdesk-agents"])
    assert await users_repo.role_names(seeded_db, user_id) == {"admin", ROLE_AGENT}


async def test_role_sync_can_be_disabled(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Отключённая синхронизация оставляет роли как есть."""
    from sqlalchemy import update  # noqa: PLC0415

    existing = await factories.create_user(seeded_db, email=fake.EMAIL, role=ROLE_USER)
    await seeded_db.execute(update(IdentityProvider).values(sync_roles=False))
    await seeded_db.commit()
    user_id = existing.id

    await _login(client, sso, groups=["helpdesk-admins"])
    assert await users_repo.role_names(seeded_db, user_id) == {ROLE_USER}


# --- Отключение и пароли ---------------------------------------------------------- #


async def test_disabled_account_cannot_enter_through_directory(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Отключённая в системе запись не входит и через каталог.

    Каталог отвечает за личность, а не за право доступа: отключение у нас должно
    закрывать вход любым путём.
    """
    await factories.create_user(seeded_db, email=fake.EMAIL, role=ROLE_USER, is_active=False)
    await seeded_db.commit()

    assert (await _login(client, sso))["status"] == 401


async def test_account_from_directory_has_no_local_password(
    client: AsyncClient, seeded_db: AsyncSession, sso: fake.FakeProvider
) -> None:
    """Запись, заведённая каталогом, не входит по паролю.

    Локального пароля у неё нет: подобрать его невозможно, а восстановление
    стало бы обходом каталога.
    """
    await _login(client, sso, groups=["helpdesk-agents"])
    created = await users_repo.get_by_email(seeded_db, fake.EMAIL)
    assert created is not None
    assert created.password_hash is None

    response = await client.post(
        "/api/v1/auth/login", json={"email": fake.EMAIL, "password": factories.PASSWORD}
    )
    assert response.status_code == 401
    # Формулировка та же, что на неверный пароль: иначе эндпоинт сообщал бы,
    # какие адреса принадлежат сотрудникам организации (SEC-06).
    assert response.json()["detail"] == "Неверный email или пароль"


async def test_linked_identity_visible_to_owner(
    client: AsyncClient, sso: fake.FakeProvider
) -> None:
    """Пользователь видит, с каким каталогом связана его запись."""
    result = await _login(client, sso, groups=["helpdesk-agents"])
    headers = {"Authorization": f"Bearer {result['body']['access_token']}"}

    identities = await client.get("/api/v1/auth/identities", headers=headers)
    assert identities.status_code == 200
    assert [item["provider_code"] for item in identities.json()] == [PROVIDER_CODE]
    assert identities.json()[0]["subject"] == fake.SUBJECT


# --- Выход ------------------------------------------------------------------------ #


async def test_logout_returns_provider_end_session(
    client: AsyncClient, sso: fake.FakeProvider
) -> None:
    """При выходе возвращается адрес закрытия сессии у провайдера.

    Без перехода по нему нажатие «Войти» немедленно вернёт пользователя обратно:
    сессия у провайдера осталась открытой.
    """
    result = await _login(client, sso, groups=["helpdesk-agents"])
    headers = {"Authorization": f"Bearer {result['body']['access_token']}"}

    response = await client.post("/api/v1/auth/logout", headers=headers)
    assert response.status_code == 200
    url = response.json()["end_session_url"]
    assert url is not None
    assert url.startswith(fake.ISSUER.rstrip("/") + "/end-session")
    assert "id_token_hint=" in url


async def test_local_logout_has_no_provider_url(
    client: AsyncClient, as_user: dict[str, str]
) -> None:
    """У сессии, открытой паролем, закрывать на стороне провайдера нечего."""
    response = await client.post("/api/v1/auth/logout", headers=as_user)
    assert response.json()["end_session_url"] is None
