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

# conftest.py импортируется раньше тестовых модулей, а те — раньше приложения.
# Значения нужны, потому что app.core.config валидирует окружение на импорте:
# без них любой импорт app.* падал бы. Тесты конфигурации всё равно задают
# окружение сами через фикстуру clean_env, поэтому на их результат это не влияет.
os.environ.setdefault("DATABASE_URL", VALID_DB_URL)
os.environ.setdefault("JWT_SECRET", VALID_SECRET)
os.environ.setdefault("ENVIRONMENT", "ci")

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

from app.db import models  # noqa: E402, F401 — регистрирует таблицы в Base.metadata
from app.db.base import Base  # noqa: E402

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
