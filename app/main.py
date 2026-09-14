"""Точка входа приложения."""

from __future__ import annotations

from fastapi import Depends, FastAPI

from app.api.v1 import (
    analytics,
    auth,
    automation,
    calendars,
    comments,
    events,
    integrations,
    knowledge,
    notifications,
    providers,
    reference,
    service,
    sso,
    teams,
    tickets,
    trackers,
    triage,
    users,
    webhooks,
)
from app.core.config import settings
from app.core.deps import get_current_user, get_current_user_for_stream
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging
from app.core.tracing import configure_tracing
from app.db.session import engine
from app.middleware import register_middleware
from app.schemas.common import ProblemDetail

# Ответы об ошибках описаны один раз и подставляются во все маршруты: без этого
# OpenAPI обещает клиенту `{"detail": ...}`, чего API больше не возвращает.
_ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    "4XX": {"model": ProblemDetail, "description": "Ошибка запроса (RFC 9457)"},
    "5XX": {"model": ProblemDetail, "description": "Внутренняя ошибка (RFC 9457)"},
}

# Описание API. Из этой же схемы генерируется клиент фронтенда, поэтому текст
# здесь — не украшение: он единственный источник, из которого интегратор узнаёт
# правила, не выводимые из сигнатур (QA-06).
_DESCRIPTION = """
API системы автоматизации службы технической поддержки.

## Аутентификация

Два пути: локальный пароль и вход через внешнего провайдера (OIDC). У учётной
записи, заведённой каталогом при первом входе, локального пароля нет, и вход по
паролю для неё невозможен.

`POST /api/v1/auth/login` возвращает access-токен со сроком жизни 15 минут;
refresh-токен уходит в httpOnly-cookie и обновляется ротацией — повторное
использование уже потраченного refresh-токена завершает всю сессию. Access-токен
предъявляется в заголовке `Authorization: Bearer <token>`.

Вход через провайдера: `GET /auth/sso/providers` перечисляет доступные,
`POST /auth/sso/{code}/authorize` возвращает адрес перехода, а
`POST /auth/sso/callback` меняет полученный код на сессию системы. Обмен идёт по
Authorization Code Flow с PKCE; `state`, `nonce` и `code_verifier` проверяются.

Все маршруты, кроме `/auth/login`, `/auth/register`, `/auth/refresh`,
`/auth/sso/*` и служебных проб, требуют токен.

## Права

| Роль | Что доступно |
|---|---|
| `user` | только собственные заявки; внутренние заметки не видны |
| `agent` | все заявки, внутренние заметки, смена статуса и исполнителя |
| `admin` | дополнительно справочники, команды, подписки webhook, роли |

## Ошибки

Единый формат — RFC 9457 (`application/problem+json`). Поле `type` ссылается на
раздел документации, `detail` содержит текст для человека. Ошибки валидации
дополнительно несут массив `errors` с указанием полей.

## Постраничная выдача

Списочные методы возвращают `{items, total, limit, offset}` и принимают `limit`
(1..200) и `offset`. Справочники фиксированного размера отдаются массивом.

## События

`GET /api/v1/events/stream` — поток Server-Sent Events, отфильтрованный по
правам получателя. Для интеграций предусмотрены исходящие webhook с подписью
HMAC-SHA256: заголовок `X-Helpdesk-Signature` содержит `sha256=<hex>` от строки
`<timestamp>.<тело запроса>`, отметка времени — в `X-Helpdesk-Timestamp`.
"""

# Разделы схемы. Без описаний теги в Swagger остаются набором слов, по которому
# нельзя понять ни границы раздела, ни требуемые права (QA-06).
_TAGS: list[dict[str, object]] = [
    {"name": "auth", "description": "Вход, обновление сессии, выход, текущий пользователь."},
    {
        "name": "tickets",
        "description": (
            "Заявки: создание, изменение, переходы статусов, назначение исполнителя, "
            "переписка и журнал изменений. Роль `user` работает только со своими заявками."
        ),
    },
    {
        "name": "triage",
        "description": (
            "Подсказки по заявке: похожие открытые заявки, разбор классификатором, "
            "черновик ответа и сводка переписки. Предложения, а не решения: "
            "применяет и отправляет их человек."
        ),
    },
    {
        "name": "analytics",
        "description": (
            "Отчётность: сводка за период, нагрузка на сотрудников, категории, динамика, "
            "оценки заявителей и выгрузка в CSV. Отчёты — сотруднику, оценка — заявителю."
        ),
    },
    {
        "name": "automation",
        "description": (
            "Правила автоматизации: триггер, условия, действия и «сухой прогон». "
            "Заводит их администратор; след применений по заявке виден сотруднику."
        ),
    },
    {
        "name": "calendars",
        "description": (
            "Рабочие календари: часовые пояса, недельное расписание, праздники и переносы. "
            "По ним считаются сроки SLA. Изменение — администратору."
        ),
    },
    {"name": "comments", "description": "Операции над отдельными комментариями."},
    {
        "name": "events",
        "description": "Поток изменений (SSE) для живого обновления интерфейса.",
    },
    {
        "name": "reference",
        "description": (
            "Справочники: статусы, приоритеты, категории, политики SLA. "
            "Чтение — любому сотруднику, изменение — администратору."
        ),
    },
    {
        "name": "teams",
        "description": (
            "Команды поддержки и их состав. Команда категории определяет очередь, "
            "в которую автоматически попадает новая заявка."
        ),
    },
    {
        "name": "notifications",
        "description": (
            "Очередь исходящих уведомлений. Отправку выполняет фоновый воркер "
            "с повторами по экспоненте и списком недоставленных."
        ),
    },
    {
        "name": "webhooks",
        "description": (
            "Подписки внешних систем на события заявок. Секрет подписи "
            "показывается один раз — при создании подписки."
        ),
    },
    {
        "name": "identity",
        "description": (
            "Внешние источники личности: OIDC-провайдеры, сопоставление групп "
            "каталога с ролями системы. Только для администратора."
        ),
    },
    {
        "name": "integrations",
        "description": (
            "Приём заявок извне: вебхук Alertmanager, slash-команда Mattermost и "
            "вебхуки трекеров задач. Каждая точка проверяет собственный общий "
            "секрет или подпись, а не токен системы."
        ),
    },
    {
        "name": "trackers",
        "description": (
            "Связь заявок с задачами GitLab, GitHub и Jira. Подключение трекера — "
            "администратору, связывание конкретной заявки — сотруднику поддержки."
        ),
    },
    {
        "name": "knowledge",
        "description": (
            "База знаний: статьи с историей правок и поиск по ним с русской "
            "морфологией. Чтение — любому вошедшему, написание — сотруднику."
        ),
    },
    {"name": "users", "description": "Учётные записи и роли. Изменение — администратору."},
    {"name": "service", "description": "Пробы состояния и метрики. Без аутентификации."},
]

# Логирование настраивается до создания приложения: сообщения самого старта
# должны попасть в тот же формат, что и остальные.
configure_logging()

app = FastAPI(
    title="HelpDesk API",
    version="2.1.0",
    summary="API системы автоматизации службы технической поддержки",
    description=_DESCRIPTION,
    openapi_tags=_TAGS,
    responses=_ERROR_RESPONSES,
)

register_middleware(app)
register_exception_handlers(app)
configure_tracing(app, engine)

# Аутентификация обязательна по умолчанию: зависимость навешивается на роутер
# целиком, а не на отдельные эндпоинты. Забыть её при добавлении нового
# маршрута невозможно — раньше её не было ни на одном (SEC-01).
_authenticated = [Depends(get_current_user)]

# Единственный роутер без обязательной аутентификации. Внутри него открыты
# только /register, /login и /refresh; /me и /logout требуют токен сами.
app.include_router(auth.router, prefix="/api/v1/auth", tags=["auth"])

# Вход через внешнего провайдера тоже открыт: это и есть вход. Публичность
# подтверждается явным списком в tests/api/test_authentication_required.py —
# незаметно добавить сюда новый открытый маршрут нельзя.
app.include_router(sso.router, prefix="/api/v1/auth/sso", tags=["auth"])

# Входящие интеграции: у каждой свой общий секрет, который настраивают вместе с
# ней самой. Наш токен ни Alertmanager, ни Mattermost предъявить не могут — они
# о нём не знают. Публичность подтверждается явным списком в
# tests/api/test_authentication_required.py (M13).
app.include_router(integrations.router, prefix="/api/v1/integrations", tags=["integrations"])

# Каждый роутер монтируется с полным префиксом; путей вида "/tickets/..." внутри
# роутера, подключённого к "/api/v1", больше нет (ARCH-09).
app.include_router(
    tickets.router, prefix="/api/v1/tickets", tags=["tickets"], dependencies=_authenticated
)
# Подсказки по заявке живут под тем же префиксом, но отдельным роутером и со
# своим тегом: это не работа с заявкой, а предложения о ней (M14).
app.include_router(
    triage.router, prefix="/api/v1/tickets", tags=["triage"], dependencies=_authenticated
)
app.include_router(
    comments.router, prefix="/api/v1/comments", tags=["comments"], dependencies=_authenticated
)

# Отчёты считаются по всем заявкам и потому закрыты ролью сотрудника; оценку
# ставит заявитель на своей заявке — проверку делает сервис (M15).
app.include_router(
    analytics.router, prefix="/api/v1/analytics", tags=["analytics"], dependencies=_authenticated
)

# Правила меняют чужие заявки, поэтому заводит их администратор; отдельным
# методом доступен след применений по заявке — он нужен тому, кто её ведёт (M15).
app.include_router(
    automation.router, prefix="/api/v1/automation", tags=["automation"], dependencies=_authenticated
)

# Календарь читают все, кто видит заявку: по нему видно, почему у неё такой
# срок. Меняет его администратор — правка расписания меняет сроки всех заявок,
# созданных после неё (M15).
app.include_router(
    calendars.router, prefix="/api/v1/calendars", tags=["calendars"], dependencies=_authenticated
)
app.include_router(
    users.router, prefix="/api/v1/users", tags=["users"], dependencies=_authenticated
)
app.include_router(users.roles, prefix="/api/v1/roles", tags=["users"], dependencies=_authenticated)

# Настройка подключений закрыта ролью администратора, связывание заявки —
# сотрудником; общая зависимость поверх этого обязательна, иначе новый маршрут
# раздела оказался бы открытым по недосмотру (M12).
app.include_router(
    trackers.router, prefix="/api/v1/trackers", tags=["trackers"], dependencies=_authenticated
)

# База знаний открыта любому вошедшему: ответ должен находиться до создания
# заявки. Видимость ограничивает запрос, а не эндпоинт (M14).
app.include_router(
    knowledge.router, prefix="/api/v1/knowledge", tags=["knowledge"], dependencies=_authenticated
)

# Единственный роутер с собственной проверкой токена вместо общей. Причина не в
# послаблении: SSE-ответ живёт часами, а общая зависимость всё это время держала
# бы открытой сессию БД (см. `get_current_user_for_stream`).
app.include_router(
    events.router,
    prefix="/api/v1/events",
    tags=["events"],
    dependencies=[Depends(get_current_user_for_stream)],
)
app.include_router(
    reference.categories,
    prefix="/api/v1/categories",
    tags=["reference"],
    dependencies=_authenticated,
)
app.include_router(
    reference.statuses,
    prefix="/api/v1/statuses",
    tags=["reference"],
    dependencies=_authenticated,
)
app.include_router(
    reference.priorities,
    prefix="/api/v1/priorities",
    tags=["reference"],
    dependencies=_authenticated,
)
app.include_router(
    reference.sla,
    prefix="/api/v1/sla-policies",
    tags=["reference"],
    dependencies=_authenticated,
)
app.include_router(
    teams.router, prefix="/api/v1/teams", tags=["teams"], dependencies=_authenticated
)
app.include_router(
    notifications.router,
    prefix="/api/v1/notifications",
    tags=["notifications"],
    dependencies=_authenticated,
)
app.include_router(
    webhooks.router, prefix="/api/v1/webhooks", tags=["webhooks"], dependencies=_authenticated
)
app.include_router(
    providers.router,
    prefix="/api/v1/identity-providers",
    tags=["identity"],
    dependencies=_authenticated,
)


# Служебные эндпоинты без аутентификации: пробы опрашивает Kubernetes, метрики —
# Prometheus, и ни тот, ни другой не умеют предъявлять токен. Доступ к ним
# ограничивается на уровне сети (NetworkPolicy, M9).
app.include_router(service.router, tags=["service"])


__all__ = ["app", "settings"]
