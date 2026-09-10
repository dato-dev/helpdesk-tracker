"""Подписки внешних систем на события заявок.

Секрет подписи генерируется здесь и показывается один раз — в ответе на
создание. Дальше он не отдаётся ни в списке, ни поштучно: возможность прочитать
секрет через API означала бы, что доступ к панели администратора равен
возможности подделывать наши же уведомления.
"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

from loguru import logger

from app.core.config import settings
from app.core.errors import ConflictError, NotFoundError, RuleViolationError
from app.db.models import WebhookEndpoint, WebhookSubscription
from app.integrations.webhook import validate_url
from app.repositories import webhooks as repo

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.schemas.webhooks import WebhookIn, WebhookUpdate

# Длина секрета в байтах до кодирования. 32 байта — та же стойкость, что у
# ключа HMAC-SHA256: более длинный секрет хэш-функция всё равно свернёт.
_SECRET_BYTES = 32


def generate_secret() -> str:
    """Сгенерировать секрет подписи."""
    return secrets.token_urlsafe(_SECRET_BYTES)


async def get_or_404(db: AsyncSession, endpoint_id: int) -> WebhookEndpoint:
    """Найти подписку или сообщить, что её нет."""
    endpoint = await repo.get(db, endpoint_id)
    if endpoint is None:
        raise NotFoundError("Подписка не найдена")
    return endpoint


def _check_url(url: str) -> None:
    """Проверить допустимость адреса получателя."""
    try:
        validate_url(url, settings)
    except ValueError as exc:
        raise RuleViolationError(str(exc)) from exc


async def create(db: AsyncSession, payload: WebhookIn) -> tuple[WebhookEndpoint, str]:
    """Создать подписку и вернуть её вместе с секретом.

    Секрет возвращается вызывающему отдельным значением, а не полем модели:
    так его нельзя случайно отдать наружу повторно, добавив поле в схему ответа.
    """
    if await repo.get_by_name(db, payload.name) is not None:
        raise ConflictError("Подписка с таким именем уже существует")
    _check_url(str(payload.url))

    secret = generate_secret()
    endpoint = WebhookEndpoint(
        name=payload.name,
        url=str(payload.url),
        secret=secret,
        is_active=payload.is_active,
    )
    endpoint.subscriptions = [
        WebhookSubscription(event=event) for event in dict.fromkeys(payload.events)
    ]
    db.add(endpoint)
    await db.commit()

    created = await repo.get(db, endpoint.id)
    if created is None:  # pragma: no cover — запись только что зафиксирована
        raise RuntimeError("Подписка исчезла сразу после создания")

    logger.info(
        "Создана подписка webhook {name} на {count} событий",
        name=created.name,
        count=len(payload.events),
    )
    return created, secret


async def update(db: AsyncSession, endpoint_id: int, payload: WebhookUpdate) -> WebhookEndpoint:
    """Изменить подписку."""
    endpoint = await get_or_404(db, endpoint_id)
    changes = payload.model_dump(exclude_unset=True)

    if "url" in changes and changes["url"] is not None:
        changes["url"] = str(changes["url"])
        _check_url(changes["url"])

    events = changes.pop("events", None)
    for field, value in changes.items():
        setattr(endpoint, field, value)

    if events is not None:
        # Полная замена набора: частичное обновление списка подписок потребовало
        # бы отдельных операций «добавить»/«убрать», а администратор мыслит
        # итоговым перечнем событий.
        endpoint.subscriptions = [
            WebhookSubscription(endpoint_id=endpoint.id, event=event)
            for event in dict.fromkeys(events)
        ]

    await db.commit()
    refreshed = await repo.get(db, endpoint_id)
    if refreshed is None:  # pragma: no cover — запись только что изменена
        raise RuntimeError("Подписка исчезла сразу после изменения")
    return refreshed


async def rotate_secret(db: AsyncSession, endpoint_id: int) -> str:
    """Заменить секрет подписи и вернуть новое значение.

    Нужна, когда секрет мог утечь. Смена мгновенная: уведомления, уже стоящие в
    очереди, будут подписаны новым секретом — получатель обязан переключиться
    сразу, поэтому операция выполняется по согласованию с ним.
    """
    endpoint = await get_or_404(db, endpoint_id)
    secret = generate_secret()
    endpoint.secret = secret
    await db.commit()
    logger.warning("Секрет подписки webhook {name} заменён", name=endpoint.name)
    return secret


async def delete(db: AsyncSession, endpoint_id: int) -> None:
    """Удалить подписку."""
    endpoint = await get_or_404(db, endpoint_id)
    await db.delete(endpoint)
    await db.commit()
