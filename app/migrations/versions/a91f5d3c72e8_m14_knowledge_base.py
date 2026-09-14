"""M14: база знаний и полнотекстовый поиск.

Статьи с историей правок и индекс для поиска с русской морфологией.

Индекс объявлен по выражению, а не по генерируемой колонке: колонку с
``to_tsvector`` не создаст SQLite, на котором идут быстрые тесты. Выражение в
индексе и в запросе обязано совпадать посимвольно — иначе PostgreSQL индекс не
применит и молча уйдёт в последовательный просмотр.

Revision ID: a91f5d3c72e8
Revises: f6c29e4b8d15
Create Date: 2026-09-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a91f5d3c72e8"
down_revision: str | None = "f6c29e4b8d15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VISIBILITIES = ("public", "internal")
STATES = ("draft", "published", "archived")

# Выражение полнотекстового индекса. Заголовок весит больше тела (метка `A`
# против `B`): совпадение в заголовке почти всегда значит больше, чем
# упоминание в середине текста.
FTS_EXPRESSION = (
    "setweight(to_tsvector('russian', coalesce(title, '')), 'A') || "
    "setweight(to_tsvector('russian', coalesce(body, '')), 'B')"
)


def _in_list(column: str, values: Sequence[str]) -> str:
    """Собрать условие CHECK по списку допустимых значений."""
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({joined})"


def upgrade() -> None:
    op.create_table(
        "kb_articles",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("slug", sa.String(100), nullable=False, unique=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "category_id",
            sa.Integer(),
            sa.ForeignKey("categories.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("visibility", sa.String(16), nullable=False, server_default="public"),
        sa.Column("state", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "author_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_check_constraint("kb_visibility", "kb_articles", _in_list("visibility", VISIBILITIES))
    op.create_check_constraint("kb_article_state", "kb_articles", _in_list("state", STATES))
    op.create_index("ix_kb_articles_state", "kb_articles", ["state", "visibility"])
    op.create_index("ix_kb_articles_category", "kb_articles", ["category_id"])

    # Полнотекстовый индекс. Русская конфигурация приводит «печатает», «печать»
    # и «напечатанный» к общей основе — без неё поиск находил бы только точное
    # написание.
    op.execute(f"CREATE INDEX ix_kb_articles_fts ON kb_articles USING gin (({FTS_EXPRESSION}))")

    op.create_table(
        "kb_article_versions",
        sa.Column(
            "article_id",
            sa.Integer(),
            sa.ForeignKey("kb_articles.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "author_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade() -> None:
    op.drop_table("kb_article_versions")

    op.execute("DROP INDEX IF EXISTS ix_kb_articles_fts")
    op.drop_index("ix_kb_articles_category", table_name="kb_articles")
    op.drop_index("ix_kb_articles_state", table_name="kb_articles")
    op.drop_constraint("kb_article_state", "kb_articles", type_="check")
    op.drop_constraint("kb_visibility", "kb_articles", type_="check")
    op.drop_table("kb_articles")
