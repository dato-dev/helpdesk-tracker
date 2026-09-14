"""M15: рабочий календарь и пауза SLA.

Календарь по умолчанию заводится сразу — «Рабочие будни», Пн–Пт 9:00–18:00,
Europe/Moscow: без него в интерфейсе нечего выбрать, а пустой справочник
выглядит как неисправность.

Праздники миграцией не заполняются. Производственный календарь — внешние данные
с собственным сроком годности: вшитый список 2026 года молча устареет в 2027-м
и будет врать, не подавая признаков. Их вводит администратор.

Политики SLA не переназначаются: выбор календаря — решение организации, а не
следствие обновления. Пока он не сделан, сроки считаются как прежде,
круглосуточно (ADR-0004).

Revision ID: e15c8d3a7b21
Revises: d94a7b2f1c68
Create Date: 2026-09-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e15c8d3a7b21"
down_revision: str | None = "d94a7b2f1c68"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_CALENDAR = "Рабочие будни"
DEFAULT_TIMEZONE = "Europe/Moscow"


def upgrade() -> None:
    op.create_table(
        "business_calendars",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        # Имя зоны IANA, а не смещение: смещение меняется вместе с решениями
        # законодателя и дважды в год там, где есть летнее время.
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )

    op.create_table(
        "calendar_workdays",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column(
            "calendar_id",
            sa.Integer(),
            sa.ForeignKey("business_calendars.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("weekday", sa.SmallInteger(), nullable=False),
        sa.Column("starts_at", sa.Time(), nullable=False),
        sa.Column("ends_at", sa.Time(), nullable=False),
        sa.CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_workday_weekday_range"),
        sa.CheckConstraint("ends_at > starts_at", name="ck_workday_interval_order"),
    )
    op.create_index("ix_calendar_workdays_calendar", "calendar_workdays", ["calendar_id"])

    op.create_table(
        "calendar_holidays",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column(
            "calendar_id",
            sa.Integer(),
            sa.ForeignKey("business_calendars.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        # Перенос рабочего дня — тоже исключение: в России суббота бывает
        # рабочей, и справочником одних лишь выходных это не выражается.
        sa.Column("is_working", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("starts_at", sa.Time(), nullable=True),
        sa.Column("ends_at", sa.Time(), nullable=True),
        sa.CheckConstraint(
            "NOT is_working OR (starts_at IS NOT NULL AND ends_at IS NOT NULL)",
            name="ck_holiday_working_has_hours",
        ),
        sa.CheckConstraint(
            "ends_at IS NULL OR starts_at IS NULL OR ends_at > starts_at",
            name="ck_holiday_interval_order",
        ),
    )
    op.create_index(
        "ux_calendar_holidays_day", "calendar_holidays", ["calendar_id", "day"], unique=True
    )

    op.add_column("sla_policies", sa.Column("calendar_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_sla_policies_calendar",
        "sla_policies",
        "business_calendars",
        ["calendar_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.add_column("tickets", sa.Column("sla_paused_at", sa.DateTime(timezone=True), nullable=True))

    connection = op.get_bind()
    calendar_id = connection.execute(
        sa.text(
            "INSERT INTO business_calendars (name, timezone) VALUES (:name, :tz) "
            "ON CONFLICT (name) DO NOTHING RETURNING id"
        ),
        {"name": DEFAULT_CALENDAR, "tz": DEFAULT_TIMEZONE},
    ).scalar()
    if calendar_id is not None:
        for weekday in range(5):
            connection.execute(
                sa.text(
                    "INSERT INTO calendar_workdays (calendar_id, weekday, starts_at, ends_at) "
                    "VALUES (:id, :weekday, '09:00', '18:00')"
                ),
                {"id": calendar_id, "weekday": weekday},
            )


def downgrade() -> None:
    op.drop_column("tickets", "sla_paused_at")
    op.drop_constraint("fk_sla_policies_calendar", "sla_policies", type_="foreignkey")
    op.drop_column("sla_policies", "calendar_id")
    op.drop_index("ux_calendar_holidays_day", table_name="calendar_holidays")
    op.drop_table("calendar_holidays")
    op.drop_index("ix_calendar_workdays_calendar", table_name="calendar_workdays")
    op.drop_table("calendar_workdays")
    op.drop_table("business_calendars")
