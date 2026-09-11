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
from app.domain.audit import AuditAction
from app.domain.channels import ChannelKind, TicketSource
from app.domain.events import TicketEvent
from app.domain.identity import ProviderKind
from app.domain.ldap import TlsMode
from app.domain.notifications import NotificationChannel, NotificationStatus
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

    first_response_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Момент первого ответа сотрудника. Хранится, а не вычисляется запросом по
    # комментариям: воркер эскалации проверяет сроки по всем открытым заявкам
    # разом, и подзапрос к переписке на каждую превратил бы проход в скан.
    first_responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Отметки зафиксированных нарушений. Служат и признаком «эскалация уже
    # выполнена» — без них каждый проход воркера слал бы письмо заново, — и
    # материалом для отчётности по соблюдению SLA.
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
    # экспоненте — см. app.domain.notifications.retry_delay.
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
