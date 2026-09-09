"""Модели данных.

Изменения milestone M4:

* все отметки времени — ``DateTime(timezone=True)`` с ``server_default``
  (DATA-04): раньше колонки были naive, и сроки SLA считались в неопределённой
  зоне;
* индексы под фактические запросы, включая триграммный поиск (DATA-05);
* связи ``relationship`` вместо голых внешних ключей (DATA-06);
* явные правила ``ON DELETE`` (DATA-07);
* перечисления вместо свободных строк (DATA-09).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.clock import utcnow
from app.db.base import Base
from app.domain.notifications import NotificationChannel, NotificationStatus

if TYPE_CHECKING:
    from enum import StrEnum


def _enum_values(enum_class: type[StrEnum]) -> list[str]:
    """Хранить в базе значения перечисления, а не имена его членов.

    По умолчанию SQLAlchemy пишет имя (``EMAIL``), тогда как наружу — в API, в
    CHECK-ограничение миграции и в очередь воркера — уходит значение
    (``email``). Без этого запись через ORM нарушала бы ограничение
    notification_channel на PostgreSQL, а на SQLite расхождение оставалось
    незаметным: там CHECK генерируется по тем же именам.
    """
    return [member.value for member in enum_class]


def _created_at() -> Mapped[datetime]:
    """Колонка времени создания.

    ``default`` и ``server_default`` заданы оба намеренно: первый гарантирует
    timezone-aware значение сразу после вставки через ORM (в том числе на
    SQLite, где ``now()`` возвращает naive), второй защищает от вставок в обход
    приложения — из миграции, скрипта или psql.
    """
    return mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
        nullable=False,
    )


class Role(Base):
    """Роль пользователя."""

    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(16), unique=True)

    users: Mapped[list[UserRole]] = relationship(back_populates="role")


class User(Base):
    """Учётная запись."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = _created_at()

    roles: Mapped[list[UserRole]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )

    __table_args__ = (
        # Список пользователей сортируется по дате регистрации; частичный
        # индекс покрывает основной сценарий — выборку активных.
        Index("ix_users_active_created", "is_active", "created_at"),
    )


class UserRole(Base):
    """Связь пользователя и роли."""

    __tablename__ = "user_roles"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[int] = mapped_column(
        ForeignKey("roles.id", ondelete="RESTRICT"), primary_key=True
    )

    user: Mapped[User] = relationship(back_populates="roles")
    role: Mapped[Role] = relationship(back_populates="users")


class TicketStatus(Base):
    """Статус заявки.

    Идентификатор объявлен автоинкрементным здесь, а не доводится вручную
    скриптом ``migrate.sql`` после миграции, как было раньше (DATA-01).
    """

    __tablename__ = "ticket_statuses"

    # Identity, а не SERIAL: значение по умолчанию сохраняется при явной
    # вставке идентификатора из data-миграции справочников.
    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)


class Priority(Base):
    """Приоритет заявки."""

    __tablename__ = "priorities"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    code: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)
    weight: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (CheckConstraint("weight BETWEEN 1 AND 100", name="ck_priorities_weight"),)


class Category(Base):
    """Категория заявок. Дерево произвольной глубины."""

    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    # SET NULL: удаление родителя не должно уносить с собой поддерево.
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"))

    parent: Mapped[Category | None] = relationship(remote_side=[id], back_populates="children")
    children: Mapped[list[Category]] = relationship(back_populates="parent")


class SLAPolicy(Base):
    """Норматив времени реакции и решения."""

    __tablename__ = "sla_policies"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    first_response_mins: Mapped[int] = mapped_column(Integer, nullable=False)
    resolution_mins: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("first_response_mins > 0", name="ck_sla_first_response_positive"),
        CheckConstraint("resolution_mins > 0", name="ck_sla_resolution_positive"),
        CheckConstraint(
            "resolution_mins >= first_response_mins", name="ck_sla_resolution_after_response"
        ),
    )


class Ticket(Base):
    """Заявка в службу поддержки."""

    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    # RESTRICT: у заявки должен остаться автор. Пользователи отключаются
    # флагом is_active, а не удаляются (DATA-07).
    requester_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    # SET NULL: увольнение исполнителя не должно удалять заявку, она
    # возвращается в общую очередь.
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    status_id: Mapped[int] = mapped_column(
        ForeignKey("ticket_statuses.id", ondelete="RESTRICT"), nullable=False
    )
    priority_id: Mapped[int] = mapped_column(
        ForeignKey("priorities.id", ondelete="RESTRICT"), nullable=False
    )
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL")
    )
    sla_policy_id: Mapped[int | None] = mapped_column(
        ForeignKey("sla_policies.id", ondelete="SET NULL")
    )

    first_response_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )

    requester: Mapped[User] = relationship(foreign_keys=[requester_id], lazy="raise")
    assignee: Mapped[User | None] = relationship(foreign_keys=[assignee_id], lazy="raise")
    status: Mapped[TicketStatus] = relationship(lazy="raise")
    priority: Mapped[Priority] = relationship(lazy="raise")
    category: Mapped[Category | None] = relationship(lazy="raise")
    sla_policy: Mapped[SLAPolicy | None] = relationship(lazy="raise")
    comments: Mapped[list[Comment]] = relationship(
        back_populates="ticket", cascade="all, delete-orphan", lazy="raise"
    )
    history: Mapped[list[TicketHistory]] = relationship(
        back_populates="ticket", cascade="all, delete-orphan", lazy="raise"
    )

    __table_args__ = (
        # Списки заявок всегда отсортированы по дате по убыванию и почти всегда
        # отфильтрованы по статусу либо по заявителю. Составные индексы
        # покрывают и фильтр, и сортировку — без них шёл полный скан (DATA-05).
        Index("ix_tickets_status_created", "status_id", "created_at"),
        Index("ix_tickets_requester_created", "requester_id", "created_at"),
        Index("ix_tickets_assignee_created", "assignee_id", "created_at"),
        Index("ix_tickets_priority_created", "priority_id", "created_at"),
        Index("ix_tickets_category", "category_id"),
        # Контроль просроченных сроков: выбираются только заявки, у которых срок
        # задан, поэтому индекс частичный.
        Index(
            "ix_tickets_due_at",
            "due_at",
            postgresql_where=due_at.isnot(None),
        ),
        # Поиск идёт как ILIKE '%...%', который B-tree использовать не может.
        # Триграммный GIN — единственный способ обойтись без полного скана.
        # Только для PostgreSQL: на SQLite (тесты) индекс не создаётся.
        Index(
            "ix_tickets_subject_trgm",
            "subject",
            postgresql_using="gin",
            postgresql_ops={"subject": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
        Index(
            "ix_tickets_body_trgm",
            "body",
            postgresql_using="gin",
            postgresql_ops={"body": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
    )


class Comment(Base):
    """Сообщение в переписке по заявке."""

    __tablename__ = "comments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    is_internal: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = _created_at()

    ticket: Mapped[Ticket] = relationship(back_populates="comments")
    author: Mapped[User] = relationship(lazy="raise")

    __table_args__ = (Index("ix_comments_ticket_created", "ticket_id", "created_at"),)


class Attachment(Base):
    """Файл, приложенный к заявке.

    Модель существует с первой версии, эндпоинтов пока нет: загрузка вложений
    относится к M10 (ARCH-07).
    """

    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    storage_url: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        CheckConstraint("file_size > 0", name="ck_attachments_size_positive"),
        Index("ix_attachments_ticket", "ticket_id"),
    )


class TicketHistory(Base):
    """Запись журнала изменений заявки."""

    __tablename__ = "ticket_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    # SET NULL: журнал переживает удаление учётной записи, теряя лишь ссылку на
    # автора изменения.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    field: Mapped[str] = mapped_column(String(64), nullable=False)
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    ticket: Mapped[Ticket] = relationship(back_populates="history")

    __table_args__ = (Index("ix_ticket_history_ticket_created", "ticket_id", "created_at"),)


class Notification(Base):
    """Исходящее уведомление в очереди."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"))
    # Перечисления вместо свободных строк: раньше сюда можно было записать что
    # угодно, и воркер получил бы канал, которого не существует (DATA-09).
    channel: Mapped[NotificationChannel] = mapped_column(
        Enum(
            NotificationChannel,
            name="notification_channel",
            native_enum=False,
            length=16,
            values_callable=_enum_values,
        ),
        nullable=False,
    )
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[NotificationStatus] = mapped_column(
        Enum(
            NotificationStatus,
            name="notification_status",
            native_enum=False,
            length=16,
            values_callable=_enum_values,
        ),
        default=NotificationStatus.QUEUED,
        nullable=False,
    )
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        # Воркер выбирает очередь по статусу в порядке поступления.
        Index("ix_notifications_status_created", "status", "created_at"),
    )
