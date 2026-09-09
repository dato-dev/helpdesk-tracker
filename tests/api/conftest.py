"""Фикстуры для тестов HTTP-слоя."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fakeredis import FakeAsyncValkey
from httpx import ASGITransport, AsyncClient

from app.core.deps import ROLE_ADMIN, ROLE_AGENT, ROLE_USER, get_db
from app.core.security import hash_password
from app.core.valkey import valkey_dependency
from app.db.models import Priority, Role, SLAPolicy, TicketStatus, User, UserRole
from app.domain.tickets import TicketStatusCode
from app.main import app

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.ext.asyncio import AsyncSession

PASSWORD = "правильный-длинный-пароль"

# Идентификаторы статусов фиксированы, чтобы тесты не зависели от порядка
# вставки: модель переходов оперирует кодами, а API принимает status_id.
STATUS_IDS = {
    TicketStatusCode.NEW: 1,
    TicketStatusCode.IN_PROGRESS: 2,
    TicketStatusCode.PENDING: 3,
    TicketStatusCode.RESOLVED: 4,
    TicketStatusCode.CLOSED: 5,
}


@pytest.fixture
def valkey() -> FakeAsyncValkey:
    """Valkey в памяти: отзыв токенов и лимиты проверяются без Docker."""
    return FakeAsyncValkey(decode_responses=True)


@pytest.fixture
async def seeded_db(db_session: AsyncSession) -> AsyncSession:
    """База со справочниками и пользователями — по одному на каждую роль."""
    roles = {name: Role(name=name) for name in (ROLE_ADMIN, ROLE_AGENT, ROLE_USER)}
    db_session.add_all(roles.values())

    names = {
        TicketStatusCode.NEW: "Новый",
        TicketStatusCode.IN_PROGRESS: "В работе",
        TicketStatusCode.PENDING: "Ожидает ответа",
        TicketStatusCode.RESOLVED: "Решён",
        TicketStatusCode.CLOSED: "Закрыт",
    }
    for code, status_id in STATUS_IDS.items():
        db_session.add(TicketStatus(id=status_id, code=code, name=names[code]))

    db_session.add(Priority(id=1, code="low", weight=10))
    db_session.add(Priority(id=2, code="high", weight=80))
    db_session.add(SLAPolicy(id=1, name="Стандарт", first_response_mins=60, resolution_mins=1440))
    await db_session.flush()

    for role_name in (ROLE_ADMIN, ROLE_AGENT, ROLE_USER):
        user = User(
            email=f"{role_name}@example.com",
            full_name=f"Пользователь {role_name}",
            password_hash=hash_password(PASSWORD),
        )
        db_session.add(user)
        await db_session.flush()
        db_session.add(UserRole(user_id=user.id, role_id=roles[role_name].id))

    # Второй обычный пользователь: нужен для проверок доступа к чужим данным.
    other = User(
        email="other@example.com",
        full_name="Посторонний",
        password_hash=hash_password(PASSWORD),
    )
    db_session.add(other)
    await db_session.flush()
    db_session.add(UserRole(user_id=other.id, role_id=roles[ROLE_USER].id))

    await db_session.commit()
    return db_session


@pytest.fixture
async def client(seeded_db: AsyncSession, valkey: FakeAsyncValkey) -> AsyncIterator[AsyncClient]:
    """Асинхронный клиент приложения с подменёнными базой и Valkey."""

    async def _db() -> AsyncIterator[AsyncSession]:
        yield seeded_db

    async def _valkey() -> AsyncIterator[FakeAsyncValkey]:
        yield valkey

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[valkey_dependency] = _valkey
    transport = ASGITransport(app=app)
    try:
        # https, а не http: cookie сессии выставляется с флагом Secure, и по
        # http клиент — как и настоящий браузер — не отправил бы её обратно
        # (SEC-09). Тесты должны идти по тому же протоколу, что и production.
        async with AsyncClient(transport=transport, base_url="https://test") as http:
            yield http
    finally:
        app.dependency_overrides.clear()


async def login(client: AsyncClient, email: str, password: str = PASSWORD) -> dict[str, str]:
    """Войти и вернуть заголовок авторизации."""
    response = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
async def as_user(client: AsyncClient) -> dict[str, str]:
    """Заголовок авторизации обычного пользователя."""
    return await login(client, "user@example.com")


@pytest.fixture
async def as_agent(client: AsyncClient) -> dict[str, str]:
    """Заголовок авторизации сотрудника поддержки."""
    return await login(client, "agent@example.com")


@pytest.fixture
async def as_admin(client: AsyncClient) -> dict[str, str]:
    """Заголовок авторизации администратора."""
    return await login(client, "admin@example.com")
