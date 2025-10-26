# app/migrations/env.py
from __future__ import annotations
import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from alembic import context

# --- Пути: поднимаем корень проекта (.. / .. от migrations) в sys.path
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Alembic Config
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# --- Импортируем базу и модели, чтобы они зарегистрировались в Base.metadata
from app.db.base import Base  # <- ВАЖНО: это твой DeclarativeBase
from app.db import models      # <- ВАЖНО: импортируем МОДУЛЬ, иначе таблицы не попадут в metadata

target_metadata = Base.metadata

# (опц.) если хочешь URL из .env, раскомментируй:
# from app.core.config import settings
# config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)

def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()

def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        # DEBUG: покажем, видит ли Alembic таблицы
        # Удалить после первой успешной миграции
        # print("TABLES:", list(target_metadata.tables.keys()))
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )
        with context.begin_transaction():
            context.run_migrations()

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
