"""Инфраструктура интеграционных тестов.

Быстрые тесты (``tests/api``) идут на SQLite и подменённом Valkey: они
запускаются за секунды и покрывают логику. Но SQLite не проверяет ровно то, на
что мы опираемся в бою — внешние ключи с ON DELETE, CHECK-ограничения,
timestamptz, IDENTITY и триграммный поиск. Здесь поднимаются настоящие
PostgreSQL и Valkey, а схема накатывается теми же миграциями, что и в
production (CLAUDE.md: «не мокать то, что можно поднять»).

Контейнеры поднимаются один раз на сессию: старт PostgreSQL занимает секунды, и
делать это на каждый тест бессмысленно. Изоляция достигается иначе — каждый
тест работает во вложенной транзакции, которая откатывается (см. ``pg_session``).
"""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.container import DockerContainer
from testcontainers.core.waiting_utils import wait_for_logs
from valkey.asyncio import Valkey

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

# Версии совпадают с docker-compose.yaml: тестировать на другой СУБД, чем в
# бою, — значит проверять не ту систему.
# pgvector, а не обычный postgres: миграция M14 создаёт расширение
# `vector`, которого в стандартном образе нет.
POSTGRES_IMAGE = "pgvector/pgvector:pg16"
VALKEY_IMAGE = "valkey/valkey:8-alpine"

# Все тесты каталога требуют Docker и живой базы.
pytestmark = pytest.mark.integration


def _require_docker() -> None:
    """Пропустить тесты, если Docker недоступен.

    Набор должен оставаться запускаемым на машине без Docker: тогда идут только
    быстрые тесты, а интеграционные помечаются пропущенными, а не падают.
    """
    if shutil.which("docker") is None:
        pytest.skip("Docker не установлен — интеграционные тесты пропущены")


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    """Поднять PostgreSQL на сессию и вернуть URL подключения."""
    _require_docker()
    with PostgresContainer(POSTGRES_IMAGE, driver="psycopg") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="session")
def valkey_url() -> Iterator[str]:
    """Поднять Valkey на сессию и вернуть URL подключения.

    Берётся образ Valkey, а не Redis: у них расходятся версии и набор команд, а
    проверять надо то, что стоит в docker-compose.
    """
    _require_docker()
    container = DockerContainer(VALKEY_IMAGE).with_exposed_ports(6379)
    with container:
        wait_for_logs(container, "Ready to accept connections", timeout=30)
        host = container.get_container_host_ip()
        port = container.get_exposed_port(6379)
        yield f"redis://{host}:{port}/0"


@pytest.fixture(scope="session")
def migrated_database(postgres_url: str) -> str:
    """Накатить миграции на поднятую базу.

    Схема создаётся не через ``metadata.create_all``, а теми же миграциями, что
    идут в production. Иначе тесты проверяли бы схему, которой в бою нет:
    расхождение между моделями и миграциями осталось бы незамеченным.
    """
    from alembic import command  # noqa: PLC0415
    from alembic.config import Config  # noqa: PLC0415

    config = Config("app/alembic.ini")
    # Alembic работает синхронным драйвером; psycopg3 обслуживает оба режима.
    config.set_main_option("sqlalchemy.url", postgres_url)
    command.upgrade(config, "head")
    return postgres_url


@pytest.fixture(scope="session")
async def pg_engine(migrated_database: str) -> AsyncIterator[AsyncEngine]:
    """Асинхронный движок к подготовленной базе."""
    engine = create_async_engine(migrated_database, pool_pre_ping=True)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def pg_connection(pg_engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """Соединение с внешней транзакцией, откатываемой после теста.

    Позволяет держать один контейнер на весь прогон: тест видит чистую базу,
    потому что всё, что он записал, откатывается, а не удаляется вручную.
    """
    async with pg_engine.connect() as connection:
        transaction = await connection.begin()
        try:
            yield connection
        finally:
            await transaction.rollback()


@pytest.fixture
async def pg_session(pg_connection: AsyncConnection) -> AsyncIterator[AsyncSession]:
    """Сессия внутри откатываемой транзакции.

    ``join_transaction_mode="create_savepoint"``: вызовы ``commit()`` внутри
    сервисов фиксируют вложенную точку сохранения, а не внешнюю транзакцию,
    поэтому откат после теста всё равно убирает записанное.
    """
    factory = async_sessionmaker(
        bind=pg_connection,
        expire_on_commit=False,
        autoflush=False,
        join_transaction_mode="create_savepoint",
    )
    async with factory() as session:
        yield session


@pytest.fixture
async def pg_valkey(valkey_url: str) -> AsyncIterator[Valkey]:
    """Клиент к поднятому Valkey; база очищается перед каждым тестом."""
    client: Any = Valkey.from_url(valkey_url, decode_responses=True)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.aclose()
