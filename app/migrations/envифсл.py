# app/migrations/env.py
from __future__ import annotations
import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool
from alembic import context

# --- Пути: если запускаешь alembic из папки app/, поднимем sys.path на корень проекта
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# --- Alembic Config
config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# --- Импорты моделей и метаданных
from app.db.base import Base
from app.db import models  # noqa: F401  важно для регистрации таблиц
target_metadata = Base.metadata

# --- URL БД (можно тащить из alembic.ini или .env)
# Если хочешь тянуть из переменной окружения:
# from app.core.config import settings
# config.set_main_option("sqlalchemy.url", settings.DATABASE_URL)

def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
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
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
