"""Проба готовности против настоящих зависимостей (ARCH-05).

Критерий готовности M8 требует, чтобы ``/health/ready`` краснела при
остановленном PostgreSQL. Проверить это на подменённой сессии нельзя: отказ
надо вызвать по-настоящему.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.deps import get_db
from app.core.valkey import valkey_dependency
from app.main import app
from tests.conftest import TEST_BASE_URL

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

pytestmark = pytest.mark.integration


@pytest.fixture
async def probe_client(pg_session: AsyncSession, pg_valkey: Valkey) -> AsyncIterator[AsyncClient]:
    """Клиент с настоящими PostgreSQL и Valkey."""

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


async def test_ready_when_dependencies_available(probe_client: AsyncClient) -> None:
    """При живых зависимостях проба зелёная."""
    response = await probe_client.get("/health/ready")
    assert response.status_code == 200
    assert response.json()["checks"] == {"postgresql": "ok", "valkey": "ok"}


async def test_not_ready_when_database_unreachable(pg_valkey: Valkey, valkey_url: str) -> None:
    """При недоступном PostgreSQL проба отвечает 503.

    Kubernetes по этому коду выводит под из балансировки, не перезапуская его:
    перезапуск приложения упавшую базу не восстановит.
    """
    # Порт заведомо никем не занят — соединение не установится.
    broken = create_async_engine(
        "postgresql+psycopg://helpdesk:helpdesk@127.0.0.1:1/helpdesk",
        connect_args={"connect_timeout": 1},
    )
    factory = async_sessionmaker(broken, expire_on_commit=False)

    async def _db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    async def _valkey() -> AsyncIterator[Valkey]:
        yield pg_valkey

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[valkey_dependency] = _valkey
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url=TEST_BASE_URL) as client:
            response = await client.get("/health/ready")
    finally:
        app.dependency_overrides.clear()
        await broken.dispose()

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["postgresql"].startswith("error:")
    # Valkey жив — проба разбирает состояние по зависимостям, а не сводит к одному флагу.
    assert body["checks"]["valkey"] == "ok"


async def test_probe_does_not_leak_connection_details(pg_valkey: Valkey) -> None:
    """В ответе пробы нет строки подключения: она доступна без аутентификации."""
    broken = create_async_engine(
        # Строка заведомо нерабочая: порт 1 никем не занят, а значения нужны
        # ровно для того, чтобы убедиться, что они не утекают в ответ.
        "postgresql+psycopg://secret_user:secret_password@127.0.0.1:1/helpdesk",
        connect_args={"connect_timeout": 1},
    )
    factory = async_sessionmaker(broken, expire_on_commit=False)

    async def _db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    async def _valkey() -> AsyncIterator[Valkey]:
        yield pg_valkey

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[valkey_dependency] = _valkey
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url=TEST_BASE_URL) as client:
            body = (await client.get("/health/ready")).text
    finally:
        app.dependency_overrides.clear()
        await broken.dispose()

    assert "secret_password" not in body
    assert "secret_user" not in body


async def test_liveness_stays_green_without_database(pg_valkey: Valkey) -> None:
    """Проба живости не зависит от базы: иначе Kubernetes перезапускал бы под зря."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url=TEST_BASE_URL) as client:
        response = await client.get("/health/live")
    assert response.status_code == 200
