"""M12: параметры установки GitHub App.

Дочерняя таблица к ``tracker_connections``. Отдельная миграция, а не правка
предыдущей: у каждого трекера свой способ аутентификации, и приходят они по
одному — так же по одному должны и накатываться.

Revision ID: d4a97c2e6b13
Revises: c3e81b45f207
Create Date: 2026-09-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4a97c2e6b13"
down_revision: str | None = "c3e81b45f207"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "github_installations",
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("tracker_connections.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("app_id", sa.String(32), nullable=False),
        sa.Column("installation_id", sa.String(32), nullable=False),
        # Приватный ключ приложения в формате PEM. Хранится как есть: подписать
        # им JWT можно только имея сам ключ, хэш здесь бесполезен.
        sa.Column("private_key", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("github_installations")
