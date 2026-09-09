"""M4: справочники как data-миграция.

Заменяет ``app/db/seed.sql``, который приходилось выполнять руками через psql
после накатывания схемы (DATA-01). Идемпотентна: повторный прогон не создаёт
дубликатов и не затирает изменённые названия.

Revision ID: c2d5f8a10b43
Revises: b1a4c7e93f20
Create Date: 2026-09-09
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c2d5f8a10b43"
down_revision: str | None = "b1a4c7e93f20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLES = ["admin", "agent", "user"]

# Коды обязаны совпадать с app.domain.tickets.TicketStatusCode: на них
# опирается модель переходов. Идентификаторы заданы явно, чтобы совпадать со
# стендами, развёрнутыми до этой миграции.
STATUSES = [
    (1, "new", "Новый"),
    (2, "in_progress", "В работе"),
    (3, "pending", "Ожидает ответа"),
    (4, "resolved", "Решён"),
    (5, "closed", "Закрыт"),
]

PRIORITIES = [(1, "low", 10), (2, "medium", 50), (3, "high", 80), (4, "critical", 100)]

CATEGORIES = [(1, "Инцидент"), (2, "Запрос"), (3, "Доступ"), (4, "Оборудование")]

SLA_POLICIES = [
    (1, "Стандарт", 60, 1440),
    (2, "Высокий", 30, 720),
    (3, "Критичный", 15, 240),
]


def upgrade() -> None:
    """Заполнить справочники."""
    connection = op.get_bind()

    for name in ROLES:
        connection.execute(
            sa.text("INSERT INTO roles (name) VALUES (:name) ON CONFLICT (name) DO NOTHING"),
            {"name": name},
        )

    for status_id, code, name in STATUSES:
        connection.execute(
            sa.text(
                "INSERT INTO ticket_statuses (id, code, name) VALUES (:id, :code, :name) "
                "ON CONFLICT (code) DO NOTHING"
            ),
            {"id": status_id, "code": code, "name": name},
        )

    for priority_id, code, weight in PRIORITIES:
        connection.execute(
            sa.text(
                "INSERT INTO priorities (id, code, weight) VALUES (:id, :code, :weight) "
                "ON CONFLICT (code) DO NOTHING"
            ),
            {"id": priority_id, "code": code, "weight": weight},
        )

    for category_id, name in CATEGORIES:
        connection.execute(
            sa.text(
                "INSERT INTO categories (id, name) VALUES (:id, :name) "
                "ON CONFLICT (name) DO NOTHING"
            ),
            {"id": category_id, "name": name},
        )

    for sla_id, name, first_response, resolution in SLA_POLICIES:
        connection.execute(
            sa.text(
                "INSERT INTO sla_policies (id, name, first_response_mins, resolution_mins) "
                "VALUES (:id, :name, :first, :resolution) ON CONFLICT (name) DO NOTHING"
            ),
            {"id": sla_id, "name": name, "first": first_response, "resolution": resolution},
        )

    # Идентификаторы вставлены явно, поэтому счётчики последовательностей нужно
    # подвинуть: иначе первая вставка через API получит уже занятое значение.
    #
    # Запросы выписаны по одному, а не собраны в цикле по именам таблиц: имя
    # таблицы параметром не передаётся, и подстановка его в текст запроса —
    # ровно тот приём, из-за которого возникают SQL-инъекции. Здесь значения
    # были литералами, но отличить безопасный случай от опасного в обзоре
    # нельзя, и статический анализ такое место отмечает справедливо.
    connection.execute(
        sa.text(
            "SELECT setval(pg_get_serial_sequence('ticket_statuses', 'id'), "
            "COALESCE((SELECT MAX(id) FROM ticket_statuses), 0) + 1, false)"
        )
    )
    connection.execute(
        sa.text(
            "SELECT setval(pg_get_serial_sequence('categories', 'id'), "
            "COALESCE((SELECT MAX(id) FROM categories), 0) + 1, false)"
        )
    )
    connection.execute(
        sa.text(
            "SELECT setval(pg_get_serial_sequence('sla_policies', 'id'), "
            "COALESCE((SELECT MAX(id) FROM sla_policies), 0) + 1, false)"
        )
    )


def downgrade() -> None:
    """Удалить справочные записи.

    Удаляются только строки, на которые ничего не ссылается: внешние ключи
    объявлены как RESTRICT, и удаление используемого статуса должно падать, а не
    молча ломать заявки.
    """
    connection = op.get_bind()
    connection.execute(
        sa.text(
            "DELETE FROM sla_policies WHERE name = ANY(:names) "
            "AND id NOT IN (SELECT sla_policy_id FROM tickets WHERE sla_policy_id IS NOT NULL)"
        ),
        {"names": [name for _, name, _, _ in SLA_POLICIES]},
    )
    connection.execute(
        sa.text(
            "DELETE FROM categories WHERE name = ANY(:names) "
            "AND id NOT IN (SELECT category_id FROM tickets WHERE category_id IS NOT NULL)"
        ),
        {"names": [name for _, name in CATEGORIES]},
    )
    connection.execute(
        sa.text(
            "DELETE FROM priorities WHERE code = ANY(:codes) "
            "AND id NOT IN (SELECT priority_id FROM tickets)"
        ),
        {"codes": [code for _, code, _ in PRIORITIES]},
    )
    connection.execute(
        sa.text(
            "DELETE FROM ticket_statuses WHERE code = ANY(:codes) "
            "AND id NOT IN (SELECT status_id FROM tickets)"
        ),
        {"codes": [code for _, code, _ in STATUSES]},
    )
    connection.execute(
        sa.text(
            "DELETE FROM roles WHERE name = ANY(:names) "
            "AND id NOT IN (SELECT role_id FROM user_roles)"
        ),
        {"names": ROLES},
    )
