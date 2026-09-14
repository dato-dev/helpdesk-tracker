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
    IdentityProvider,
    KnowledgeArticle,
    KnowledgeVersion,
    LdapDirectory,
    Notification,
    Priority,
    Role,
    SLAPolicy,
    Team,
    TeamMember,
    Ticket,
    TicketLink,
    TicketStatus,
    TrackerConnection,
    User,
    UserRole,
    WebhookEndpoint,
    WebhookSubscription,
)
from app.domain.events import TicketEvent
from app.domain.identity import ProviderKind
from app.domain.knowledge import ArticleState, Visibility
from app.domain.ldap import TlsMode
from app.domain.notifications import NotificationChannel
from app.domain.tickets import TicketStatusCode
from app.domain.trackers import LinkKind, LinkState, TrackerKind
from app.domain.webhooks import WebhookFormat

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


async def create_team(
    db: AsyncSession,
    *,
    code: str | None = None,
    name: str = "Команда поддержки",
    members: list[UUID] | None = None,
    is_active: bool = True,
) -> Team:
    """Создать команду и при необходимости наполнить её состав."""
    team = Team(code=code or unique("team"), name=name, is_active=is_active)
    db.add(team)
    await db.flush()

    for user_id in members or []:
        db.add(TeamMember(team_id=team.id, user_id=user_id))
    await db.flush()
    return team


def identity_provider(
    *,
    code: str | None = None,
    name: str = "Провайдер",
    kind: ProviderKind = ProviderKind.OIDC,
    **extra: Any,
) -> IdentityProvider:
    """Собрать источник личности с заполненными обязательными полями.

    Не сохраняет: часть тестов кладёт его в сессию сама, часть — вместе с
    дочерними настройками каталога.
    """
    fields: dict[str, Any] = {
        "code": code or unique("idp"),
        "name": name,
        "kind": kind,
        "is_active": True,
        "issuer": "https://id.example.com/application/o/helpdesk/",
        "client_id": "helpdesk",
        "client_secret": "секрет-провайдера",
        "scopes": "openid profile email",
        "group_claim": "groups",
        "role_rules": "{}",
        "default_role": ROLE_USER,
        "sync_roles": True,
        "allow_jit": True,
        "allow_link_by_email": True,
    }
    return IdentityProvider(**{**fields, **extra})


def ldap_directory(**extra: Any) -> LdapDirectory:
    """Собрать настройки каталога с рабочими значениями по умолчанию."""
    fields: dict[str, Any] = {
        "server_uri": "ldaps://dc.example.com:636",
        "tls_mode": TlsMode.LDAPS,
        "verify_certificate": True,
        "connect_timeout_seconds": 10,
        "bind_dn": "cn=helpdesk,ou=service,dc=example,dc=com",
        "bind_password": "пароль-служебной-записи",
        "user_base_dn": "ou=people,dc=example,dc=com",
        "user_filter": "(&(objectClass=person)(|(uid={login})(mail={login})))",
        "uid_attribute": "entryUUID",
        "email_attribute": "mail",
        "name_attribute": "cn",
        "group_attribute": "memberOf",
        "group_base_dn": "ou=groups,dc=example,dc=com",
        "group_filter": "(&(objectClass=groupOfNames)(member={dn}))",
        "sync_enabled": True,
        "page_size": 500,
    }
    return LdapDirectory(**{**fields, **extra})


async def create_webhook(
    db: AsyncSession,
    *,
    name: str | None = None,
    url: str = "https://ops.example.com/hooks/helpdesk",
    secret: str = "wh_test_secret_value_0123456789abcdef",
    events: list[TicketEvent] | None = None,
    is_active: bool = True,
    format: WebhookFormat = WebhookFormat.GENERIC,  # noqa: A002 — имя поля модели
) -> WebhookEndpoint:
    """Создать подписку внешней системы на события."""
    endpoint = WebhookEndpoint(
        name=name or unique("hook"),
        url=url,
        secret=secret,
        is_active=is_active,
        format=format,
    )
    db.add(endpoint)
    await db.flush()

    for event in events or [TicketEvent.CREATED]:
        db.add(WebhookSubscription(endpoint_id=endpoint.id, event=event))
    await db.flush()
    return endpoint


async def create_tracker(
    db: AsyncSession,
    *,
    kind: TrackerKind = TrackerKind.GITLAB,
    name: str | None = None,
    code: str | None = None,
    account_id: str | None = "bot-1",
    base_url: str = "https://gitlab.example.com",
    project: str = "team/backend",
    **extra: Any,
) -> TrackerConnection:
    """Создать подключённый проект трекера."""
    connection = TrackerConnection(
        code=code or unique("tracker"),
        name=name or unique("Трекер"),
        kind=kind,
        base_url=base_url,
        project=project,
        account_id=account_id,
        **extra,
    )
    db.add(connection)
    await db.flush()
    return connection


async def create_link(
    db: AsyncSession,
    *,
    ticket_id: int,
    connection_id: int,
    external_id: str | None = "17",
    state: LinkState = LinkState.OPEN,
    **extra: Any,
) -> TicketLink:
    """Создать связь заявки с задачей трекера."""
    link = TicketLink(
        ticket_id=ticket_id,
        connection_id=connection_id,
        kind=LinkKind.ISSUE,
        external_id=external_id,
        url=f"https://gitlab.example.com/team/backend/-/issues/{external_id}",
        title="HD-1 Тестовая задача",
        state=state,
        **extra,
    )
    db.add(link)
    await db.flush()
    return link


async def create_article(
    db: AsyncSession,
    *,
    title: str = "Как подключить принтер",
    body: str = "Откройте «Параметры», выберите «Принтеры», нажмите «Добавить».",
    slug: str | None = None,
    state: ArticleState = ArticleState.PUBLISHED,
    visibility: Visibility = Visibility.PUBLIC,
    author_id: UUID | None = None,
    **extra: Any,
) -> KnowledgeArticle:
    """Создать статью базы знаний."""
    article = KnowledgeArticle(
        slug=slug or unique("st"),
        title=title,
        body=body,
        state=state,
        visibility=visibility,
        version=1,
        author_id=author_id,
        **extra,
    )
    db.add(article)
    await db.flush()

    db.add(
        KnowledgeVersion(
            article_id=article.id, version=1, title=title, body=body, author_id=author_id
        )
    )
    await db.flush()
    return article


async def create_notification(
    db: AsyncSession,
    *,
    ticket_id: int | None = None,
    channel: NotificationChannel = NotificationChannel.EMAIL,
    recipient: str = "agent@example.com",
    payload: str = '{"subject": "Тема", "body": "Текст"}',
    **extra: Any,
) -> Notification:
    """Поставить уведомление в очередь напрямую в базе."""
    now = utcnow()
    notification = Notification(
        ticket_id=ticket_id,
        channel=channel,
        recipient=recipient,
        payload=payload,
        created_at=now,
        updated_at=now,
        **extra,
    )
    db.add(notification)
    await db.flush()
    return notification
