"""Настройка внешних провайдеров: доступ и гигиена секрета (M11)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests import factories

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession

OIDC_SECRET = "секрет-выданный-провайдером"
LDAP_SECRET = "пароль-служебной-записи"

# Аннотации явные: без них mypy выводит object и распаковка вложенных блоков
# в тестах перестаёт проверяться.
NEW_PROVIDER: dict[str, Any] = {
    "code": "authentik",
    "name": "Вход через Authentik",
    "kind": "oidc",
    "role_rules": {"helpdesk-admins": "admin", "helpdesk-agents": "agent"},
    "email_domains": "example.com",
    "oidc": {
        "issuer": "https://id.example.com/application/o/helpdesk/",
        "client_id": "helpdesk",
        "client_secret": OIDC_SECRET,
    },
}

NEW_DIRECTORY: dict[str, Any] = {
    "code": "corp-ldap",
    "name": "Корпоративный каталог",
    "kind": "ldap",
    "role_rules": {"helpdesk-agents": "agent"},
    "ldap": {
        "server_uri": "ldaps://dc.example.com:636",
        "tls_mode": "ldaps",
        "bind_dn": "cn=helpdesk,ou=service,dc=example,dc=com",
        "bind_password": LDAP_SECRET,
        "user_base_dn": "ou=people,dc=example,dc=com",
        "group_base_dn": "ou=groups,dc=example,dc=com",
        "group_filter": "(&(objectClass=groupOfNames)(member={dn}))",
    },
}


async def _create(client: AsyncClient, headers: dict[str, str], **extra: Any) -> dict[str, Any]:
    """Завести провайдера через API."""
    response = await client.post(
        "/api/v1/identity-providers/", json={**NEW_PROVIDER, **extra}, headers=headers
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


async def test_admin_creates_provider(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Администратор заводит провайдера, правила ролей сохраняются."""
    created = await _create(client, as_admin)
    assert created["code"] == "authentik"
    assert created["kind"] == "oidc"
    assert created["role_rules"] == NEW_PROVIDER["role_rules"]
    assert created["linked_accounts"] == 0
    assert created["oidc"]["client_id"] == "helpdesk"
    # Блок чужого типа остаётся пустым: параметры соединения не пересекаются.
    assert created["ldap"] is None


async def test_secret_is_never_returned(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Секрет клиента не отдаётся ни при создании, ни при чтении.

    Обмен кода требует самого секрета, а не его хэша, поэтому в базе он лежит
    открытым — тем важнее, чтобы наружу он не уходил ни разу.
    """
    await _create(client, as_admin)
    # Каталог отправляется целиком, а не слиянием: блок настроек чужого типа
    # в теле запроса отвергается проверкой схемы — см. отдельный тест ниже.
    directory = await client.post(
        "/api/v1/identity-providers/", json=NEW_DIRECTORY, headers=as_admin
    )
    assert directory.status_code == 201, directory.text

    listed = await client.get("/api/v1/identity-providers/", headers=as_admin)
    payload = str(listed.json())

    assert OIDC_SECRET not in payload
    assert LDAP_SECRET not in payload
    for item in listed.json()["items"]:
        single = await client.get(f"/api/v1/identity-providers/{item['id']}", headers=as_admin)
        body = str(single.json())
        assert "client_secret" not in body
        assert "bind_password" not in body


async def test_secret_can_be_replaced(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Забытый секрет заменяется новым, а не восстанавливается."""
    created = await _create(client, as_admin)
    response = await client.patch(
        f"/api/v1/identity-providers/{created['id']}",
        json={
            "oidc": {
                **NEW_PROVIDER["oidc"],
                "client_secret": "новый-секрет-провайдера",
            }
        },
        headers=as_admin,
    )
    assert response.status_code == 200
    assert "client_secret" not in str(response.json())


async def test_insecure_issuer_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Издатель по http не принимается.

    По этому адресу уходят секрет клиента и код авторизации: обмен кода даёт
    полный доступ к учётной записи.
    """
    response = await client.post(
        "/api/v1/identity-providers/",
        json={**NEW_PROVIDER, "oidc": {**NEW_PROVIDER["oidc"], "issuer": "http://id.example.com/"}},
        headers=as_admin,
    )
    assert response.status_code == 422
    assert "недопустима" in response.json()["detail"]


async def test_duplicate_code_rejected(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Код провайдера уникален: он стоит в адресе входа."""
    await _create(client, as_admin)
    response = await client.post("/api/v1/identity-providers/", json=NEW_PROVIDER, headers=as_admin)
    assert response.status_code == 409


@pytest.mark.parametrize("code", ["Authentik", "с пробелом", "a", "кириллица"])
async def test_code_must_be_url_safe(
    client: AsyncClient, as_admin: dict[str, str], code: str
) -> None:
    """Код ограничен латиницей: он попадает в адрес входа."""
    response = await client.post(
        "/api/v1/identity-providers/", json={**NEW_PROVIDER, "code": code}, headers=as_admin
    )
    assert response.status_code == 422


async def test_only_admin_manages_providers(
    client: AsyncClient, as_agent: dict[str, str], as_user: dict[str, str]
) -> None:
    """Провайдер решает, кто и с какими правами входит: это уровень организации."""
    for headers in (as_agent, as_user):
        assert (await client.get("/api/v1/identity-providers/", headers=headers)).status_code == 403
        created = await client.post(
            "/api/v1/identity-providers/", json=NEW_PROVIDER, headers=headers
        )
        assert created.status_code == 403


async def test_providers_require_token(client: AsyncClient) -> None:
    """Без токена раздел недоступен."""
    assert (await client.get("/api/v1/identity-providers/")).status_code == 401


async def test_linked_accounts_are_counted(
    client: AsyncClient, seeded_db: AsyncSession, as_admin: dict[str, str]
) -> None:
    """Видно, скольким людям провайдер открывает вход.

    Нужно перед удалением: администратор должен понимать, у кого пропадёт доступ.
    """
    from app.db.models import ExternalIdentity  # noqa: PLC0415

    provider = factories.identity_provider(code="keycloak", name="Keycloak")
    seeded_db.add(provider)
    await seeded_db.flush()
    user = await factories.create_user(seeded_db)
    seeded_db.add(
        ExternalIdentity(provider_id=provider.id, user_id=user.id, subject="abc", email=user.email)
    )
    await seeded_db.commit()

    response = await client.get(f"/api/v1/identity-providers/{provider.id}", headers=as_admin)
    assert response.json()["linked_accounts"] == 1


async def test_unknown_provider_gives_not_found(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Несуществующий провайдер — 404 с текстом, а не 500."""
    response = await client.get("/api/v1/identity-providers/9999", headers=as_admin)
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"


async def test_deleted_provider_disappears(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Удаление закрывает вход через провайдера."""
    created = await _create(client, as_admin)
    assert (
        await client.delete(f"/api/v1/identity-providers/{created['id']}", headers=as_admin)
    ).status_code == 204
    missing = await client.get(f"/api/v1/identity-providers/{created['id']}", headers=as_admin)
    assert missing.status_code == 404


# --- Каталоги LDAP ------------------------------------------------------------ #


async def test_admin_creates_directory(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Администратор заводит каталог, параметры соединения сохраняются."""
    response = await client.post(
        "/api/v1/identity-providers/", json=NEW_DIRECTORY, headers=as_admin
    )
    assert response.status_code == 201, response.text
    created = response.json()

    assert created["kind"] == "ldap"
    assert created["ldap"]["server_uri"] == "ldaps://dc.example.com:636"
    assert created["ldap"]["uid_attribute"] == "entryUUID"
    assert created["oidc"] is None


async def test_settings_must_match_kind(client: AsyncClient, as_admin: dict[str, str]) -> None:
    """Блок настроек чужого типа отвергается.

    Провайдер без своих параметров соединения сохранился бы успешно и сломался
    при первом входе — то есть у живого пользователя, а не у администратора.
    """
    both = await client.post(
        "/api/v1/identity-providers/",
        json={**NEW_DIRECTORY, "oidc": NEW_PROVIDER["oidc"]},
        headers=as_admin,
    )
    assert both.status_code == 422

    neither = await client.post(
        "/api/v1/identity-providers/",
        json={"code": "empty", "name": "Пустой", "kind": "ldap"},
        headers=as_admin,
    )
    assert neither.status_code == 422


async def test_plain_ldap_rejected_for_ldaps_mode(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Адрес ldap:// при режиме LDAPS не принимается.

    Несоответствие означало бы попытку подключиться без шифрования, а простой
    bind передаёт пароль пользователя открытым текстом.
    """
    response = await client.post(
        "/api/v1/identity-providers/",
        json={**NEW_DIRECTORY, "ldap": {**NEW_DIRECTORY["ldap"], "server_uri": "ldap://dc:389"}},
        headers=as_admin,
    )
    assert response.status_code == 422
    assert "ldaps://" in response.json()["detail"]


async def test_unverified_certificate_rejected(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Отключить проверку сертификата без явного разрешения нельзя.

    Шифрование без проверки защищает от пассивного перехвата, но не от подмены
    сервера, — а серверу уходит пароль пользователя.
    """
    response = await client.post(
        "/api/v1/identity-providers/",
        json={
            **NEW_DIRECTORY,
            "ldap": {**NEW_DIRECTORY["ldap"], "verify_certificate": False},
        },
        headers=as_admin,
    )
    assert response.status_code == 422
    assert "LDAP_ALLOW_INSECURE" in response.json()["detail"]


async def test_user_filter_needs_login_placeholder(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Фильтр без подстановки логина нашёл бы кого угодно, только не того, кто входит."""
    response = await client.post(
        "/api/v1/identity-providers/",
        json={
            **NEW_DIRECTORY,
            "ldap": {**NEW_DIRECTORY["ldap"], "user_filter": "(objectClass=person)"},
        },
        headers=as_admin,
    )
    assert response.status_code == 422


async def test_group_filter_needs_dn_placeholder(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Обратный поиск без подстановки имени вернул бы все группы разом."""
    response = await client.post(
        "/api/v1/identity-providers/",
        json={
            **NEW_DIRECTORY,
            "ldap": {**NEW_DIRECTORY["ldap"], "group_filter": "(objectClass=groupOfNames)"},
        },
        headers=as_admin,
    )
    assert response.status_code == 422


async def test_directory_password_never_returned(
    client: AsyncClient, as_admin: dict[str, str]
) -> None:
    """Пароль служебной записи не отдаётся обратно."""
    created = await client.post("/api/v1/identity-providers/", json=NEW_DIRECTORY, headers=as_admin)
    single = await client.get(
        f"/api/v1/identity-providers/{created.json()['id']}", headers=as_admin
    )
    assert LDAP_SECRET not in str(single.json())
    assert "bind_password" not in str(single.json())
