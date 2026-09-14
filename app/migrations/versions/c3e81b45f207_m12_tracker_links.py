"""M12: связь заявок с трекерами задач.

Подключённый проект трекера, связь заявки с задачей, очередь исходящих
операций и журнал разобранных вебхуков.

Связь заводится до обращения к трекеру и служит якорем идемпотентности —
поэтому ``external_id`` допускает NULL, а уникальность обеспечивается частичным
индексом: пока задача не создана, связей без идентификатора может быть
несколько.

Revision ID: c3e81b45f207
Revises: a7d2f83b16c4
Create Date: 2026-09-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c3e81b45f207"
down_revision: str | None = "a7d2f83b16c4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TRACKER_KINDS = ("gitlab", "github", "jira")
LINK_KINDS = ("issue", "merge_request")
LINK_STATES = ("pending", "open", "closed", "merged", "unknown")
OPERATION_KINDS = ("create_issue", "add_comment", "close_issue")
OPERATION_STATUSES = ("queued", "running", "done", "error", "dead")


def _in_list(column: str, values: Sequence[str]) -> str:
    """Собрать условие CHECK по списку допустимых значений."""
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({joined})"


def _timestamp(name: str) -> sa.Column[sa.DateTime]:
    """Колонка времени со значением по умолчанию на стороне СУБД."""
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    # --- Подключённые проекты трекеров --------------------------------------- #
    op.create_table(
        "tracker_connections",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("code", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("project", sa.String(255), nullable=False),
        sa.Column("webhook_secret", sa.String(128), nullable=True),
        sa.Column("account_id", sa.String(128), nullable=True),
        sa.Column("comments_internal", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sync_status", sa.Boolean(), nullable=False, server_default=sa.true()),
        _timestamp("created_at"),
        _timestamp("updated_at"),
    )
    op.create_check_constraint(
        "tracker_kind", "tracker_connections", _in_list("kind", TRACKER_KINDS)
    )
    op.create_index("ix_tracker_connections_kind", "tracker_connections", ["kind"])

    # --- Связь заявки с задачей ----------------------------------------------- #
    op.create_table(
        "ticket_links",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "ticket_id",
            sa.BigInteger(),
            sa.ForeignKey("tickets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("tracker_connections.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False, server_default="issue"),
        sa.Column("external_id", sa.String(64), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("title", sa.String(255), nullable=True),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column(
            "created_by",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        _timestamp("created_at"),
    )
    op.create_check_constraint("ticket_link_kind", "ticket_links", _in_list("kind", LINK_KINDS))
    op.create_check_constraint("ticket_link_state", "ticket_links", _in_list("state", LINK_STATES))
    # Частичный: связь заводится до создания задачи, и строк с пустым
    # идентификатором на одно соединение может быть сколько угодно.
    op.create_index(
        "uq_ticket_links_external",
        "ticket_links",
        ["connection_id", "external_id"],
        unique=True,
        postgresql_where=sa.text("external_id IS NOT NULL"),
    )
    op.create_index("ix_ticket_links_ticket", "ticket_links", ["ticket_id"])

    # --- Очередь исходящих операций -------------------------------------------- #
    op.create_table(
        "tracker_operations",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "link_id",
            sa.BigInteger(),
            sa.ForeignKey("ticket_links.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
    )
    op.create_check_constraint(
        "tracker_operation_kind", "tracker_operations", _in_list("kind", OPERATION_KINDS)
    )
    op.create_check_constraint(
        "tracker_operation_status", "tracker_operations", _in_list("status", OPERATION_STATUSES)
    )
    op.create_index(
        "ix_tracker_operations_status", "tracker_operations", ["status", "next_attempt_at"]
    )

    # --- Журнал разобранных вебхуков ------------------------------------------- #
    op.create_table(
        "tracker_events",
        sa.Column(
            "connection_id",
            sa.Integer(),
            sa.ForeignKey("tracker_connections.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("delivery_id", sa.String(128), primary_key=True),
        sa.Column("event", sa.String(64), nullable=True),
        sa.Column("skipped_reason", sa.String(64), nullable=True),
        _timestamp("created_at"),
    )
    op.create_index("ix_tracker_events_created", "tracker_events", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_tracker_events_created", table_name="tracker_events")
    op.drop_table("tracker_events")

    op.drop_index("ix_tracker_operations_status", table_name="tracker_operations")
    op.drop_constraint("tracker_operation_status", "tracker_operations", type_="check")
    op.drop_constraint("tracker_operation_kind", "tracker_operations", type_="check")
    op.drop_table("tracker_operations")

    op.drop_index("ix_ticket_links_ticket", table_name="ticket_links")
    op.drop_index("uq_ticket_links_external", table_name="ticket_links")
    op.drop_constraint("ticket_link_state", "ticket_links", type_="check")
    op.drop_constraint("ticket_link_kind", "ticket_links", type_="check")
    op.drop_table("ticket_links")

    op.drop_index("ix_tracker_connections_kind", table_name="tracker_connections")
    op.drop_constraint("tracker_kind", "tracker_connections", type_="check")
    op.drop_table("tracker_connections")
