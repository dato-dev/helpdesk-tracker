"""Общие фикстуры.

**Про базу данных в тестах.** Схема поднимается на SQLite (aiosqlite) в памяти:
это делает набор запускаемым без Docker и без внешних сервисов. Компромисс осознанный и
временный — поведение SQLite отличается от PostgreSQL (регистронезависимый
``ILIKE``, проверка внешних ключей, типы). Для M2 это приемлемо: проверяется
логика авторизации, а не запросы к базе. Перевод интеграционных тестов на
реальный PostgreSQL через ``testcontainers`` — задача M5.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

# Секрет достаточной длины, не входящий в список запрещённых заглушек.
VALID_SECRET = "Yx7Qm2vK9pLd4RtW8sZa1CfN6hJb3EgU5nMxPvTr0iOy"
VALID_DB_URL = "postgresql+psycopg://helpdesk:pw@localhost:5432/helpdesk"

# Базовый адрес тестового клиента. Схема и имя хоста выбраны не случайно:
#
# https — refresh-токен уходит в cookie с флагом Secure, и хранилище httpx не
# принимает такую cookie с незащищённого origin'а. По http браузерные сценарии
# проверяли бы конфигурацию, отличную от боевой.
#
# Точка в имени — требование http.cookiejar: для односоставного имени вроде
# "test" он cookie сохраняет, но обратно не отправляет, и тест выглядит так,
# будто сервер её не принял.
TEST_BASE_URL = "https://helpdesk.test"

# conftest.py импортируется раньше тестовых модулей, а те — раньше приложения.
# Значения нужны, потому что app.core.config валидирует окружение на импорте:
# без них любой импорт app.* падал бы. Тесты конфигурации всё равно задают
# окружение сами через фикстуру clean_env, поэтому на их результат это не влияет.
os.environ.setdefault("DATABASE_URL", VALID_DB_URL)
os.environ.setdefault("JWT_SECRET", VALID_SECRET)
os.environ.setdefault("ENVIRONMENT", "ci")
# Журнал приложения глушится: иначе каждый запрос печатает строку JSON, и вывод
# упавшего теста тонет в ней. Тесты, которым журнал нужен, поднимают
# собственный приёмник (фикстура captured_logs).
os.environ.setdefault("LOG_LEVEL", "CRITICAL")

from fakeredis import FakeAsyncValkey  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import BigInteger  # noqa: E402
from sqlalchemy import DateTime as SaDateTime  # noqa: E402
from sqlalchemy.dialects.sqlite import DATETIME as SQLITE_DATETIME  # noqa: E402
from sqlalchemy.dialects.sqlite.aiosqlite import (  # noqa: E402
    SQLiteDialect_aiosqlite,
)
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.ext.compiler import compiles  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.core.deps import ROLE_ADMIN, ROLE_AGENT, ROLE_USER, get_db  # noqa: E402
from app.core.valkey import valkey_dependency  # noqa: E402
from app.db import models  # noqa: E402, F401 — регистрирует таблицы в Base.metadata
from app.db.base import Base  # noqa: E402
from app.main import app  # noqa: E402
from tests import factories  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.engine.interfaces import Dialect


@compiles(BigInteger, "sqlite")
def _bigint_as_integer(type_: object, compiler: object, **kw: Any) -> str:
    """Компилировать BIGINT как INTEGER для SQLite.

    SQLite автоинкрементирует только столбцы объявленные как ``INTEGER PRIMARY
    KEY``; ``BIGINT PRIMARY KEY`` таким свойством не обладает, и вставка заявки
    падает на NOT NULL. В PostgreSQL тип остаётся BIGINT — правило действует
    только для диалекта sqlite.
    """
    return "INTEGER"


class _UtcDateTime(SQLITE_DATETIME):
    """Возвращать из SQLite timezone-aware время.

    В PostgreSQL колонки объявлены как ``timestamptz`` и читаются с зоной.
    SQLite хранит дату строкой без смещения и отдаёт naive-значение, из-за чего
    тесты видели бы поведение, отличное от боевого. Приложение всегда пишет UTC
    (``app.core.clock.utcnow``), поэтому при чтении корректно проставить UTC.

    Шим тестовый: в ``app/`` его нет и быть не должно.
    """

    def result_processor(self, dialect: Dialect, coltype: object) -> Any:
        """Дополнить обработчик чтения проставлением зоны UTC."""
        base = super().result_processor(dialect, coltype)

        def process(value: Any) -> Any:
            parsed = base(value) if base is not None else value
            if isinstance(parsed, datetime) and parsed.tzinfo is None:
                return parsed.replace(tzinfo=UTC)
            return parsed

        return process


# Патчить базовый SQLiteDialect бесполезно: SQLiteDialect_pysqlite объявляет
# собственный colspecs, и асинхронный диалект наследует именно его.
SQLiteDialect_aiosqlite.colspecs = {
    **SQLiteDialect_aiosqlite.colspecs,
    SaDateTime: _UtcDateTime,
}


_MANAGED_VARS = (
    "ENVIRONMENT",
    "DEBUG",
    "DATABASE_URL",
    "JWT_SECRET",
    "JWT_ALG",
    "CORS_ALLOW_ORIGINS",
    "VALKEY_URL",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Убрать переменные окружения приложения, чтобы тест задавал их сам.

    Иначе результат зависит от окружения запускающего и от наличия .env.
    """
    for name in _MANAGED_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """Пустая база со схемой приложения, своя на каждый тест.

    StaticPool с общим соединением: без него каждое подключение к
    ``sqlite+aiosqlite://`` открывает собственную пустую базу в памяти.
    """
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    session = factory()
    try:
        yield session
    finally:
        await session.close()
        await engine.dispose()


# --- Приложение поверх SQLite и подменённого Valkey -------------------------- #
# Быстрый путь: запускается за секунды и покрывает логику. Проверки, которые
# SQLite не выполняет (ON DELETE, CHECK, timestamptz), живут в tests/integration.


@pytest.fixture
def valkey() -> FakeAsyncValkey:
    """Valkey в памяти: отзыв токенов и лимиты проверяются без Docker."""
    return FakeAsyncValkey(decode_responses=True)


@pytest.fixture
async def seeded_db(db_session: AsyncSession) -> AsyncSession:
    """База со справочниками и пользователями — по одному на каждую роль."""
    await factories.seed_reference_data(db_session)
    for role_name in (ROLE_ADMIN, ROLE_AGENT, ROLE_USER):
        await factories.create_user(
            db_session,
            email=f"{role_name}@example.com",
            full_name=f"Пользователь {role_name}",
            role=role_name,
        )
    # Второй обычный пользователь: нужен для проверок доступа к чужим данным.
    await factories.create_user(
        db_session, email="other@example.com", full_name="Посторонний", role=ROLE_USER
    )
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
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url=TEST_BASE_URL) as http:
            yield http
    finally:
        app.dependency_overrides.clear()


async def login(
    client: AsyncClient, email: str, password: str = factories.PASSWORD
) -> dict[str, str]:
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
