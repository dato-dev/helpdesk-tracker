"""Вход через настоящий каталог LDAP (M11).

OpenLDAP поднимается в контейнере с импортом записей: настоящий сервер проверяет
пароль привязкой, отдаёт членство в группах и разрывает соединение так же, как
контроллер домена. Здесь проверяется совместимость с живым каталогом — то, чего
поддельный клиент показать не может: поведение при пустом пароле, обход
постранично, отсутствие ``memberOf`` без соответствующего оверлея.

Целевой каталог организации — Active Directory. Протокол общий (RFC 4511), а
различия вынесены в настройки: имя атрибута с неизменным идентификатором
(``entryUUID`` против ``objectGUID``), способ получения групп и признак
отключённой записи.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from httpx import ASGITransport, AsyncClient
from testcontainers.core.container import DockerContainer
from testcontainers.core.waiting_utils import wait_for_logs

from app.core.config import Settings, settings
from app.core.deps import ROLE_AGENT, ROLE_USER, get_db
from app.core.valkey import valkey_dependency
from app.domain.identity import ProviderKind
from app.domain.ldap import TlsMode
from app.integrations.ldap import LdapAuthError, LdapClient, LdapError
from app.main import app
from app.repositories import identity as identity_repo
from app.repositories import users as users_repo
from app.services import ldap as service
from app.workers import ldap_sync
from tests import factories
from tests.conftest import TEST_BASE_URL

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import IdentityProvider

pytestmark = pytest.mark.integration

LDAP_IMAGE = "osixia/openldap:1.5.0"
ADMIN_DN = "cn=admin,dc=example,dc=com"
ADMIN_PASSWORD = "admin-secret"
BASE_DN = "dc=example,dc=com"
SEED = Path("tests/integration/fixtures/openldap-seed.ldif").resolve()
# Каталог внутри контейнера, куда кладётся файл записей перед импортом.
SEED_TARGET = "/container/run"

AGENT_EMAIL = "ivanov@example.com"
AGENT_PASSWORD = "Пароль-Ивана-2026"
OUTSIDER_EMAIL = "petrov@example.com"
OUTSIDER_PASSWORD = "Пароль-Петра-2026"
NOBODY_EMAIL = "sidorov@example.com"
NOBODY_PASSWORD = "Пароль-Сидора-2026"


@pytest.fixture(scope="session")
def ldap_ports() -> Iterator[tuple[str, int, int]]:
    """Поднять OpenLDAP с загруженными записями. Возвращает узел и оба порта."""
    container = (
        DockerContainer(LDAP_IMAGE)
        .with_exposed_ports(389, 636)
        .with_env("LDAP_ORGANISATION", "Example")
        .with_env("LDAP_DOMAIN", "example.com")
        .with_env("LDAP_ADMIN_PASSWORD", ADMIN_PASSWORD)
        .with_env("LDAP_TLS_VERIFY_CLIENT", "never")
    )
    with container:
        wait_for_logs(container, "slapd starting", timeout=120)
        host = container.get_container_host_ip()
        # Записи добавляются после старта: пакетный импорт osixia работает
        # только при первой инициализации тома, а тому в тесте взяться неоткуда.
        container.get_wrapped_container().put_archive(SEED_TARGET, _tar(SEED))
        exit_code, output = container.exec(
            f"ldapadd -x -H ldap://localhost -D {ADMIN_DN} -w {ADMIN_PASSWORD} "
            f"-f {SEED_TARGET}/{SEED.name}"
        )
        assert exit_code == 0, output.decode()
        yield host, int(container.get_exposed_port(389)), int(container.get_exposed_port(636))


def _tar(path: Path) -> bytes:
    """Упаковать файл в tar для передачи в контейнер."""
    import io  # noqa: PLC0415
    import tarfile  # noqa: PLC0415

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        archive.add(path, arcname=path.name)
    return buffer.getvalue()


@pytest.fixture
def ldap_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Разрешить самоподписанный сертификат контейнера.

    Проверка сертификата здесь отключена не из-за протокола, а из-за стенда:
    osixia выпускает сертификат на собственное имя контейнера, а обращаемся мы
    по localhost. Сам запрет отключать проверку без разрешения проверяется
    отдельно, в tests/api/test_identity_providers.py.

    Меняется атрибут, а не объект настроек целиком: модули связываются с ним по
    имени на импорте, и подмена объекта до них не доходит.
    """
    monkeypatch.setattr(settings, "LDAP_ALLOW_INSECURE", True)
    return settings


def _directory(host: str, port: int, mode: TlsMode, **extra: Any) -> Any:
    """Настройки каталога, указывающие на поднятый контейнер."""
    scheme = "ldaps" if mode is TlsMode.LDAPS else "ldap"
    return factories.ldap_directory(
        server_uri=f"{scheme}://{host}:{port}",
        tls_mode=mode,
        verify_certificate=False,
        bind_dn=ADMIN_DN,
        bind_password=ADMIN_PASSWORD,
        user_base_dn=f"ou=people,{BASE_DN}",
        group_base_dn=f"ou=groups,{BASE_DN}",
        **extra,
    )


@pytest.fixture
async def provider(
    pg_session: AsyncSession, ldap_ports: tuple[str, int, int], ldap_settings: Settings
) -> IdentityProvider:
    """Каталог, настроенный в базе на поднятый контейнер (LDAPS)."""
    host, _, ldaps_port = ldap_ports
    entity = factories.identity_provider(
        code="corp-ldap",
        name="Корпоративный каталог",
        kind=ProviderKind.LDAP,
        role_rules='{"helpdesk-agents": "agent"}',
    )
    entity.directory = _directory(host, ldaps_port, TlsMode.LDAPS)
    pg_session.add(entity)
    await pg_session.commit()
    return entity


@pytest.fixture
async def api(
    pg_session: AsyncSession, pg_valkey: Valkey, ldap_settings: Settings
) -> AsyncIterator[AsyncClient]:
    """Приложение поверх настоящих PostgreSQL, Valkey и OpenLDAP."""

    async def _db() -> AsyncIterator[AsyncSession]:
        yield pg_session

    async def _valkey() -> AsyncIterator[Valkey]:
        yield pg_valkey

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[valkey_dependency] = _valkey
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url=TEST_BASE_URL) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def _login(api: AsyncClient, email: str, password: str) -> Any:
    """Войти через обычный эндпоинт входа."""
    return await api.post("/api/v1/auth/login", json={"email": email, "password": password})


# --- Проверка пароля каталогом --------------------------------------------------- #


async def test_correct_password_accepted(
    provider: IdentityProvider, ldap_settings: Settings
) -> None:
    """Каталог подтверждает верный пароль и отдаёт данные записи."""
    assert provider.directory is not None
    client = LdapClient(provider.directory, allow_insecure=True)
    try:
        found = await client.authenticate(AGENT_EMAIL, AGENT_PASSWORD)
    finally:
        await client.aclose()

    assert found.email == AGENT_EMAIL
    assert found.full_name == "Иван Иванов"
    assert found.subject  # entryUUID
    assert not found.disabled


async def test_wrong_password_rejected(provider: IdentityProvider, ldap_settings: Settings) -> None:
    """Неверный пароль каталог отвергает."""
    assert provider.directory is not None
    client = LdapClient(provider.directory, allow_insecure=True)
    try:
        with pytest.raises(LdapAuthError):
            await client.authenticate(AGENT_EMAIL, "не тот пароль")
    finally:
        await client.aclose()


async def test_empty_password_rejected(provider: IdentityProvider, ldap_settings: Settings) -> None:
    """Пустой пароль не проходит.

    Классическая дыра LDAP: пустой пароль в простом bind означает анонимную
    привязку, и сервер отвечает на неё успехом. Проверка стоит в нашем коде, а
    не полагается на библиотеку.
    """
    assert provider.directory is not None
    client = LdapClient(provider.directory, allow_insecure=True)
    try:
        with pytest.raises(LdapAuthError, match="Пустой пароль"):
            await client.authenticate(AGENT_EMAIL, "")
    finally:
        await client.aclose()


async def test_injection_in_login_finds_nobody(
    provider: IdentityProvider, ldap_settings: Settings
) -> None:
    """Маска и попытка дописать условие в фильтр не находят никого.

    Без экранирования по RFC 4515 логин ``*`` подобрал бы первого попавшегося
    пользователя каталога.
    """
    assert provider.directory is not None
    client = LdapClient(provider.directory, allow_insecure=True)
    try:
        assert await client.find("*") is None
        assert await client.find("ivanov@example.com)(uid=*") is None
    finally:
        await client.aclose()


async def test_unknown_person_not_found(
    provider: IdentityProvider, ldap_settings: Settings
) -> None:
    """Отсутствующий в каталоге не найден."""
    assert provider.directory is not None
    client = LdapClient(provider.directory, allow_insecure=True)
    try:
        assert await client.find("никого@example.com") is None
    finally:
        await client.aclose()


async def test_starttls_connection_works(
    pg_session: AsyncSession, ldap_ports: tuple[str, int, int], ldap_settings: Settings
) -> None:
    """Второй способ шифрования работает так же.

    StartTLS поднимает TLS на обычном порту; в организациях, где 636 закрыт
    политикой, это единственный доступный путь.
    """
    host, plain_port, _ = ldap_ports
    directory = _directory(host, plain_port, TlsMode.STARTTLS)
    client = LdapClient(directory, allow_insecure=True)
    try:
        found = await client.authenticate(AGENT_EMAIL, AGENT_PASSWORD)
    finally:
        await client.aclose()
    assert found.email == AGENT_EMAIL


async def test_plain_connection_refused(
    ldap_ports: tuple[str, int, int], ldap_settings: Settings
) -> None:
    """Несоответствие схемы и режима шифрования пресекается до обращения к сети."""
    host, plain_port, _ = ldap_ports
    directory = factories.ldap_directory(
        server_uri=f"ldap://{host}:{plain_port}", tls_mode=TlsMode.LDAPS
    )
    with pytest.raises(LdapError, match="ldaps://"):
        LdapClient(directory, allow_insecure=True)


# --- Группы ---------------------------------------------------------------------- #


async def test_groups_resolved_without_memberof(
    provider: IdentityProvider, ldap_settings: Settings
) -> None:
    """Членство определяется обратным поиском.

    В этом OpenLDAP оверлей ``memberOf`` не включён, и атрибут приходит пустым —
    ровно как в значительной части установок. Без запасного пути членство
    просто терялось бы, и все входили бы с ролью по умолчанию.
    """
    assert provider.directory is not None
    client = LdapClient(provider.directory, allow_insecure=True)
    try:
        agent = await client.authenticate(AGENT_EMAIL, AGENT_PASSWORD)
        outsider = await client.authenticate(OUTSIDER_EMAIL, OUTSIDER_PASSWORD)
    finally:
        await client.aclose()

    assert agent.groups == ("helpdesk-agents",)
    assert outsider.groups == ("marketing",)


# --- Вход через API --------------------------------------------------------------- #


async def test_login_creates_account_with_directory_role(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Первый вход заводит запись, роль берётся из группы каталога.

    Критерий готовности M11: вход через OpenLDAP работает, роль определяется
    группой в каталоге.
    """
    response = await _login(api, AGENT_EMAIL, AGENT_PASSWORD)
    assert response.status_code == 200, response.text

    created = await users_repo.get_by_email(pg_session, AGENT_EMAIL)
    assert created is not None
    assert created.full_name == "Иван Иванов"
    # Локального пароля нет: запись обслуживается каталогом.
    assert created.password_hash is None
    assert await users_repo.role_names(pg_session, created.id) == {ROLE_AGENT}


async def test_login_without_matching_group_gets_default_role(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Сотрудник вне рабочих групп входит с ролью по умолчанию."""
    assert (await _login(api, OUTSIDER_EMAIL, OUTSIDER_PASSWORD)).status_code == 200

    user = await users_repo.get_by_email(pg_session, OUTSIDER_EMAIL)
    assert user is not None
    assert await users_repo.role_names(pg_session, user.id) == {ROLE_USER}


async def test_wrong_password_gives_same_answer_as_unknown_user(
    api: AsyncClient, provider: IdentityProvider
) -> None:
    """Формулировка отказа одна и та же — эндпоинт не работает перечислителем."""
    wrong = await _login(api, AGENT_EMAIL, "неверный-пароль")
    unknown = await _login(api, "никого@example.com", "любой-пароль")

    assert wrong.status_code == 401
    assert unknown.status_code == 401
    assert wrong.json()["detail"] == unknown.json()["detail"]


async def test_local_password_disabled_for_directory_account(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Локальный пароль не действует для записи, пришедшей из каталога.

    Иначе увольнение, оформленное в каталоге, обходилось бы паролем, который
    когда-то задали в системе.
    """
    await _login(api, AGENT_EMAIL, AGENT_PASSWORD)

    user = await users_repo.get_by_email(pg_session, AGENT_EMAIL)
    assert user is not None
    from app.core.security import hash_password  # noqa: PLC0415

    user.password_hash = hash_password(factories.PASSWORD)
    await pg_session.commit()

    response = await _login(api, AGENT_EMAIL, factories.PASSWORD)
    assert response.status_code == 401


async def test_disabled_in_system_cannot_enter(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Отключение записи у нас закрывает вход, что бы ни говорил каталог.

    Каталог отвечает за личность, право доступа определяем мы.
    """
    await _login(api, AGENT_EMAIL, AGENT_PASSWORD)
    user = await users_repo.get_by_email(pg_session, AGENT_EMAIL)
    assert user is not None
    user.is_active = False
    await pg_session.commit()

    assert (await _login(api, AGENT_EMAIL, AGENT_PASSWORD)).status_code == 401


async def test_disabled_directory_stops_login(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Отключённый каталог вход не принимает."""
    provider.is_active = False
    await pg_session.commit()

    assert (await _login(api, NOBODY_EMAIL, NOBODY_PASSWORD)).status_code == 401


# --- Синхронизация ----------------------------------------------------------------- #


async def test_sync_updates_roles(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Проход сверяет роли с каталогом, не дожидаясь следующего входа."""
    await _login(api, AGENT_EMAIL, AGENT_PASSWORD)
    user = await users_repo.get_by_email(pg_session, AGENT_EMAIL)
    assert user is not None

    # Роль снимается вручную — синхронизация должна вернуть её по группе.
    for link in await users_repo.list_user_roles(pg_session, user.id):
        await pg_session.delete(link)
    await pg_session.commit()

    report = await service.sync_directory(pg_session, provider)

    assert report.failed is None
    assert report.seen == 3
    assert await users_repo.role_names(pg_session, user.id) == {ROLE_AGENT}


async def test_sync_deactivates_person_gone_from_directory(
    api: AsyncClient, pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Исчезнувший из каталога теряет доступ, не дожидаясь попытки войти.

    Вход — событие редкое: уволенный в понедельник иначе сохранял бы доступ до
    своей следующей попытки войти, то есть неограниченно долго.
    """
    await _login(api, AGENT_EMAIL, AGENT_PASSWORD)
    user = await users_repo.get_by_email(pg_session, AGENT_EMAIL)
    assert user is not None

    # Подменяем идентификатор связи: для каталога это то же, что исчезновение
    # записи — искать по нему больше нечего.
    identity = (await identity_repo.list_for_user(pg_session, user.id))[0]
    identity.subject = "00000000-0000-0000-0000-000000000000"
    await pg_session.commit()

    report = await service.sync_directory(pg_session, provider)

    assert report.deactivated == 1
    await pg_session.refresh(user)
    assert user.is_active is False


async def test_sync_does_not_create_accounts(
    pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Синхронизация не заводит записи тем, кто ни разу не входил.

    Каталог организации содержит всех сотрудников, а система нужна не всем:
    учётная запись появляется, когда человек обозначил намерение ею
    пользоваться.
    """
    report = await service.sync_directory(pg_session, provider)

    assert report.seen == 3
    assert report.linked == 0
    assert await users_repo.get_by_email(pg_session, AGENT_EMAIL) is None


async def test_worker_pass_covers_enabled_directories(
    pg_session: AsyncSession, provider: IdentityProvider
) -> None:
    """Проход воркера обходит включённые каталоги."""
    assert await ldap_sync.sync_all(pg_session) == 3

    assert provider.directory is not None
    provider.directory.sync_enabled = False
    await pg_session.commit()
    assert await ldap_sync.sync_all(pg_session) == 0


async def test_check_reports_directory_state(
    pg_session: AsyncSession, provider: IdentityProvider, ldap_settings: Settings
) -> None:
    """Проверка связи сообщает параметры соединения и число найденных записей."""
    assert provider.directory is not None
    client = LdapClient(provider.directory, allow_insecure=True)
    try:
        report = await client.check()
    finally:
        await client.aclose()

    assert report["tls"] == "ldaps"
    assert report["base_dn"] == f"ou=people,{BASE_DN}"
    assert int(report["users_found"]) >= 1
