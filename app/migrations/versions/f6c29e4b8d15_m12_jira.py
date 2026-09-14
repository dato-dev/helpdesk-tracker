"""M12: параметры доступа к проекту Jira.

Дочерняя таблица к ``tracker_connections``. Два способа аутентификации под
одной записью: в облаке Jira принимает Basic из адреса почты и API-токена, в
Data Center — тот же токен как Bearer. Различает их заполненный ``email``.

Revision ID: f6c29e4b8d15
Revises: e5b18d7a3c94
Create Date: 2026-09-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f6c29e4b8d15"
down_revision: str | None = "e5b18d7a3c94"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "jira_projects",
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("tracker_connections.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        # Пусто — токен предъявляется как Bearer (Data Center); заполнено —
        # Basic вместе с токеном (облако).
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column("token", sa.String(512), nullable=False),
        # Идентификатор или имя перехода, закрывающего задачу. Пусто — переход
        # ищется по категории целевого статуса.
        sa.Column("close_transition", sa.String(64), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("jira_projects")
