"""M13: каналы приёма заявок.

Заявка заводится не только с портала: письмом, из чата и автоматически по
алерту Prometheus. Отсюда источник у заявки и комментария, ключ дедупликации
алертов, привязки к внешним собеседникам и журнал разобранных писем.

Revision ID: a7d2f83b16c4
Revises: f1c94a72e5b8
Create Date: 2026-09-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7d2f83b16c4"
down_revision: str | None = "f1c94a72e5b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TICKET_SOURCES = ("web", "email", "telegram", "mattermost", "alertmanager")
CHANNEL_KINDS = ("telegram", "mattermost")
WEBHOOK_FORMATS = ("generic", "mattermost")
NOTIFICATION_CHANNELS = ("email", "webhook", "telegram", "mattermost")


def _in_list(column: str, values: Sequence[str]) -> str:
    """Собрать условие CHECK по списку допустимых значений."""
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({joined})"


def upgrade() -> None:
    # --- Источник заявки и комментария -------------------------------------- #
    # Существующие записи заведены через портал: другого канала до сих пор не
    # было, и значение по умолчанию верно исторически, а не только формально.
    for table in ("tickets", "comments"):
        op.add_column(
            table, sa.Column("source", sa.String(16), nullable=False, server_default="web")
        )
        op.create_check_constraint(
            f"ticket_source_{table}", table, _in_list("source", TICKET_SOURCES)
        )
        # Значение по умолчанию задаёт приложение: серверное нужно было только
        # для заполнения существующих строк.
        op.alter_column(table, "source", server_default=None)

    # --- Дедупликация алертов ------------------------------------------------ #
    op.add_column("tickets", sa.Column("alert_fingerprint", sa.String(64), nullable=True))
    op.create_index(
        "uq_tickets_alert_fingerprint",
        "tickets",
        ["alert_fingerprint"],
        unique=True,
        postgresql_where=sa.text("alert_fingerprint IS NOT NULL"),
    )

    # --- Формат исходящего вебхука ------------------------------------------- #
    op.add_column(
        "webhook_endpoints",
        sa.Column("format", sa.String(16), nullable=False, server_default="generic"),
    )
    op.create_check_constraint(
        "webhook_format", "webhook_endpoints", _in_list("format", WEBHOOK_FORMATS)
    )
    op.alter_column("webhook_endpoints", "format", server_default=None)

    # --- Новый канал доставки ------------------------------------------------ #
    op.drop_constraint("notification_channel", "notifications", type_="check")
    op.create_check_constraint(
        "notification_channel", "notifications", _in_list("channel", NOTIFICATION_CHANNELS)
    )

    # --- Привязки к внешним собеседникам ------------------------------------- #
    op.create_table(
        "channel_links",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column("channel", sa.String(16), nullable=False),
        sa.Column("external_id", sa.String(128), nullable=False),
        sa.Column("display_name", sa.String(255), nullable=True),
        sa.Column(
            "user_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_check_constraint("channel_kind", "channel_links", _in_list("channel", CHANNEL_KINDS))
    op.create_index("uq_channel_link", "channel_links", ["channel", "external_id"], unique=True)
    op.create_index("ix_channel_links_user", "channel_links", ["user_id"])

    # --- Журнал разобранных писем -------------------------------------------- #
    op.create_table(
        "inbound_emails",
        sa.Column("message_id", sa.String(512), primary_key=True),
        sa.Column(
            "ticket_id",
            sa.BigInteger(),
            sa.ForeignKey("tickets.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "comment_id",
            sa.BigInteger(),
            sa.ForeignKey("comments.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("sender", sa.String(255), nullable=True),
        sa.Column("skipped_reason", sa.String(64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_inbound_emails_created", "inbound_emails", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_inbound_emails_created", table_name="inbound_emails")
    op.drop_table("inbound_emails")

    op.drop_index("ix_channel_links_user", table_name="channel_links")
    op.drop_index("uq_channel_link", table_name="channel_links")
    op.drop_constraint("channel_kind", "channel_links", type_="check")
    op.drop_table("channel_links")

    # Уведомления в мессенджер откатить некуда: канала больше не существует.
    op.execute("UPDATE notifications SET status = 'dead' WHERE channel = 'mattermost'")
    op.execute("UPDATE notifications SET channel = 'webhook' WHERE channel = 'mattermost'")
    op.drop_constraint("notification_channel", "notifications", type_="check")
    op.create_check_constraint(
        "notification_channel",
        "notifications",
        _in_list("channel", ("email", "webhook", "telegram")),
    )

    op.drop_constraint("webhook_format", "webhook_endpoints", type_="check")
    op.drop_column("webhook_endpoints", "format")

    op.drop_index("uq_tickets_alert_fingerprint", table_name="tickets")
    op.drop_column("tickets", "alert_fingerprint")

    for table in ("tickets", "comments"):
        op.drop_constraint(f"ticket_source_{table}", table, type_="check")
        op.drop_column(table, "source")
