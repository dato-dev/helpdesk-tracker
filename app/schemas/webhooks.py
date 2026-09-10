"""Схемы подписок внешних систем на события заявок."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Annotated

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.domain.events import TicketEvent

if TYPE_CHECKING:
    from app.db.models import WebhookEndpoint

WebhookName = Annotated[str, StringConstraints(min_length=2, max_length=100)]
# Хотя бы одно событие: подписка без событий не сработает никогда и выглядит как
# рабочая — это худший вид ошибки настройки.
Events = Annotated[list[TicketEvent], Field(min_length=1)]


class WebhookIn(BaseModel):
    """Данные для создания подписки."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "Мониторинг дежурной смены",
                    "url": "https://ops.example.com/hooks/helpdesk",
                    "events": ["ticket.created", "ticket.sla_breached"],
                    "is_active": True,
                }
            ]
        }
    )

    name: WebhookName
    url: AnyHttpUrl
    events: Events
    is_active: bool = True

    @field_validator("events")
    @classmethod
    def _deduplicate(cls, value: list[TicketEvent]) -> list[TicketEvent]:
        """Убрать повторы, сохранив порядок.

        Дубликат в списке означал бы два одинаковых webhook на одно событие:
        подписка хранится по строке на событие, и повтор нарушил бы первичный
        ключ уже в базе.
        """
        return list(dict.fromkeys(value))


class WebhookUpdate(BaseModel):
    """Изменяемые поля подписки."""

    name: WebhookName | None = None
    url: AnyHttpUrl | None = None
    events: Events | None = None
    is_active: bool | None = None


class WebhookOut(BaseModel):
    """Представление подписки.

    Секрета здесь нет и быть не должно: он показывается единственный раз, при
    создании. Иначе доступ к списку подписок давал бы возможность подписывать
    поддельные уведомления от нашего имени.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    url: str
    is_active: bool
    created_at: datetime
    events: list[TicketEvent]

    @classmethod
    def of(cls, endpoint: WebhookEndpoint) -> WebhookOut:
        """Собрать представление, развернув подписки в список событий.

        ``model_validate`` здесь не годится: события лежат в связанной таблице
        строками, а наружу должны уйти плоским списком. Подписки обязаны быть
        загружены заранее — связь объявлена с ``lazy="raise"``.
        """
        return cls(
            id=endpoint.id,
            name=endpoint.name,
            url=endpoint.url,
            is_active=endpoint.is_active,
            created_at=endpoint.created_at,
            events=[item.event for item in endpoint.subscriptions],
        )


class WebhookCreated(WebhookOut):
    """Созданная подписка вместе с секретом подписи.

    Единственное место, где секрет уходит наружу. Значение нужно сохранить у
    получателя сразу: повторно его не покажут, а забытый секрет заменяется
    ротацией.
    """

    secret: str


class WebhookSecret(BaseModel):
    """Новый секрет после ротации."""

    secret: str
