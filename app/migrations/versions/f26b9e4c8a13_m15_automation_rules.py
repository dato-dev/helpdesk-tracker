"""M15: правила автоматизации.

Условия и действия лежат отдельными таблицами, а не одним JSON-полем: набор
полей и операторов иначе перестал бы проверяться при сохранении, и опечатка
обнаруживалась бы на живой заявке (ADR-0017).

Журнал применений с уникальностью «правило + заявка» — не отчётность, а
ограничение: без него правило по времени срабатывало бы на каждом проходе
воркера, пока заявка подходит под условие.

Revision ID: f26b9e4c8a13
Revises: e15c8d3a7b21
Create Date: 2026-09-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f26b9e4c8a13"
down_revision: str | None = "e15c8d3a7b21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TRIGGERS = ("created", "updated", "time_elapsed", "no_reply")
FIELDS = (
    "status",
    "priority_id",
    "category_id",
    "team_id",
    "assignee_id",
    "source",
    "subject",
    "minutes_since_created",
    "minutes_since_updated",
    "minutes_without_reply",
)
OPERATORS = ("eq", "ne", "gte", "lte", "contains", "is_empty", "is_not_empty")
ACTIONS = ("set_priority", "set_category", "set_team", "assign", "notify")

# Должно совпадать с ``app.domain.audit.AuditAction``.
AUDIT_ACTIONS = (
    "created",
    "updated",
    "status_changed",
    "assigned",
    "commented",
    "routed",
    "sla_breached",
    "triaged",
    "ai_assisted",
    "automated",
)


def _in_list(column: str, values: Sequence[str]) -> str:
    """Собрать условие CHECK по списку допустимых значений."""
    joined = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({joined})"


def upgrade() -> None:
    op.create_table(
        "automation_rules",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("trigger", sa.String(16), nullable=False),
        # Порядок применения внутри прохода: значим, когда два правила меняют
        # одно поле, и задан явно, чтобы исход не зависел от порядка вставки.
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_check_constraint(
        "automation_trigger", "automation_rules", _in_list("trigger", TRIGGERS)
    )
    op.create_index("ix_automation_rules_trigger", "automation_rules", ["trigger", "is_active"])

    op.create_table(
        "automation_conditions",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column(
            "rule_id",
            sa.Integer(),
            sa.ForeignKey("automation_rules.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("field", sa.String(32), nullable=False),
        sa.Column("operator", sa.String(16), nullable=False),
        sa.Column("value", sa.String(200), nullable=False, server_default=""),
    )
    op.create_check_constraint(
        "automation_field", "automation_conditions", _in_list("field", FIELDS)
    )
    op.create_check_constraint(
        "automation_operator", "automation_conditions", _in_list("operator", OPERATORS)
    )
    op.create_index("ix_automation_conditions_rule", "automation_conditions", ["rule_id"])

    op.create_table(
        "automation_actions",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column(
            "rule_id",
            sa.Integer(),
            sa.ForeignKey("automation_rules.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("value", sa.String(200), nullable=False, server_default=""),
    )
    op.create_check_constraint("automation_action", "automation_actions", _in_list("kind", ACTIONS))
    op.create_index("ix_automation_actions_rule", "automation_actions", ["rule_id"])

    op.create_table(
        "automation_runs",
        # BIGSERIAL, как у остальных журнальных таблиц: записей столько же,
        # сколько применений правил ко всем заявкам.
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "rule_id",
            sa.Integer(),
            sa.ForeignKey("automation_rules.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "ticket_id",
            sa.BigInteger(),
            sa.ForeignKey("tickets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ux_automation_runs_rule_ticket", "automation_runs", ["rule_id", "ticket_id"], unique=True
    )
    op.create_index("ix_automation_runs_ticket", "automation_runs", ["ticket_id"])

    # Изменения правил отличаются в журнале от правок человека и от эскалации.
    op.drop_constraint("audit_action", "ticket_history", type_="check")
    op.create_check_constraint(
        "audit_action", "ticket_history", _in_list("action", AUDIT_ACTIONS)
    )


def downgrade() -> None:
    op.execute("UPDATE ticket_history SET action = 'updated' WHERE action = 'automated'")
    op.drop_constraint("audit_action", "ticket_history", type_="check")
    op.create_check_constraint(
        "audit_action", "ticket_history", _in_list("action", AUDIT_ACTIONS[:-1])
    )

    op.drop_table("automation_runs")
    op.drop_table("automation_actions")
    op.drop_table("automation_conditions")
    op.drop_table("automation_rules")
