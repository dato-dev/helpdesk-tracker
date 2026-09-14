"""M14: действие журнала «обращались к генеративной модели».

Отправка переписки во внешнюю модель — не изменение заявки, но выход данных
заявителя за периметр. Отвечать на вопрос «чья переписка и когда уходила
наружу» обязан журнал самой заявки: логи приложения ротируются, не привязаны к
заявке и недоступны тому, кто её ведёт.

Revision ID: d94a7b2f1c68
Revises: c83f5a1e6d47
Create Date: 2026-09-12
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "d94a7b2f1c68"
down_revision: str | None = "c83f5a1e6d47"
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
    "ai_assisted",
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
    # Записи удаляются, а не переводятся в `updated`: строка «обращались к
    # модели» в виде правки заявки соврала бы о том, что заявка менялась. След
    # при откате теряется — но выдуманная история хуже отсутствующей.
    op.execute("DELETE FROM ticket_history WHERE action = 'ai_assisted'")
    op.drop_constraint("audit_action", "ticket_history", type_="check")
    op.create_check_constraint("audit_action", "ticket_history", _in_list(PREVIOUS))
