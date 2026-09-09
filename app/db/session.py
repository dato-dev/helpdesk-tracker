"""Асинхронное подключение к базе данных (ARCH-02).

Синхронный движок уводил каждый запрос в пул потоков: пропускная способность
упиралась в его размер, а совместить работу с базой и асинхронными клиентами
(Valkey, HTTP-вебхуки) в одном обработчике было нельзя.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings

engine = create_async_engine(
    settings.database_url_async,
    pool_pre_ping=True,
    pool_size=settings.DATABASE_POOL_SIZE,
    max_overflow=settings.DATABASE_POOL_MAX_OVERFLOW,
    echo=settings.DATABASE_ECHO,
)

# expire_on_commit=False: иначе после commit обращение к любому полю объекта
# инициирует новый запрос, а в асинхронном коде это происходит уже за пределами
# сессии и падает с MissingGreenlet.
SessionLocal = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
