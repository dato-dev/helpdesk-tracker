"""Фабрики тестовых данных.

Собирают объекты с осмысленными значениями по умолчанию, чтобы тест указывал
только то, что для него существенно. Без них каждый тест повторял бы полтора
десятка обязательных полей, и понять, какое из них влияет на проверку, было бы
невозможно.

Фабрики работают с любой ``AsyncSession`` — и с SQLite в быстрых тестах, и с
PostgreSQL в интеграционных.
"""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, Any

from app.core.clock import utcnow
from app.core.deps import ROLE_ADMIN, ROLE_AGENT, ROLE_USER
from app.core.security import hash_password
from app.db.models import (
    Category,
    Comment,
    Priority,
    Role,
    SLAPolicy,
    Ticket,
    TicketStatus,
    User,
    UserRole,
)
from app.domain.tickets import TicketStatusCode

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

# Пароль, которым пользуются все фабрики: длиннее политики (12 символов) и не
# входит в список распространённых.
PASSWORD = "правильный-длинный-пароль"

# Идентификаторы статусов фиксированы: модель переходов оперирует кодами, а API
# принимает status_id, и тестам нужно уметь переводить одно в другое.
STATUS_IDS: dict[TicketStatusCode, int] = {
    TicketStatusCode.NEW: 1,
    TicketStatusCode.IN_PROGRESS: 2,
    TicketStatusCode.PENDING: 3,
    TicketStatusCode.RESOLVED: 4,
    TicketStatusCode.CLOSED: 5,
}

STATUS_NAMES: dict[TicketStatusCode, str] = {
    TicketStatusCode.NEW: "Новый",
    TicketStatusCode.IN_PROGRESS: "В работе",
    TicketStatusCode.PENDING: "Ожидает ответа",
    TicketStatusCode.RESOLVED: "Решён",
    TicketStatusCode.CLOSED: "Закрыт",
}

# Счётчик уникальности: адреса и названия обязаны различаться, иначе вторая
# вставка падает на ограничении уникальности, а не на проверяемом поведении.
_counter = itertools.count(1)


def unique(prefix: str) -> str:
    """Вернуть уникальное в пределах прогона значение."""
    return f"{prefix}-{next(_counter)}"


async def seed_reference_data(db: AsyncSession) -> None:
    """Заполнить справочники: роли, статусы, приоритеты, категорию, SLA.

    Повторяет состав data-миграции. В интеграционных тестах справочники уже
    заполнены самой миграцией, поэтому функция там не нужна.
    """
    db.add_all(Role(name=name) for name in (ROLE_ADMIN, ROLE_AGENT, ROLE_USER))
    for code, status_id in STATUS_IDS.items():
        db.add(TicketStatus(id=status_id, code=code, name=STATUS_NAMES[code]))
    db.add(Priority(id=1, code="low", weight=10))
    db.add(Priority(id=2, code="high", weight=80))
    db.add(Category(id=1, name="Инцидент"))
    db.add(SLAPolicy(id=1, name="Стандарт", first_response_mins=60, resolution_mins=1440))
    await db.flush()


async def create_user(
    db: AsyncSession,
    *,
    email: str | None = None,
    full_name: str = "Тестовый пользователь",
    password: str = PASSWORD,
    role: str | None = ROLE_USER,
    is_active: bool = True,
) -> User:
    """Создать пользователя и при необходимости выдать ему роль."""
    user = User(
        email=email or f"{unique('user')}@example.com",
        full_name=full_name,
        password_hash=hash_password(password),
        is_active=is_active,
    )
    db.add(user)
    await db.flush()

    if role is not None:
        from app.repositories import users as users_repo  # noqa: PLC0415

        found = await users_repo.get_role_by_name(db, role)
        if found is None:
            found = Role(name=role)
            db.add(found)
            await db.flush()
        db.add(UserRole(user_id=user.id, role_id=found.id))
        await db.flush()

    return user


async def create_ticket(
    db: AsyncSession,
    *,
    requester_id: UUID,
    subject: str | None = None,
    body: str = "Подробное описание возникшей проблемы",
    status_id: int = STATUS_IDS[TicketStatusCode.NEW],
    priority_id: int = 1,
    **extra: Any,
) -> Ticket:
    """Создать заявку напрямую в базе, минуя API."""
    now = utcnow()
    ticket = Ticket(
        subject=subject or f"Заявка {unique('№')}",
        body=body,
        requester_id=requester_id,
        status_id=status_id,
        priority_id=priority_id,
        created_at=now,
        updated_at=now,
        **extra,
    )
    db.add(ticket)
    await db.flush()
    return ticket


async def create_comment(
    db: AsyncSession,
    *,
    ticket_id: int,
    author_id: UUID,
    body: str = "Текст комментария",
    is_internal: bool = False,
) -> Comment:
    """Создать комментарий напрямую в базе."""
    comment = Comment(
        ticket_id=ticket_id,
        author_id=author_id,
        body=body,
        is_internal=is_internal,
        created_at=utcnow(),
    )
    db.add(comment)
    await db.flush()
    return comment
