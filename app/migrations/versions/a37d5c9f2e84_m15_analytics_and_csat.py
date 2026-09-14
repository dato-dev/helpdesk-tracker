"""M15: отметка решения и оценка заявителя.

``resolved_at`` заполняется задним числом по журналу — один раз, в миграции:
отчёт по историческим заявкам иначе показывал бы, что до обновления их никто не
решал. Дальше отметку ставит сервис при переходе, и подзапрос в журнал больше
не нужен (ADR-0018).

Берётся **первый** переход в «Решена» или «Закрыта»: заявка, переоткрытая и
решённая снова, не должна улучшать показатель повторно.

Revision ID: a37d5c9f2e84
Revises: f26b9e4c8a13
Create Date: 2026-09-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a37d5c9f2e84"
down_revision: str | None = "f26b9e4c8a13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tickets", sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True))

    # Первый переход в решённое состояние по журналу изменений. Журнал хранит
    # идентификатор статуса строкой, поэтому сравнение идёт через справочник.
    op.execute(
        """
        UPDATE tickets AS t
        SET resolved_at = history.first_resolved
        FROM (
            SELECT h.ticket_id, MIN(h.created_at) AS first_resolved
            FROM ticket_history AS h
            JOIN ticket_statuses AS s ON s.id::text = h.new_value
            WHERE h.field = 'status_id' AND s.code IN ('resolved', 'closed')
            GROUP BY h.ticket_id
        ) AS history
        WHERE history.ticket_id = t.id
        """
    )

    op.create_table(
        "ticket_ratings",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        # Уникальность по заявке: повторная оценка означала бы, что показатель
        # зависит от настойчивости, а не от качества работы.
        sa.Column(
            "ticket_id",
            sa.BigInteger(),
            sa.ForeignKey("tickets.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "author_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("score", sa.SmallInteger(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("score BETWEEN 1 AND 5", name="ck_rating_score_range"),
    )


def downgrade() -> None:
    op.drop_table("ticket_ratings")
    op.drop_column("tickets", "resolved_at")
