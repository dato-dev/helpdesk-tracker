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

# Модуль моделей импортируется ради побочного эффекта: без него таблицы не
# попадают в Base.metadata и автогенерация выдаёт пустую миграцию.
from app.core.config import settings
from app.db import models  # noqa: F401
from app.db.base import Base

target_metadata = Base.metadata

# URL берётся из настроек приложения, а не из alembic.ini: учётные данные не
# хранятся в репозитории (DATA-02). Уже заданное значение не перетирается —
# так миграции можно направить на другую базу, передав Config со своим url:
# на поднятый в тестах контейнер или на staging, не подменяя окружение.
if not config.get_main_option("sqlalchemy.url", None):
    config.set_main_option("sqlalchemy.url", settings.database_url_sync)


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
