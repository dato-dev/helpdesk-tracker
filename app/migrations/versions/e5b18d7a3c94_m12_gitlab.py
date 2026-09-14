"""M12: параметры доступа к проекту GitLab.

Дочерняя таблица к ``tracker_connections``, как и у GitHub. Токен проекта —
единственный параметр: в отличие от приложения GitHub, GitLab не разводит
«кто мы» и «где мы поставлены».

Revision ID: e5b18d7a3c94
Revises: d4a97c2e6b13
Create Date: 2026-09-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5b18d7a3c94"
down_revision: str | None = "d4a97c2e6b13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "gitlab_projects",
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("tracker_connections.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        # Токен проекта. Хранится открытым: подписать им ничего нельзя, он
        # предъявляется как есть в заголовке PRIVATE-TOKEN.
        sa.Column("token", sa.String(255), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("gitlab_projects")
