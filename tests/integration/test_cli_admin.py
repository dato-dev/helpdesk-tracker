"""Команда `helpdesk create-admin` на настоящей базе.

Разрывает круг первой учётной записи: регистрация через API выдаёт только роль
``user``, а назначить ``admin`` может лишь существующий администратор. На
чистой установке в админку иначе не попасть.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from app.cli import _create_admin_async
from app.core.deps import ROLE_ADMIN
from app.core.security import verify_password
from app.db.models import Role, User, UserRole
from tests import factories

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

PASSWORD = "AdminPassword2026"


@pytest.fixture
def _use_test_session(pg_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Подменить фабрику сессий CLI на тестовую.

    Команда открывает сессию сама: она задумана как самостоятельная утилита, а
    не как часть HTTP-приложения с его зависимостями.
    """

    class _Factory:
        async def __aenter__(self) -> AsyncSession:
            return pg_session

        async def __aexit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr("app.db.session.SessionLocal", lambda: _Factory())


@pytest.mark.usefixtures("_use_test_session")
async def test_creates_admin_with_role(
    pg_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Новая учётная запись создаётся сразу с ролью администратора."""
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": PASSWORD)

    assert await _create_admin_async("boss@example.com") == 0

    user = (
        (await pg_session.execute(select(User).where(User.email == "boss@example.com")))
        .scalars()
        .one()
    )
    # Учётная запись, заведённая командой, обслуживается локальным паролем:
    # NULL здесь означал бы, что она пришла из внешнего каталога (M11).
    assert user.password_hash is not None
    assert verify_password(PASSWORD, user.password_hash)

    role_names = await pg_session.execute(
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == user.id)
    )
    assert ROLE_ADMIN in set(role_names.scalars().all())


@pytest.mark.usefixtures("_use_test_session")
async def test_promotes_existing_user(
    pg_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Существующему пользователю роль выдаётся без запроса пароля.

    Пароль не спрашивается намеренно: команда повышает права, а не сбрасывает
    учётные данные. Для сброса есть `helpdesk set-password`.
    """
    existing = await factories.create_user(pg_session, email="ivan@example.com")
    await pg_session.flush()

    def _refuse(_prompt: str = "") -> str:
        raise AssertionError("пароль не должен запрашиваться у существующего пользователя")

    monkeypatch.setattr("getpass.getpass", _refuse)
    assert await _create_admin_async("ivan@example.com") == 0

    role_names = await pg_session.execute(
        select(Role.name)
        .join(UserRole, UserRole.role_id == Role.id)
        .where(UserRole.user_id == existing.id)
    )
    assert ROLE_ADMIN in set(role_names.scalars().all())


@pytest.mark.usefixtures("_use_test_session")
async def test_is_idempotent(pg_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """Повторный запуск не создаёт дубликат связи с ролью."""
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": PASSWORD)

    assert await _create_admin_async("boss@example.com") == 0
    assert await _create_admin_async("boss@example.com") == 0

    user = (
        (await pg_session.execute(select(User).where(User.email == "boss@example.com")))
        .scalars()
        .one()
    )
    links = await pg_session.execute(select(UserRole).where(UserRole.user_id == user.id))
    assert len(list(links.scalars().all())) == 1


@pytest.mark.parametrize("email", ["admin@helpdesk.local", "admin@localhost", "не-адрес"])
async def test_rejects_address_api_would_reject(
    email: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Адрес проверяется теми же правилами, что и в API.

    Иначе командой можно завести учётную запись, под которой не получится
    войти: домены .local и .localhost зарезервированы и валидатором
    отвергаются.
    """
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": PASSWORD)
    assert await _create_admin_async(email) == 1


@pytest.mark.usefixtures("_use_test_session")
async def test_rejects_short_password(monkeypatch: pytest.MonkeyPatch) -> None:
    """Пароль короче политики отклоняется, учётная запись не создаётся."""
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": "короткий")
    assert await _create_admin_async("weak@example.com") == 1
