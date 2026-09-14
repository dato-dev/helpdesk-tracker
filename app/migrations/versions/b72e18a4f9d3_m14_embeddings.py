"""M14: векторные представления статей и заявок.

Расширение ``vector``, колонки под векторы и индексы HNSW.

HNSW, а не IVFFlat: последний требует обучения на уже наполненной таблице, а
база знаний начинается с нуля статей — индекс пришлось бы перестраивать после
наполнения, и забыть это некому, кроме человека.

Размерность зафиксирована на уровне DDL: `vector(N)` иначе не индексируется.
Смена модели на другую размерность требует новой миграции — и пересчёта всех
векторов, потому что старые с новыми несопоставимы.

Revision ID: b72e18a4f9d3
Revises: a91f5d3c72e8
Create Date: 2026-09-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "b72e18a4f9d3"
down_revision: str | None = "a91f5d3c72e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Должно совпадать с ``app.db.models.EMBEDDING_DIMENSIONS`` и настройкой
# ``EMBEDDING_DIMENSIONS``. Совпадение с настройкой проверяется в рантайме: там
# оно известно только по ответу поставщика.
DIMENSIONS = 1024

# Таблицы, у которых появляется вектор. У статьи — чтобы её находил смысловой
# поиск; у заявки — чтобы находились дубликаты при создании и похожие решённые
# обращения для подсказки сотруднику.
TABLES = ("kb_articles", "tickets")


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    for table in TABLES:
        op.add_column(table, sa.Column("embedding", Vector(DIMENSIONS), nullable=True))
        # Отпечаток текста, по которому посчитан вектор. По нему и только по
        # нему определяется устаревание: отметка времени не годится — запись
        # самого вектора двигает `updated_at`.
        op.add_column(table, sa.Column("embedded_hash", sa.String(64), nullable=True))
        op.add_column(table, sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=True))

        # Индекс по косинусному расстоянию: тексты разной длины дают векторы
        # разной нормы, и евклидово расстояние между ними меряло бы объём, а не
        # смысл.
        op.create_index(
            f"ix_{table}_embedding",
            table,
            ["embedding"],
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        )
        # Частичный индекс под выборку «чему ещё не посчитан вектор»: воркер
        # обходит её каждый проход, и без индекса это полный просмотр таблицы
        # заявок.
        op.create_index(
            f"ix_{table}_embedding_pending",
            table,
            ["id"],
            postgresql_where=sa.text("embedding IS NULL"),
        )


def downgrade() -> None:
    for table in TABLES:
        op.drop_index(f"ix_{table}_embedding_pending", table_name=table)
        op.drop_index(f"ix_{table}_embedding", table_name=table)
        op.drop_column(table, "embedded_at")
        op.drop_column(table, "embedded_hash")
        op.drop_column(table, "embedding")

    # Расширение не удаляется: его могут использовать другие объекты базы.
