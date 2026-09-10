"""M10: воркеры, полный аудит-лог и маршрутизация по командам.

Закрывает ARCH-06 (очередь уведомлений с повторами и списком недоставленных),
DATA-08 (журнал изменений с категорией действия и пакетом правок) и вводит
команды поддержки как основу автомаршрутизации.

Написана вручную: автогенерация не переносит существующие записи журнала в новую
структуру и не умеет расширить CHECK-ограничение перечисления, не пересоздав его.

Revision ID: d4a7c2e18b95
Revises: c2d5f8a10b43
Create Date: 2026-09-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d4a7c2e18b95"
down_revision: str | None = "c2d5f8a10b43"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Значения перечислений. Перечислены строками, а не импортом из app.domain:
# миграция обязана описывать схему на момент своего применения, а перечисление в
# коде будет меняться дальше — тогда старая миграция начала бы создавать не то
# ограничение, которое создавала при выпуске.
AUDIT_ACTIONS = ("created", "updated", "status_changed", "assigned", "commented", "routed", "sla_breached")
TICKET_EVENTS = (
    "ticket.created",
    "ticket.updated",
    "ticket.status_changed",
    "ticket.assigned",
    "ticket.comment_added",
    "ticket.sla_breached",
)
NOTIFICATION_STATUSES = ("queued", "sending", "sent", "error", "dead")


def _in_list(column: str, values: Sequence[str]) -> str:
    """Собрать условие CHECK по списку допустимых значений."""
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({joined})"


def upgrade() -> None:
    # --- Команды поддержки -------------------------------------------------- #
    op.create_table(
        "teams",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("code", sa.String(32), nullable=False, unique=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "team_members",
        sa.Column(
            "team_id",
            sa.Integer(),
            sa.ForeignKey("teams.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index("ix_team_members_user", "team_members", ["user_id"])

    # --- Подписки на события ------------------------------------------------ #
    op.create_table(
        "webhook_endpoints",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("secret", sa.String(128), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "webhook_subscriptions",
        sa.Column(
            "endpoint_id",
            sa.Integer(),
            sa.ForeignKey("webhook_endpoints.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("event", sa.String(32), primary_key=True),
    )
    op.create_check_constraint(
        "ticket_event", "webhook_subscriptions", _in_list("event", TICKET_EVENTS)
    )
    op.create_index("ix_webhook_subscriptions_event", "webhook_subscriptions", ["event"])

    # --- Маршрутизация ------------------------------------------------------ #
    op.add_column("categories", sa.Column("team_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_categories_team", "categories", "teams", ["team_id"], ["id"], ondelete="SET NULL"
    )

    op.add_column("tickets", sa.Column("team_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_tickets_team", "tickets", "teams", ["team_id"], ["id"], ondelete="SET NULL"
    )
    op.create_index("ix_tickets_team_created", "tickets", ["team_id", "created_at"])

    # --- Контроль сроков ---------------------------------------------------- #
    for column in ("first_responded_at", "first_response_breached_at", "resolution_breached_at"):
        op.add_column("tickets", sa.Column(column, sa.DateTime(timezone=True), nullable=True))

    # Существующие заявки: если по заявке уже отвечали, срок первого ответа
    # считается закрытым. Без этого воркер эскалации при первом же проходе
    # разослал бы уведомления по всем старым заявкам разом.
    op.execute(
        """
        UPDATE tickets AS t
        SET first_responded_at = c.first_reply
        FROM (
            SELECT ticket_id, MIN(created_at) AS first_reply
            FROM comments
            WHERE is_internal = false
            GROUP BY ticket_id
        ) AS c
        WHERE c.ticket_id = t.id
          AND EXISTS (
              SELECT 1 FROM comments x
              WHERE x.ticket_id = t.id
                AND x.is_internal = false
                AND x.author_id <> t.requester_id
          )
        """
    )
    # Уже просроченные заявки помечаются разобранными: нарушение состоялось до
    # появления контроля, и эскалировать его задним числом бессмысленно.
    op.execute(
        "UPDATE tickets SET resolution_breached_at = now() "
        "WHERE due_at IS NOT NULL AND due_at < now()"
    )
    op.execute(
        "UPDATE tickets SET first_response_breached_at = now() "
        "WHERE first_response_due_at IS NOT NULL "
        "AND first_response_due_at < now() AND first_responded_at IS NULL"
    )

    # Частичный индекс сужается отметкой нарушения: воркер выбирает только те
    # заявки, по которым эскалация ещё не выполнена.
    op.drop_index("ix_tickets_due_at", table_name="tickets")
    op.create_index(
        "ix_tickets_due_at",
        "tickets",
        ["due_at"],
        postgresql_where=sa.text("due_at IS NOT NULL AND resolution_breached_at IS NULL"),
    )
    op.create_index(
        "ix_tickets_first_response_due_at",
        "tickets",
        ["first_response_due_at"],
        postgresql_where=sa.text(
            "first_response_due_at IS NOT NULL AND first_response_breached_at IS NULL"
        ),
    )

    # --- Журнал изменений (DATA-08) ----------------------------------------- #
    op.add_column("ticket_history", sa.Column("action", sa.String(32), nullable=True))
    op.add_column(
        "ticket_history",
        sa.Column("changeset_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=True),
    )
    # Существующие записи различались только именем поля; восстанавливаем по нему
    # категорию действия, чтобы старая часть журнала читалась так же, как новая.
    op.execute(
        "UPDATE ticket_history SET action = CASE "
        "WHEN field = 'status_id' THEN 'status_changed' "
        "WHEN field = 'comment' THEN 'commented' "
        "ELSE 'updated' END"
    )
    op.alter_column("ticket_history", "action", nullable=False)
    op.create_check_constraint(
        "audit_action", "ticket_history", _in_list("action", AUDIT_ACTIONS)
    )
    op.create_index("ix_ticket_history_changeset", "ticket_history", ["changeset_id"])

    # --- Очередь уведомлений (ARCH-06) -------------------------------------- #
    op.add_column(
        "notifications",
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "notifications", sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("notifications", sa.Column("event_type", sa.String(32), nullable=True))
    op.add_column("notifications", sa.Column("recipient", sa.Text(), nullable=True))
    op.add_column("notifications", sa.Column("webhook_endpoint_id", sa.Integer(), nullable=True))
    op.add_column(
        "notifications",
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_foreign_key(
        "fk_notifications_endpoint",
        "notifications",
        "webhook_endpoints",
        ["webhook_endpoint_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_check_constraint(
        "ck_notifications_attempts_non_negative", "notifications", "attempts >= 0"
    )
    op.create_check_constraint(
        "ticket_event_notifications",
        "notifications",
        f"event_type IS NULL OR {_in_list('event_type', TICKET_EVENTS)}",
    )
    op.create_index("ix_notifications_next_attempt", "notifications", ["next_attempt_at"])

    # Расширение набора статусов: появились «отправляется» и «недоставлено».
    op.drop_constraint("notification_status", "notifications", type_="check")
    op.create_check_constraint(
        "notification_status", "notifications", _in_list("status", NOTIFICATION_STATUSES)
    )


def downgrade() -> None:
    op.drop_constraint("notification_status", "notifications", type_="check")
    # Уведомления в новых состояниях приводятся к прежним: «отправляется» — это
    # незавершённая работа, «недоставлено» — окончательная ошибка.
    op.execute("UPDATE notifications SET status = 'queued' WHERE status = 'sending'")
    op.execute("UPDATE notifications SET status = 'error' WHERE status = 'dead'")
    op.create_check_constraint(
        "notification_status", "notifications", _in_list("status", ("queued", "sent", "error"))
    )

    op.drop_index("ix_notifications_next_attempt", table_name="notifications")
    op.drop_constraint("ticket_event_notifications", "notifications", type_="check")
    op.drop_constraint("ck_notifications_attempts_non_negative", "notifications", type_="check")
    op.drop_constraint("fk_notifications_endpoint", "notifications", type_="foreignkey")
    for column in (
        "updated_at",
        "webhook_endpoint_id",
        "recipient",
        "event_type",
        "next_attempt_at",
        "attempts",
    ):
        op.drop_column("notifications", column)

    op.drop_index("ix_ticket_history_changeset", table_name="ticket_history")
    op.drop_constraint("audit_action", "ticket_history", type_="check")
    op.drop_column("ticket_history", "changeset_id")
    op.drop_column("ticket_history", "action")

    op.drop_index("ix_tickets_first_response_due_at", table_name="tickets")
    op.drop_index("ix_tickets_due_at", table_name="tickets")
    op.create_index(
        "ix_tickets_due_at",
        "tickets",
        ["due_at"],
        postgresql_where=sa.text("due_at IS NOT NULL"),
    )
    for column in ("resolution_breached_at", "first_response_breached_at", "first_responded_at"):
        op.drop_column("tickets", column)

    op.drop_index("ix_tickets_team_created", table_name="tickets")
    op.drop_constraint("fk_tickets_team", "tickets", type_="foreignkey")
    op.drop_column("tickets", "team_id")

    op.drop_constraint("fk_categories_team", "categories", type_="foreignkey")
    op.drop_column("categories", "team_id")

    op.drop_index("ix_webhook_subscriptions_event", table_name="webhook_subscriptions")
    op.drop_table("webhook_subscriptions")
    op.drop_table("webhook_endpoints")

    op.drop_index("ix_team_members_user", table_name="team_members")
    op.drop_table("team_members")
    op.drop_table("teams")
