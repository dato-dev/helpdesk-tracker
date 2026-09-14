"""Модели данных.

Изменения milestone M4:

* все отметки времени — ``DateTime(timezone=True)`` с ``server_default``
  (DATA-04): раньше колонки были naive, и сроки SLA считались в неопределённой
  зоне;
* индексы под фактические запросы, включая триграммный поиск (DATA-05);
* связи ``relationship`` вместо голых внешних ключей (DATA-06);
* явные правила ``ON DELETE`` (DATA-07);
* перечисления вместо свободных строк (DATA-09).

Изменения milestone M10:

* команды поддержки и их состав (``teams``, ``team_members``), команда у
  категории и у заявки — основа автомаршрутизации;
* журнал изменений получил категорию действия и идентификатор пакета правок
  (DATA-08): по нему видно, какие поля изменены одной операцией;
* очередь уведомлений хранит число попыток и время следующей (ARCH-06);
* подписки внешних систем на события (``webhook_endpoints``).

Изменения milestone M11:

* внешние источники личности (``identity_providers``) и связь учётной записи с
  ней (``external_identities``);
* ``users.password_hash`` допускает NULL: у записи, заведённой при первом входе
  через каталог, локального пароля нет и быть не должно;
* настройки подключения к LDAP вынесены в отдельную таблицу
  (``ldap_directories``): у каталога и у OIDC-провайдера общего только правила
  сопоставления ролей, а параметры соединения не пересекаются вовсе.

Изменения milestone M13:

* у заявки и комментария появился источник (``source``): заявка приходит письмом,
  из чата и от Alertmanager, а не только с портала;
* ``tickets.alert_fingerprint`` — ключ дедупликации повторов алерта;
* ``channel_links`` — привязка учётной записи к внешнему собеседнику (Telegram,
  Mattermost); отделена от ``external_identities``, потому что привязка чата не
  должна давать вход в систему;
* ``inbound_emails`` — журнал разобранных писем: почтовый сервер выдаёт одно и
  то же письмо повторно, и без него ответ попадал бы в заявку дважды.

Изменения milestone M12:

* ``tracker_connections`` — подключённый проект внешнего трекера; способ
  аутентификации выносится в дочернюю таблицу своего вида, как у
  ``ldap_directories``;
* ``ticket_links`` — связь заявки с задачей: отдельная таблица, потому что из
  одного обращения рождается несколько задач, и якорь идемпотентности, потому
  что заводится до обращения к трекеру;
* ``tracker_operations`` — очередь исходящих операций: у операции, в отличие от
  уведомления, есть результат, который надо записать обратно;
* ``tracker_events`` — журнал разобранных вебхуков против повторной доставки;
* ``github_installations``, ``gitlab_projects`` и ``jira_projects`` — параметры
  доступа своего трекера: дочерние таблицы, как ``ldap_directories`` у каталогов.

Изменения milestone M14:

* ``kb_articles`` — статьи базы знаний: текущее содержимое, видимость и
  состояние; полнотекстовый индекс объявлен в миграции по выражению, потому что
  генерируемую колонку с ``to_tsvector`` SQLite не создаст;
* ``kb_article_versions`` — история правок, append-only.
"""

from __future__ import annotations

import uuid
from datetime import date as date_type
from datetime import datetime
from datetime import time as time_type
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    Time,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.clock import utcnow
from app.db.base import Base
from app.domain.audit import AuditAction
from app.domain.automation import ActionKind, ConditionField, Operator, TriggerKind
from app.domain.channels import ChannelKind, TicketSource
from app.domain.events import TicketEvent
from app.domain.identity import ProviderKind
from app.domain.knowledge import ArticleState, Visibility
from app.domain.ldap import TlsMode
from app.domain.notifications import NotificationChannel, NotificationStatus
from app.domain.trackers import LinkKind, LinkState, OperationKind, OperationStatus, TrackerKind
from app.domain.webhooks import WebhookFormat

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


def _enum_column(enum_class: type[StrEnum], name: str, length: int) -> Enum:
    """Колонка-перечисление с единым набором настроек.

    ``native_enum=False``: тип на стороне PostgreSQL пришлось бы менять
    отдельной миграцией при каждом новом значении, а CHECK-ограничение
    обновляется тем же ALTER, что и остальная схема.
    """
    return Enum(
        enum_class,
        name=name,
        native_enum=False,
        length=length,
        values_callable=_enum_values,
    )


# Размерность вектора. Задана и здесь, и настройкой ``EMBEDDING_DIMENSIONS``:
# колонке нужна ширина на этапе DDL, а проверить совпадение можно только в
# рантайме — этим занимается клиент эмбеддингов при первом обращении.
#
# 1024 выбрано намеренно: столько у распространённых многоязычных моделей
# (bge-m3, multilingual-e5-large), а OpenAI text-embedding-3 умеет усекать свой
# вектор до заданной длины. Смена размерности требует миграции.
EMBEDDING_DIMENSIONS = 1024


def _embedding_indexes(table: str) -> tuple[Index, ...]:
    """Индексы под векторный поиск. DDL только для PostgreSQL.

    Расширения ``vector`` в SQLite нет, а быстрые тесты идут на нём. В
    метаданных индексы остаются обязательно — иначе автогенератор миграций
    счёл бы их лишними и предложил удалить.
    """
    return (
        # Косинусное расстояние: тексты разной длины дают векторы разной
        # нормы, и евклидово расстояние между ними меряло бы объём, а не смысл.
        Index(
            f"ix_{table}_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ).ddl_if(dialect="postgresql"),
        # Под выборку «чему ещё не посчитан вектор»: воркер обходит её каждый
        # проход, и без индекса это полный просмотр таблицы.
        Index(
            f"ix_{table}_embedding_pending",
            "id",
            postgresql_where=text("embedding IS NULL"),
        ).ddl_if(dialect="postgresql"),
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
    # NULL означает «локального пароля нет»: учётная запись заведена при первом
    # входе через внешний каталог и обслуживается только им. Вход по паролю для
    # неё невозможен — не «пароль не подошёл», а «пароля не существует» (M11).
    password_hash: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = _created_at()

    roles: Mapped[list[UserRole]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    identities: Mapped[list[ExternalIdentity]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="raise"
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


class Team(Base):
    """Команда поддержки — очередь, в которую попадают заявки.

    Между заявкой и исполнителем появляется промежуточное звено: заявка сначала
    адресуется команде, и лишь потом — конкретному сотруднику. Без него
    нераспределённая заявка лежит в общей куче, и «чужой» она не становится ни
    для кого.
    """

    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = _created_at()

    members: Mapped[list[TeamMember]] = relationship(
        back_populates="team", cascade="all, delete-orphan", lazy="raise"
    )


class TeamMember(Base):
    """Состав команды."""

    __tablename__ = "team_members"

    team_id: Mapped[int] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = _created_at()

    team: Mapped[Team] = relationship(back_populates="members")
    user: Mapped[User] = relationship(lazy="raise")

    __table_args__ = (
        # Обратный обход: в каких командах состоит сотрудник. Прямой обход
        # обслуживается первичным ключом.
        Index("ix_team_members_user", "user_id"),
    )


class IdentityProvider(Base):
    """Внешний источник личности: OIDC-провайдер, каталог LDAP, поставщик SAML.

    Настройки живут в базе, а не в переменных окружения: подключение второго
    провайдера — обычная операция администратора, а не выкладка новой версии.

    ``client_secret`` хранится открытым текстом по той же причине, что и секрет
    подписки webhook: обмен кода на токен требует самого секрета, а не его
    необратимого преобразования. Наружу он не отдаётся ни разу.
    """

    __tablename__ = "identity_providers"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    # Код попадает в адрес (`/auth/sso/{code}/authorize`), поэтому только
    # латиница: кириллица превратилась бы в процентное кодирование.
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[ProviderKind] = mapped_column(
        _enum_column(ProviderKind, "identity_provider_kind", 16), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Ожидаемое значение claim `iss`. Сверяется точным сравнением: несовпадение
    # означает, что токен выпущен не тем, за кого себя выдаёт.
    issuer: Mapped[str] = mapped_column(Text, nullable=False)
    # Адрес документа конфигурации. NULL — собирается из issuer по RFC 8414.
    discovery_url: Mapped[str | None] = mapped_column(Text)
    client_id: Mapped[str] = mapped_column(String(255), nullable=False)
    client_secret: Mapped[str] = mapped_column(String(512), nullable=False)
    scopes: Mapped[str] = mapped_column(String(255), default="openid profile email", nullable=False)

    # --- Сопоставление с ролями системы ----------------------------------- #
    # Имя claim со списком групп. У Authentik и Keycloak это `groups`, у
    # Microsoft Entra ID — `roles` либо `groups` в зависимости от настройки.
    group_claim: Mapped[str] = mapped_column(String(64), default="groups", nullable=False)
    # JSON-объект «группа каталога → роль системы».
    role_rules: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    # Роль, выдаваемая, когда ни одна группа не сопоставлена. NULL означает
    # «не выдавать ничего»: такой пользователь войдёт без прав.
    default_role: Mapped[str | None] = mapped_column(String(16), default="user")
    # Пересчитывать роли при каждом входе. Каталог как источник истины: убрали
    # из группы — роль снимается здесь же.
    sync_roles: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # --- Правила заведения учётных записей --------------------------------- #
    # Создавать запись при первом входе (JIT-provisioning).
    allow_jit: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Связывать внешнюю личность с существующей записью по совпадению адреса.
    # Опасная возможность: провайдер, не проверяющий почту, позволил бы захватить
    # чужую учётную запись, назвавшись её адресом. Поэтому связывание
    # выполняется только при `email_verified` в токене.
    allow_link_by_email: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Разрешённые домены адресов через запятую. Пусто — ограничения нет.
    email_domains: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )

    identities: Mapped[list[ExternalIdentity]] = relationship(
        back_populates="provider", cascade="all, delete-orphan", lazy="raise"
    )
    directory: Mapped[LdapDirectory | None] = relationship(
        back_populates="provider", cascade="all, delete-orphan", lazy="raise", uselist=False
    )


class LdapDirectory(Base):
    """Параметры подключения к каталогу LDAP или Active Directory.

    Отдельная таблица, а полтора десятка колонок, допускающих NULL, в
    ``identity_providers``: у OIDC и LDAP не совпадает ни одна настройка
    соединения, и общая таблица означала бы, что половина колонок всегда пуста, а
    какая именно — зависит от значения ``kind``. Ограничения СУБД такую схему не
    защищают, и проверять её пришлось бы приложением.

    Общая часть — правила сопоставления ролей, признак активности, заведение при
    первом входе — остаётся в ``identity_providers``: она одинакова для любого
    источника личности.
    """

    __tablename__ = "ldap_directories"

    provider_id: Mapped[int] = mapped_column(
        ForeignKey("identity_providers.id", ondelete="CASCADE"), primary_key=True
    )

    # --- Соединение --------------------------------------------------------- #
    server_uri: Mapped[str] = mapped_column(Text, nullable=False)
    tls_mode: Mapped[TlsMode] = mapped_column(
        _enum_column(TlsMode, "ldap_tls_mode", 16), default=TlsMode.LDAPS, nullable=False
    )
    # Отключается только для стенда с самоподписанным сертификатом без своего
    # удостоверяющего центра. Без проверки сертификата шифрование защищает от
    # пассивного перехвата, но не от подмены сервера, а серверу уходит пароль.
    verify_certificate: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    ca_certificate: Mapped[str | None] = mapped_column(Text)
    connect_timeout_seconds: Mapped[int] = mapped_column(Integer, default=10, nullable=False)

    # --- Служебная учётная запись ------------------------------------------- #
    # Нужна для поиска: имени пользователя в каталоге мы заранее не знаем, а
    # анонимный поиск в Active Directory запрещён по умолчанию.
    bind_dn: Mapped[str] = mapped_column(String(512), nullable=False)
    bind_password: Mapped[str] = mapped_column(String(512), nullable=False)

    # --- Поиск пользователей ------------------------------------------------ #
    user_base_dn: Mapped[str] = mapped_column(Text, nullable=False)
    # Шаблон с подстановкой {login}; значение подставляется экранированным по
    # RFC 4515. Сам шаблон задаёт администратор, а не тот, кто входит.
    user_filter: Mapped[str] = mapped_column(
        Text, default="(&(objectClass=person)(|(uid={login})(mail={login})))", nullable=False
    )
    # Неизменный идентификатор записи в каталоге. У OpenLDAP это entryUUID, у
    # Active Directory — objectGUID. Имя не годится: человек меняет фамилию и
    # переезжает между подразделениями, а связь должна пережить и то и другое.
    uid_attribute: Mapped[str] = mapped_column(String(64), default="entryUUID", nullable=False)
    email_attribute: Mapped[str] = mapped_column(String(64), default="mail", nullable=False)
    name_attribute: Mapped[str] = mapped_column(String(64), default="cn", nullable=False)

    # --- Группы -------------------------------------------------------------- #
    group_attribute: Mapped[str] = mapped_column(String(64), default="memberOf", nullable=False)
    # Обратный поиск для каталогов без memberOf: в OpenLDAP этот атрибут даёт
    # оверлей, который включён не везде.
    group_base_dn: Mapped[str | None] = mapped_column(Text)
    group_filter: Mapped[str | None] = mapped_column(Text)

    # --- Синхронизация ------------------------------------------------------- #
    sync_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Каталоги ограничивают размер выдачи; постраничный обход обязателен, иначе
    # на тысяче записей вернётся первая сотня и молча оборвётся.
    page_size: Mapped[int] = mapped_column(Integer, default=500, nullable=False)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    provider: Mapped[IdentityProvider] = relationship(back_populates="directory")

    __table_args__ = (
        CheckConstraint("page_size BETWEEN 1 AND 5000", name="ck_ldap_page_size"),
        CheckConstraint(
            "connect_timeout_seconds BETWEEN 1 AND 120", name="ck_ldap_connect_timeout"
        ),
    )


class ExternalIdentity(Base):
    """Связь учётной записи с личностью во внешнем каталоге.

    Ключ связи — ``subject``, а не адрес почты: адрес меняется при смене
    фамилии или домена, и привязка по нему завела бы человеку вторую учётную
    запись. ``sub`` в OIDC неизменен в пределах провайдера — на то он и есть.
    """

    __tablename__ = "external_identities"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider_id: Mapped[int] = mapped_column(
        ForeignKey("identity_providers.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = _created_at()
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    provider: Mapped[IdentityProvider] = relationship(back_populates="identities")
    user: Mapped[User] = relationship(back_populates="identities")

    __table_args__ = (
        # Одна личность провайдера — одна учётная запись. Без ограничения
        # повторный вход после сбоя завёл бы вторую связь.
        Index("uq_external_identity", "provider_id", "subject", unique=True),
        Index("ix_external_identities_user", "user_id"),
    )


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
    # Правило автомаршрутизации: заявка этой категории уходит в очередь команды.
    # Задаётся данными, а не кодом, — иначе добавление направления поддержки
    # требовало бы правки и релиза приложения.
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"))

    parent: Mapped[Category | None] = relationship(remote_side=[id], back_populates="children")
    children: Mapped[list[Category]] = relationship(back_populates="parent")
    team: Mapped[Team | None] = relationship(lazy="raise")


class BusinessCalendar(Base):
    """Рабочий календарь: часовой пояс и недельный ритм (M15).

    Данные, а не константы в коде: перенос рабочего дня иначе требовал бы
    релиза, а у организации с несколькими площадками календарей несколько.
    """

    __tablename__ = "business_calendars"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    # Имя зоны IANA (`Europe/Moscow`). Смещение хранить нельзя: оно меняется
    # вместе с решениями законодателя и дважды в год в зонах с летним временем.
    timezone: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _created_at()

    workdays: Mapped[list[CalendarWorkday]] = relationship(
        back_populates="calendar", cascade="all, delete-orphan", lazy="raise"
    )
    holidays: Mapped[list[CalendarHoliday]] = relationship(
        back_populates="calendar", cascade="all, delete-orphan", lazy="raise"
    )


class CalendarWorkday(Base):
    """Рабочий интервал одного дня недели.

    Строк на день может быть несколько: обеденный перерыв — это два интервала,
    а не признак у одного.
    """

    __tablename__ = "calendar_workdays"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    calendar_id: Mapped[int] = mapped_column(
        ForeignKey("business_calendars.id", ondelete="CASCADE"), nullable=False
    )
    # Понедельник — 0, как в `datetime.weekday()`.
    weekday: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    starts_at: Mapped[time_type] = mapped_column(Time, nullable=False)
    ends_at: Mapped[time_type] = mapped_column(Time, nullable=False)

    calendar: Mapped[BusinessCalendar] = relationship(back_populates="workdays")

    __table_args__ = (
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_workday_weekday_range"),
        CheckConstraint("ends_at > starts_at", name="ck_workday_interval_order"),
        Index("ix_calendar_workdays_calendar", "calendar_id"),
    )


class CalendarHoliday(Base):
    """Исключение календаря на конкретную дату.

    ``is_working`` отличает праздник от переноса: в России суббота бывает
    рабочей, и справочником одних лишь выходных это не выражается. У рабочего
    исключения часы свои — иначе перенос означал бы обычный день недели, каким
    он был бы по ритму, а это не так.
    """

    __tablename__ = "calendar_holidays"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    calendar_id: Mapped[int] = mapped_column(
        ForeignKey("business_calendars.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date_type] = mapped_column(Date, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # server_default нужен вставкам в обход приложения — из миграции, скрипта
    # или psql: колонка обязательная, а умолчание приложения им неизвестно.
    is_working: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    starts_at: Mapped[time_type | None] = mapped_column(Time)
    ends_at: Mapped[time_type | None] = mapped_column(Time)

    calendar: Mapped[BusinessCalendar] = relationship(back_populates="holidays")

    __table_args__ = (
        # Одна дата — одно исключение: два противоречащих друг другу правила на
        # один день неразрешимы, и выбирать между ними было бы гаданием.
        Index("ux_calendar_holidays_day", "calendar_id", "day", unique=True),
        CheckConstraint(
            "NOT is_working OR (starts_at IS NOT NULL AND ends_at IS NOT NULL)",
            name="ck_holiday_working_has_hours",
        ),
        CheckConstraint(
            "ends_at IS NULL OR starts_at IS NULL OR ends_at > starts_at",
            name="ck_holiday_interval_order",
        ),
    )


class TicketRating(Base):
    """Оценка заявителя по закрытой заявке (M15).

    Одна оценка на заявку: повторная означала бы, что показатель зависит от
    настойчивости, а не от качества работы.
    """

    __tablename__ = "ticket_ratings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    # RESTRICT: у оценки должен остаться автор, как и у заявки. Учётные записи
    # отключаются, а не удаляются (DATA-07).
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    score: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (CheckConstraint("score BETWEEN 1 AND 5", name="ck_rating_score_range"),)


class AutomationRule(Base):
    """Правило автоматизации: триггер, условия и действия (M15).

    Правило отключается, а не удаляется: вместе с удалённым уходит журнал
    применений, а с ним и ответ на вопрос, почему полгода назад у заявок менялся
    приоритет.
    """

    __tablename__ = "automation_rules"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    trigger: Mapped[TriggerKind] = mapped_column(
        _enum_column(TriggerKind, "automation_trigger", 16), nullable=False
    )
    # Порядок применения внутри одного прохода. Значим только когда два правила
    # меняют одно поле; задан явно, чтобы исход не зависел от порядка вставки.
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )

    conditions: Mapped[list[AutomationCondition]] = relationship(
        back_populates="rule", cascade="all, delete-orphan", lazy="raise"
    )
    actions: Mapped[list[AutomationAction]] = relationship(
        back_populates="rule", cascade="all, delete-orphan", lazy="raise"
    )

    __table_args__ = (Index("ix_automation_rules_trigger", "trigger", "is_active"),)


class AutomationCondition(Base):
    """Одна проверка правила.

    Значение хранится строкой: в одном столбце соседствуют номер приоритета,
    кусок темы и число минут. Допустимость пары «поле — оператор» проверяет
    сервис при сохранении.
    """

    __tablename__ = "automation_conditions"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    rule_id: Mapped[int] = mapped_column(
        ForeignKey("automation_rules.id", ondelete="CASCADE"), nullable=False
    )
    field: Mapped[ConditionField] = mapped_column(
        _enum_column(ConditionField, "automation_field", 32), nullable=False
    )
    operator: Mapped[Operator] = mapped_column(
        _enum_column(Operator, "automation_operator", 16), nullable=False
    )
    value: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)

    rule: Mapped[AutomationRule] = relationship(back_populates="conditions")

    __table_args__ = (Index("ix_automation_conditions_rule", "rule_id"),)


class AutomationAction(Base):
    """Одно действие правила."""

    __tablename__ = "automation_actions"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    rule_id: Mapped[int] = mapped_column(
        ForeignKey("automation_rules.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[ActionKind] = mapped_column(
        _enum_column(ActionKind, "automation_action", 16), nullable=False
    )
    value: Mapped[str] = mapped_column(String(200), default="", server_default="", nullable=False)

    rule: Mapped[AutomationRule] = relationship(back_populates="actions")

    __table_args__ = (Index("ix_automation_actions_rule", "rule_id"),)


class AutomationRun(Base):
    """След применения правила к заявке.

    Он же — ограничение «правило применяется к заявке не более одного раза»:
    без него правило по времени срабатывало бы на каждом проходе воркера, пока
    заявка подходит под условие. Уникальный индекс заодно пропускает одну
    запись, сколько бы реплик воркера ни работало.
    """

    __tablename__ = "automation_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    rule_id: Mapped[int] = mapped_column(
        ForeignKey("automation_rules.id", ondelete="CASCADE"), nullable=False
    )
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (
        Index("ux_automation_runs_rule_ticket", "rule_id", "ticket_id", unique=True),
        Index("ix_automation_runs_ticket", "ticket_id"),
    )


class SLAPolicy(Base):
    """Норматив времени реакции и решения."""

    __tablename__ = "sla_policies"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    first_response_mins: Mapped[int] = mapped_column(Integer, nullable=False)
    resolution_mins: Mapped[int] = mapped_column(Integer, nullable=False)
    # Календарь, в часах которого считается норматив. NULL означает
    # календарное время — поведение до M15 (ADR-0004).
    #
    # RESTRICT: удаление календаря, на который ссылается политика, молча
    # вернуло бы её сроки к круглосуточному отсчёту.
    calendar_id: Mapped[int | None] = mapped_column(
        ForeignKey("business_calendars.id", ondelete="RESTRICT")
    )

    calendar: Mapped[BusinessCalendar | None] = relationship(lazy="raise")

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
    # SET NULL: расформирование команды возвращает заявку в общую очередь.
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"))

    # Канал, из которого пришла заявка. По нему видно, откуда идёт поток и
    # почему у части заявок нет категории: письмом её никто не указывает.
    source: Mapped[TicketSource] = mapped_column(
        _enum_column(TicketSource, "ticket_source", 16),
        default=TicketSource.WEB,
        # server_default оставлен: вставка из миграции, скрипта или psql не
        # знает про умолчание приложения, а колонка обязательная.
        server_default=TicketSource.WEB.value,
        nullable=False,
    )
    # Отпечаток алерта Prometheus. Alertmanager повторяет сообщение, пока алерт
    # активен, и без ключа дедупликации за ночь недоступности накопились бы
    # сотни одинаковых заявок.
    alert_fingerprint: Mapped[str | None] = mapped_column(String(64))

    # Векторное представление темы и описания: по нему ищутся дубликаты при
    # создании и похожие решённые заявки для подсказки сотруднику (M14).
    embedding: Mapped[Any | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    embedded_hash: Mapped[str | None] = mapped_column(String(64))
    embedded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    first_response_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Момент ухода в ожидание ответа заявителя (M15). Проставлен — значит отсчёт
    # приостановлен; при возврате в работу рабочее время паузы прибавляется к
    # обоим срокам, и отметка снимается.
    sla_paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Момент первого ответа сотрудника. Хранится, а не вычисляется запросом по
    # комментариям: воркер эскалации проверяет сроки по всем открытым заявкам
    # разом, и подзапрос к переписке на каждую превратил бы проход в скан.
    first_responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Момент, когда заявку решили впервые (M15). Хранится по той же причине:
    # отчёт идёт по всем заявкам разом, и подзапрос в журнал на каждую
    # превратил бы его в перебор. «Впервые» — чтобы переоткрытая и решённая
    # снова заявка не улучшала показатель повторно.
    # Отметки зафиксированных нарушений. Служат и признаком «эскалация уже
    # выполнена» — без них каждый проход воркера слал бы письмо заново, — и
    # материалом для отчётности по соблюдению SLA.
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_response_breached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_breached_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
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
    team: Mapped[Team | None] = relationship(lazy="raise")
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
        # Очередь команды — основной экран сотрудника поддержки.
        Index("ix_tickets_team_created", "team_id", "created_at"),
        # Поиск дубликатов при создании и похожих решённых заявок (M14).
        *_embedding_indexes("tickets"),
        # Один активный инцидент на отпечаток алерта. Частичный: у заявок,
        # заведённых людьми, отпечатка нет, и NULL их не сталкивает.
        Index(
            "uq_tickets_alert_fingerprint",
            "alert_fingerprint",
            unique=True,
            postgresql_where=alert_fingerprint.isnot(None),
        ),
        # Контроль просроченных сроков: выбираются только заявки, у которых срок
        # задан, поэтому индексы частичные. Воркер эскалации ходит по ним раз в
        # минуту, и полный скан таблицы заявок здесь недопустим.
        Index(
            "ix_tickets_due_at",
            "due_at",
            postgresql_where=due_at.isnot(None) & resolution_breached_at.is_(None),
        ),
        Index(
            "ix_tickets_first_response_due_at",
            "first_response_due_at",
            postgresql_where=first_response_due_at.isnot(None)
            & first_response_breached_at.is_(None),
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
    source: Mapped[TicketSource] = mapped_column(
        _enum_column(TicketSource, "ticket_source", 16),
        default=TicketSource.WEB,
        # server_default оставлен: вставка из миграции, скрипта или psql не
        # знает про умолчание приложения, а колонка обязательная.
        server_default=TicketSource.WEB.value,
        nullable=False,
    )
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


class ChannelLink(Base):
    """Привязка учётной записи к внешнему собеседнику.

    Отделено от ``external_identities`` намеренно: там источники личности,
    которым доверена проверка пароля, здесь — способы связаться. Привязка
    Telegram не должна давать вход в систему, и общая таблица к этому неизбежно
    привела бы.
    """

    __tablename__ = "channel_links"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    channel: Mapped[ChannelKind] = mapped_column(
        _enum_column(ChannelKind, "channel_kind", 16), nullable=False
    )
    # Идентификатор собеседника у поставщика канала: chat_id в Telegram,
    # user_id в Mattermost. Имя не годится — его меняют.
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()

    user: Mapped[User] = relationship(lazy="raise")

    __table_args__ = (
        # Один собеседник — одна учётная запись. Иначе повторная привязка завела
        # бы вторую связь, и следующее сообщение попало бы неизвестно кому.
        Index("uq_channel_link", "channel", "external_id", unique=True),
        Index("ix_channel_links_user", "user_id"),
    )


class InboundEmail(Base):
    """Разобранное входящее письмо.

    Существует ради устойчивости к повторам: почтовый сервер выдаёт письмо
    заново, если разбор оборвался между обработкой и пометкой о прочтении, и без
    журнала ответ попадал бы в заявку дважды.
    """

    __tablename__ = "inbound_emails"

    # Message-ID письма — естественный ключ: его назначает отправляющий сервер,
    # и он уникален по определению (RFC 5322 §3.6.4).
    message_id: Mapped[str] = mapped_column(String(512), primary_key=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id", ondelete="SET NULL"))
    comment_id: Mapped[int | None] = mapped_column(ForeignKey("comments.id", ondelete="SET NULL"))
    sender: Mapped[str | None] = mapped_column(String(255))
    # Причина, по которой письмо не превратилось в заявку: автоответ, петля,
    # неизвестный отправитель. Пусто — письмо разобрано.
    skipped_reason: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (Index("ix_inbound_emails_created", "created_at"),)


class TicketHistory(Base):
    """Запись журнала изменений заявки.

    Одна запись — одно изменившееся поле. Правки, сделанные одной операцией,
    связаны общим ``changeset_id``: без него восстановить, что тема и приоритет
    поменялись одним запросом, а не двумя подряд, нельзя — отметки времени
    отличаются на микросекунды и порядок между ними не гарантирован (DATA-08).
    """

    __tablename__ = "ticket_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    # SET NULL: журнал переживает удаление учётной записи, теряя лишь ссылку на
    # автора изменения. NULL здесь также означает «изменение внесла система» —
    # так записываются эскалации SLA, у которых человека-автора нет.
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    action: Mapped[AuditAction] = mapped_column(
        _enum_column(AuditAction, "audit_action", 32),
        default=AuditAction.UPDATED,
        nullable=False,
    )
    changeset_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    field: Mapped[str] = mapped_column(String(64), nullable=False)
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()

    ticket: Mapped[Ticket] = relationship(back_populates="history")

    __table_args__ = (
        Index("ix_ticket_history_ticket_created", "ticket_id", "created_at"),
        Index("ix_ticket_history_changeset", "changeset_id"),
    )


class Notification(Base):
    """Исходящее уведомление в очереди.

    Строка в этой таблице — источник истины о доставке, а список в Valkey — лишь
    сигнал воркеру «есть работа». Обратный порядок означал бы, что очистка
    Valkey теряет неотправленные уведомления безвозвратно (ARCH-06).
    """

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"))
    # Перечисления вместо свободных строк: раньше сюда можно было записать что
    # угодно, и воркер получил бы канал, которого не существует (DATA-09).
    channel: Mapped[NotificationChannel] = mapped_column(
        _enum_column(NotificationChannel, "notification_channel", 16), nullable=False
    )
    # Событие, породившее уведомление. Нужно и получателю (webhook сообщает тип
    # в заголовке), и разбору инцидентов: по нему видно, какой сценарий
    # генерирует поток недоставленных сообщений.
    event_type: Mapped[TicketEvent | None] = mapped_column(
        _enum_column(TicketEvent, "ticket_event", 32)
    )
    # Куда доставлять: адрес почты или URL внешней системы. Отдельной колонкой,
    # а не только внутри payload, — иначе выбрать все уведомления, застрявшие на
    # одном получателе, можно было бы лишь разбором JSON в приложении.
    recipient: Mapped[str | None] = mapped_column(Text)
    webhook_endpoint_id: Mapped[int | None] = mapped_column(
        ForeignKey("webhook_endpoints.id", ondelete="CASCADE")
    )
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[NotificationStatus] = mapped_column(
        _enum_column(NotificationStatus, "notification_status", 16),
        default=NotificationStatus.QUEUED,
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    # Время, раньше которого повторять отправку не следует. Растёт по
    # экспоненте — см. app.domain.retry.retry_delay.
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    # Обновляется при каждой смене статуса. По нему воркер находит уведомления,
    # зависшие в состоянии sending: процесс, взявший их в работу, умер, не
    # завершив отправку.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
        nullable=False,
    )

    endpoint: Mapped[WebhookEndpoint | None] = relationship(lazy="raise")

    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_notifications_attempts_non_negative"),
        # Воркер выбирает очередь по статусу в порядке поступления.
        Index("ix_notifications_status_created", "status", "created_at"),
        # Восстановление после перезапуска: какие уведомления пора повторить.
        Index("ix_notifications_next_attempt", "next_attempt_at"),
    )


class WebhookEndpoint(Base):
    """Подписка внешней системы на события заявок.

    ``secret`` хранится в открытом виде намеренно: подпись HMAC требует самого
    секрета, а не его хэша, — проверить подпись по необратимому преобразованию
    невозможно. Наружу через API он не отдаётся ни разу после создания.
    """

    __tablename__ = "webhook_endpoints"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    secret: Mapped[str] = mapped_column(String(128), nullable=False)
    # Форма тела. У Mattermost она задана самим сервисом, и подписи там нет:
    # секретом служит адрес входящего вебхука, который он выдаёт.
    format: Mapped[WebhookFormat] = mapped_column(
        _enum_column(WebhookFormat, "webhook_format", 16),
        default=WebhookFormat.GENERIC,
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = _created_at()

    subscriptions: Mapped[list[WebhookSubscription]] = relationship(
        back_populates="endpoint", cascade="all, delete-orphan", lazy="raise"
    )


class WebhookSubscription(Base):
    """Событие, на которое подписан эндпоинт.

    Отдельная строка на событие, а не список в текстовой колонке: подписки
    выбираются запросом «кому слать это событие», и разбирать для него строку в
    приложении означало бы читать таблицу целиком на каждое событие.
    """

    __tablename__ = "webhook_subscriptions"

    endpoint_id: Mapped[int] = mapped_column(
        ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), primary_key=True
    )
    event: Mapped[TicketEvent] = mapped_column(
        _enum_column(TicketEvent, "ticket_event", 32), primary_key=True
    )

    endpoint: Mapped[WebhookEndpoint] = relationship(back_populates="subscriptions")

    __table_args__ = (Index("ix_webhook_subscriptions_event", "event"),)


class TrackerConnection(Base):
    """Подключённый проект внешнего трекера (M12).

    Общая часть на все трекеры: куда ходим и по каким правилам синхронизируем.
    Способ аутентификации лежит в дочерней таблице своего вида — как у
    источников личности. Токен GitLab, тройка «app_id + installation_id +
    приватный ключ» GitHub и пара «адрес почты + API-токен» Jira не
    пересекаются ни одним полем, и общая таблица означала бы колонки, пустые у
    двух третей строк.
    """

    __tablename__ = "tracker_connections"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    # Короткий код для адресов вебхуков: /integrations/trackers/{code}.
    # Подставлять числовой идентификатор нельзя — он подсказывает, сколько
    # интеграций заведено, и перебирается.
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[TrackerKind] = mapped_column(
        _enum_column(TrackerKind, "tracker_kind", 16), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )

    # Адрес установки: https://gitlab.example.com, https://api.github.com,
    # https://org.atlassian.net. Свой адрес есть у всех трёх: все трое
    # ставятся и на своём железе.
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    # Проект на стороне трекера: «group/project» и числовой id у GitLab,
    # «owner/repo» у GitHub, ключ проекта у Jira.
    project: Mapped[str] = mapped_column(String(255), nullable=False)

    # Общий секрет входящего вебхука. Хранится открытым: проверка подписи
    # требует самого секрета, а не его хэша. Наружу через API не отдаётся.
    webhook_secret: Mapped[str | None] = mapped_column(String(128))
    # Идентификатор учётной записи, от имени которой мы ходим в трекер.
    # Выясняется при проверке соединения и служит вторым рубежом против петли:
    # события её авторства не разбираются.
    account_id: Mapped[str | None] = mapped_column(String(128))

    # Комментарий из трекера приходит внутренней заметкой: обсуждение
    # разработчиков заявителю чаще вредно, чем полезно. Ошибка в эту сторону
    # исправляется словами, в обратную — уже нет.
    comments_internal: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # Переносить ли состояние задачи на заявку. Выключается там, где трекер
    # ведут по своим правилам и закрытие задачи ничего не говорит о заявке.
    sync_status: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )

    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
        onupdate=utcnow,
        nullable=False,
    )

    links: Mapped[list[TicketLink]] = relationship(
        back_populates="connection", cascade="all, delete-orphan", lazy="raise"
    )
    github: Mapped[GitHubInstallation | None] = relationship(
        back_populates="connection", cascade="all, delete-orphan", lazy="raise", uselist=False
    )
    gitlab: Mapped[GitLabProject | None] = relationship(
        back_populates="connection", cascade="all, delete-orphan", lazy="raise", uselist=False
    )
    jira: Mapped[JiraProject | None] = relationship(
        back_populates="connection", cascade="all, delete-orphan", lazy="raise", uselist=False
    )

    __table_args__ = (Index("ix_tracker_connections_kind", "kind"),)


class TicketLink(Base):
    """Связь заявки с задачей во внешнем трекере (M12).

    Отдельная таблица, а не пара колонок в ``tickets``: из одного обращения
    рождается и issue в бэкенде, и задача у смежников.

    Строка заводится **до** обращения к трекеру, в состоянии ``pending``, и
    служит якорем идемпотентности: порядок «сначала создали задачу, потом
    записали связь» оставляет окно, в котором процесс умирает между шагами, а
    повтор заводит вторую задачу.
    """

    __tablename__ = "ticket_links"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[int] = mapped_column(
        ForeignKey("tracker_connections.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[LinkKind] = mapped_column(
        _enum_column(LinkKind, "ticket_link_kind", 16),
        default=LinkKind.ISSUE,
        server_default=LinkKind.ISSUE.value,
        nullable=False,
    )
    # Идентификатор задачи у трекера: iid в GitLab, number в GitHub, ключ в
    # Jira. NULL, пока задача не создана.
    external_id: Mapped[str | None] = mapped_column(String(64))
    url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(String(255))
    state: Mapped[LinkState] = mapped_column(
        _enum_column(LinkState, "ticket_link_state", 16),
        default=LinkState.PENDING,
        server_default=LinkState.PENDING.value,
        nullable=False,
    )
    # Кто связал. NULL — связь появилась из вебхука: разработчик написал
    # «Closes HD-123» в задаче, которую мы не заводили.
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # Когда состояние последний раз подтверждено трекером. Копия устаревает,
    # если вебхук потерян, и это показывает, насколько.
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _created_at()

    ticket: Mapped[Ticket] = relationship(lazy="raise")
    connection: Mapped[TrackerConnection] = relationship(back_populates="links")

    __table_args__ = (
        # Одна задача трекера — одна связь. Повторный вебхук о той же задаче не
        # должен заводить вторую строку.
        Index(
            "uq_ticket_links_external",
            "connection_id",
            "external_id",
            unique=True,
            postgresql_where=text("external_id IS NOT NULL"),
            sqlite_where=text("external_id IS NOT NULL"),
        ),
        Index("ix_ticket_links_ticket", "ticket_id"),
    )


class GitHubInstallation(Base):
    """Параметры установки GitHub App (M12).

    Дочерняя таблица к ``tracker_connections``: у GitHub, GitLab и Jira не
    совпадает ни одно поле аутентификации, и общая таблица означала бы колонки,
    пустые у двух третей строк.

    GitHub App, а не персональный токен: у приложения права ограничены
    выбранными репозиториями и выданы организацией, а не человеком, — при его
    увольнении интеграция продолжает работать. Приватный ключ хранится как
    есть: подписать им JWT можно только имея сам ключ.
    """

    __tablename__ = "github_installations"

    connection_id: Mapped[int] = mapped_column(
        ForeignKey("tracker_connections.id", ondelete="CASCADE"), primary_key=True
    )
    # Идентификатор самого приложения и идентификатор его установки в
    # организации: первый называет приложение, второй — где оно поставлено.
    app_id: Mapped[str] = mapped_column(String(32), nullable=False)
    installation_id: Mapped[str] = mapped_column(String(32), nullable=False)
    private_key: Mapped[str] = mapped_column(Text, nullable=False)

    connection: Mapped[TrackerConnection] = relationship(back_populates="github")


class GitLabProject(Base):
    """Параметры доступа к проекту GitLab (M12).

    Токен проекта, а не персональный: он принадлежит проекту, а не человеку, и
    переживает его увольнение. Права ограничиваются при выпуске — интеграции
    достаточно ``api`` на одном проекте.

    Хранится открытым: подписать им ничего нельзя, он предъявляется как есть в
    заголовке ``PRIVATE-TOKEN``.
    """

    __tablename__ = "gitlab_projects"

    connection_id: Mapped[int] = mapped_column(
        ForeignKey("tracker_connections.id", ondelete="CASCADE"), primary_key=True
    )
    token: Mapped[str] = mapped_column(String(255), nullable=False)

    connection: Mapped[TrackerConnection] = relationship(back_populates="gitlab")


class JiraProject(Base):
    """Параметры доступа к проекту Jira (M12).

    Два способа аутентификации под одной записью, потому что Jira их и
    предлагает два: в облаке — Basic из адреса почты и API-токена, в Data
    Center — токен предъявляется как Bearer. Признак — заполненный ``email``.

    ``close_transition`` — идентификатор или имя перехода, закрывающего задачу.
    У Jira нет действия «закрыть»: есть переходы рабочего процесса, свои в
    каждом проекте. Пусто — переход ищется по категории целевого статуса, и это
    работает, пока в процессе один путь в «Готово».
    """

    __tablename__ = "jira_projects"

    connection_id: Mapped[int] = mapped_column(
        ForeignKey("tracker_connections.id", ondelete="CASCADE"), primary_key=True
    )
    email: Mapped[str | None] = mapped_column(String(255))
    token: Mapped[str] = mapped_column(String(512), nullable=False)
    close_transition: Mapped[str | None] = mapped_column(String(64))

    connection: Mapped[TrackerConnection] = relationship(back_populates="jira")


class TrackerOperation(Base):
    """Операция, которую нужно выполнить в трекере (M12).

    Устройство то же, что у очереди уведомлений (ARCH-06): строка здесь —
    источник истины, список в Valkey — сигнал воркеру. Отдельная таблица, а не
    новый канал в ``notifications``: у уведомления нет результата, который надо
    записать обратно, а у операции есть — созданная задача и её адрес.
    """

    __tablename__ = "tracker_operations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # Операция ссылается на связь, а не на заявку: связь и есть якорь
    # идемпотентности, по ней повтор узнаёт уже созданную задачу.
    link_id: Mapped[int] = mapped_column(
        ForeignKey("ticket_links.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[OperationKind] = mapped_column(
        _enum_column(OperationKind, "tracker_operation_kind", 24), nullable=False
    )
    status: Mapped[OperationStatus] = mapped_column(
        _enum_column(OperationStatus, "tracker_operation_status", 16),
        default=OperationStatus.QUEUED,
        server_default=OperationStatus.QUEUED.value,
        nullable=False,
    )
    # Тело операции в JSON-строке: текст комментария, причина закрытия.
    # Состав зависит от вида, и разносить его по колонкам значило бы
    # завести по колонке на каждый вид операции.
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
        onupdate=utcnow,
        nullable=False,
    )

    link: Mapped[TicketLink] = relationship(lazy="raise")

    __table_args__ = (Index("ix_tracker_operations_status", "status", "next_attempt_at"),)


class TrackerEvent(Base):
    """Журнал уже учтённого по соединению (M12).

    Две записи одной формы, потому что вопрос к ним один — «это мы уже
    видели?»:

    * разобранная доставка вебхука — трекер повторяет её при любом сомнении в
      успехе, и без журнала комментарий разработчика попадал бы в заявку
      дважды;
    * созданный нами объект (``comment:<id>``) — первый рубеж против петли:
      вебхук о нашем же комментарии приходит наравне с чужими.

    Устроено как ``inbound_emails``: уникальность обеспечивает СУБД, а не
    проверка «сначала посчитаем, потом вставим».
    """

    __tablename__ = "tracker_events"

    connection_id: Mapped[int] = mapped_column(
        ForeignKey("tracker_connections.id", ondelete="CASCADE"), primary_key=True
    )
    # Идентификатор доставки (X-Gitlab-Event-UUID, X-GitHub-Delivery) либо
    # ссылка на созданный нами объект в виде ``comment:<id>``. Пространства не
    # пересекаются: у трекеров идентификатор доставки — UUID.
    delivery_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    event: Mapped[str | None] = mapped_column(String(64))
    # Почему событие не изменило заявку: эхо, неизвестная задача, выключенная
    # синхронизация. Пусто — событие разобрано.
    skipped_reason: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _created_at()

    __table_args__ = (Index("ix_tracker_events_created", "created_at"),)


# Выражение полнотекстового индекса статей. Заголовок весит больше тела
# (`A` против `B`): совпадение в заголовке почти всегда значит больше, чем
# упоминание в середине текста.
KB_FTS_EXPRESSION = (
    "setweight(to_tsvector('russian', coalesce(title, '')), 'A') || "
    "setweight(to_tsvector('russian', coalesce(body, '')), 'B')"
)


class KnowledgeArticle(Base):
    """Статья базы знаний (M14).

    Текущее содержимое лежит здесь, история правок — в
    ``kb_article_versions``. Обратное устройство (только версии, текущая
    отмечена флагом) потребовало бы join на каждый поиск ради строки, которую
    и так можно держать под рукой.

    Полнотекстовый индекс объявлен в миграции по выражению
    ``to_tsvector('russian', title || body)``: генерируемую колонку SQLite не
    создаст, а быстрые тесты идут на нём. Сам поиск — поведение СУБД, и его
    тесты живут в ``tests/integration``.
    """

    __tablename__ = "kb_articles"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    # Адрес статьи. Попадает в ссылки и закладки, поэтому латиницей.
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)

    # SET NULL: удаление категории не должно уносить написанные статьи.
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL")
    )
    visibility: Mapped[Visibility] = mapped_column(
        _enum_column(Visibility, "kb_visibility", 16),
        default=Visibility.PUBLIC,
        server_default=Visibility.PUBLIC.value,
        nullable=False,
    )
    state: Mapped[ArticleState] = mapped_column(
        _enum_column(ArticleState, "kb_article_state", 16),
        default=ArticleState.DRAFT,
        server_default=ArticleState.DRAFT.value,
        nullable=False,
    )

    # Номер текущей версии. Растёт при каждой правке содержимого и служит
    # защитой от потери чужих изменений: редактор присылает номер, который
    # видел, и расхождение означает, что статью успели изменить.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)

    # SET NULL: увольнение автора не должно уносить статью.
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Векторное представление заголовка и текста. NULL — вектор ещё не
    # посчитан: считает его фоновый воркер, а не обработчик запроса, потому что
    # это обращение к чужой модели по сети.
    embedding: Mapped[Any | None] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    # Отпечаток текста, по которому посчитан вектор. Расхождение с текущим
    # означает, что статью правили и вектор пора пересчитать.
    #
    # Отпечаток, а не отметка времени: запись самого вектора двигает
    # ``updated_at``, и по времени статья вечно выглядела бы устаревшей —
    # воркер пересчитывал бы её бесконечно.
    embedded_hash: Mapped[str | None] = mapped_column(String(64))
    embedded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=utcnow,
        server_default=func.now(),
        onupdate=utcnow,
        nullable=False,
    )

    category: Mapped[Category | None] = relationship(lazy="raise")
    versions: Mapped[list[KnowledgeVersion]] = relationship(
        back_populates="article", cascade="all, delete-orphan", lazy="raise"
    )

    __table_args__ = (
        Index("ix_kb_articles_state", "state", "visibility"),
        Index("ix_kb_articles_category", "category_id"),
        # Полнотекстовый индекс с русской морфологией. DDL выпускается только
        # для PostgreSQL: функции `to_tsvector` в SQLite нет, а быстрые тесты
        # идут на нём. В метаданных он остаётся — иначе автогенератор миграций
        # считал бы его лишним и предлагал удалить.
        #
        # Выражение обязано совпадать с тем, что в запросе поиска и в
        # миграции, посимвольно: иначе PostgreSQL индекс не применит и молча
        # уйдёт в последовательный просмотр.
        Index(
            "ix_kb_articles_fts",
            text(KB_FTS_EXPRESSION),
            postgresql_using="gin",
        ).ddl_if(dialect="postgresql"),
        *_embedding_indexes("kb_articles"),
    )


class KnowledgeVersion(Base):
    """Снимок статьи на момент правки (M14).

    Append-only: строки здесь не изменяются и не удаляются, пока жива сама
    статья. Нужен, чтобы показать, что именно поменялось, и вернуться к
    прежнему тексту — ответ в базе знаний бывает испорчен неудачной правкой,
    и восстанавливать его по памяти дорого.
    """

    __tablename__ = "kb_article_versions"

    article_id: Mapped[int] = mapped_column(
        ForeignKey("kb_articles.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # Кто правил. NULL — учётная запись удалена.
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()

    article: Mapped[KnowledgeArticle] = relationship(back_populates="versions")
