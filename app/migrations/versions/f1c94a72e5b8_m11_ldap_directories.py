"""M11: каталоги LDAP и Active Directory.

Параметры соединения вынесены в отдельную таблицу: у OIDC и LDAP не совпадает ни
одна настройка подключения, и общая таблица означала бы полтора десятка колонок,
которые всегда пусты у половины строк — а какая именно половина, зависит от
значения ``kind``. Ограничения СУБД такую схему не защищают.

Revision ID: f1c94a72e5b8
Revises: e8b3f1c76d20
Create Date: 2026-09-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1c94a72e5b8"
down_revision: str | None = "e8b3f1c76d20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Режима без шифрования нет намеренно: простой bind передаёт пароль пользователя
# открытым текстом, и «просто ldap://» здесь означало бы его утечку.
TLS_MODES = ("ldaps", "starttls")


def upgrade() -> None:
    op.create_table(
        "ldap_directories",
        sa.Column(
            "provider_id",
            sa.Integer(),
            sa.ForeignKey("identity_providers.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("server_uri", sa.Text(), nullable=False),
        sa.Column("tls_mode", sa.String(16), nullable=False),
        sa.Column("verify_certificate", sa.Boolean(), nullable=False),
        sa.Column("ca_certificate", sa.Text(), nullable=True),
        sa.Column("connect_timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("bind_dn", sa.String(512), nullable=False),
        sa.Column("bind_password", sa.String(512), nullable=False),
        sa.Column("user_base_dn", sa.Text(), nullable=False),
        sa.Column("user_filter", sa.Text(), nullable=False),
        sa.Column("uid_attribute", sa.String(64), nullable=False),
        sa.Column("email_attribute", sa.String(64), nullable=False),
        sa.Column("name_attribute", sa.String(64), nullable=False),
        sa.Column("group_attribute", sa.String(64), nullable=False),
        sa.Column("group_base_dn", sa.Text(), nullable=True),
        sa.Column("group_filter", sa.Text(), nullable=True),
        sa.Column("sync_enabled", sa.Boolean(), nullable=False),
        sa.Column("page_size", sa.Integer(), nullable=False),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ldap_tls_mode",
        "ldap_directories",
        "tls_mode IN ({})".format(", ".join(f"'{value}'" for value in TLS_MODES)),
    )
    op.create_check_constraint(
        "ck_ldap_page_size", "ldap_directories", "page_size BETWEEN 1 AND 5000"
    )
    op.create_check_constraint(
        "ck_ldap_connect_timeout",
        "ldap_directories",
        "connect_timeout_seconds BETWEEN 1 AND 120",
    )


def downgrade() -> None:
    # Источники типа ldap теряют настройки соединения и работать перестанут;
    # отключаем их явно, чтобы вход не отказывал молча.
    op.execute("UPDATE identity_providers SET is_active = false WHERE kind = 'ldap'")
    op.drop_constraint("ck_ldap_connect_timeout", "ldap_directories", type_="check")
    op.drop_constraint("ck_ldap_page_size", "ldap_directories", type_="check")
    op.drop_constraint("ldap_tls_mode", "ldap_directories", type_="check")
    op.drop_table("ldap_directories")
