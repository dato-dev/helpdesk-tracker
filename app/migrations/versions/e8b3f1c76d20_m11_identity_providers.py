"""M11: внешние источники личности.

Добавляет настройки провайдеров и связь учётных записей с личностями в каталоге,
а также снимает NOT NULL с ``users.password_hash``: у записи, заведённой при
первом входе через каталог, локального пароля нет и быть не должно.

Написана вручную: автогенерация не расставляет CHECK-ограничения перечислений и
не сопровождает снятие NOT NULL пояснением, ради чего оно сделано.

Revision ID: e8b3f1c76d20
Revises: d4a7c2e18b95
Create Date: 2026-09-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e8b3f1c76d20"
down_revision: str | None = "d4a7c2e18b95"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Значения перечисления перечислены строками, а не импортом из app.domain:
# миграция описывает схему на момент своего применения, а перечисление в коде
# будет меняться дальше.
PROVIDER_KINDS = ("oidc", "ldap", "saml")


def upgrade() -> None:
    op.create_table(
        "identity_providers",
        sa.Column("id", sa.Integer(), sa.Identity(), primary_key=True),
        sa.Column("code", sa.String(32), nullable=False, unique=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("issuer", sa.Text(), nullable=False),
        sa.Column("discovery_url", sa.Text(), nullable=True),
        sa.Column("client_id", sa.String(255), nullable=False),
        sa.Column("client_secret", sa.String(512), nullable=False),
        sa.Column("scopes", sa.String(255), nullable=False),
        sa.Column("group_claim", sa.String(64), nullable=False),
        sa.Column("role_rules", sa.Text(), nullable=False),
        sa.Column("default_role", sa.String(16), nullable=True),
        sa.Column("sync_roles", sa.Boolean(), nullable=False),
        sa.Column("allow_jit", sa.Boolean(), nullable=False),
        sa.Column("allow_link_by_email", sa.Boolean(), nullable=False),
        sa.Column("email_domains", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_check_constraint(
        "identity_provider_kind",
        "identity_providers",
        "kind IN ({})".format(", ".join(f"'{value}'" for value in PROVIDER_KINDS)),
    )

    op.create_table(
        "external_identities",
        sa.Column("id", sa.BigInteger(), autoincrement=True, primary_key=True),
        sa.Column(
            "provider_id",
            sa.Integer(),
            sa.ForeignKey("identity_providers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Одна личность провайдера — одна учётная запись. Без ограничения повторный
    # вход после сбоя завёл бы вторую связь, и следующий вход стал бы
    # недетерминированным.
    op.create_index(
        "uq_external_identity", "external_identities", ["provider_id", "subject"], unique=True
    )
    op.create_index("ix_external_identities_user", "external_identities", ["user_id"])

    # Локального пароля у записи, заведённой каталогом, нет. Пустая строка или
    # случайный хэш выглядели бы как «пароль есть, но никто его не знает», и
    # восстановление пароля превратилось бы в обход каталога.
    op.alter_column("users", "password_hash", existing_type=sa.String(255), nullable=True)


def downgrade() -> None:
    # Записи без локального пароля откатить невозможно: пароля для них не
    # существует, а придумать его за пользователя нельзя. Такие записи
    # отключаются — вход по паролю им всё равно недоступен.
    op.execute("UPDATE users SET is_active = false WHERE password_hash IS NULL")
    op.execute("UPDATE users SET password_hash = '!' WHERE password_hash IS NULL")
    op.alter_column("users", "password_hash", existing_type=sa.String(255), nullable=False)

    op.drop_index("ix_external_identities_user", table_name="external_identities")
    op.drop_index("uq_external_identity", table_name="external_identities")
    op.drop_table("external_identities")

    op.drop_constraint("identity_provider_kind", "identity_providers", type_="check")
    op.drop_table("identity_providers")
