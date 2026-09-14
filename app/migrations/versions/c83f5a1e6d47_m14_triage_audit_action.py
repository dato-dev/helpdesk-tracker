"""M14: действие журнала «разобрано классификатором».

Ограничение CHECK перечисляет допустимые действия поимённо, поэтому новое
значение требует миграции. Так и задумано: молча расширяющийся набор значений
означал бы, что в журнал можно записать опечатку.

Revision ID: c83f5a1e6d47
Revises: b72e18a4f9d3
Create Date: 2026-09-12
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c83f5a1e6d47"
down_revision: str | None = "b72e18a4f9d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Должно совпадать с ``app.domain.audit.AuditAction``.
ACTIONS = (
    "created",
    "updated",
    "status_changed",
    "assigned",
    "commented",
    "routed",
    "sla_breached",
    "triaged",
)
PREVIOUS = ACTIONS[:-1]


def _in_list(values: Sequence[str]) -> str:
    """Собрать условие CHECK по списку допустимых значений."""
    joined = ", ".join(f"'{value}'" for value in values)
    return f"action IN ({joined})"


def upgrade() -> None:
    op.drop_constraint("audit_action", "ticket_history", type_="check")
    op.create_check_constraint("audit_action", "ticket_history", _in_list(ACTIONS))


def downgrade() -> None:
    # Записи нового вида превращаются в обычные правки, а не удаляются: журнал
    # append-only, и терять след автоматического решения при откате схемы
    # нельзя — именно он объясняет, откуда у заявки категория.
    op.execute("UPDATE ticket_history SET action = 'updated' WHERE action = 'triaged'")
    op.drop_constraint("audit_action", "ticket_history", type_="check")
    op.create_check_constraint("audit_action", "ticket_history", _in_list(PREVIOUS))
