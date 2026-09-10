"""Привязка чатов к учётным записям (M13).

Собеседника в мессенджере надо опознать: иначе бот либо принимает заявки от кого
угодно, либо не принимает ни от кого. Опознание выполняется одноразовым кодом —
пользователь получает его в веб-интерфейсе, где он уже вошёл, и отправляет боту.

Почему не по номеру телефона или имени: Telegram не сообщает боту ни адреса
почты, ни телефона без отдельного согласия, а имя пользователя меняется и не
принадлежит никому постоянно.

Привязка **не даёт входа в систему**: она отвечает на вопрос «кто со мной
разговаривает», а не «какой у него пароль». Поэтому она и хранится отдельно от
``external_identities``.
"""

from __future__ import annotations

import secrets
import string
from typing import TYPE_CHECKING, cast

from loguru import logger

from app.core.config import settings
from app.core.errors import ConflictError, NotFoundError
from app.db.models import ChannelLink
from app.repositories import channels as repo

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import User
    from app.domain.channels import ChannelKind

_CODE_KEY = "channel:code:{code}"

# Алфавит кода: без нуля, единицы, O и I — их путают при переписывании с экрана
# телефона, а код вводится руками.
_ALPHABET = "".join(sorted(set(string.ascii_uppercase + string.digits) - set("O0I1")))
_CODE_LENGTH = 8


def generate_code() -> str:
    """Сгенерировать код привязки.

    Восемь символов из 32-символьного алфавита — 40 бит: подобрать за десять
    минут жизни кода невозможно, а переписать с экрана несложно.
    """
    return "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LENGTH))


async def issue_code(valkey: Valkey, user_id: UUID) -> tuple[str, int]:
    """Выдать пользователю одноразовый код привязки."""
    code = generate_code()
    ttl = settings.CHANNEL_LINK_CODE_TTL_SECONDS
    await valkey.set(_CODE_KEY.format(code=code), str(user_id), ex=ttl)
    return code, ttl


async def redeem_code(valkey: Valkey, code: str) -> str | None:
    """Погасить код и вернуть идентификатор владельца.

    Чтение с удалением одной командой: код одноразовый, и две операции оставили
    бы окно, в котором его успевают применить дважды.
    """
    normalized = code.strip().upper()
    if not normalized:
        return None
    return cast("str | None", await valkey.getdel(_CODE_KEY.format(code=normalized)))


async def link(
    db: AsyncSession,
    channel: ChannelKind,
    *,
    external_id: str,
    user_id: UUID,
    display_name: str | None,
) -> ChannelLink:
    """Связать собеседника с учётной записью."""
    existing = await repo.get_link(db, channel, external_id)
    if existing is not None:
        if existing.user_id == user_id:
            return existing
        # Собеседник уже связан с другой записью. Молча переставить связь
        # нельзя: следующее уведомление ушло бы не тому человеку.
        raise ConflictError("Этот чат уже привязан к другой учётной записи")

    entity = ChannelLink(
        channel=channel,
        external_id=external_id,
        user_id=user_id,
        display_name=display_name,
    )
    db.add(entity)
    await db.commit()

    logger.info(
        "Канал {channel}: чат привязан к пользователю {user_id}",
        channel=str(channel),
        user_id=str(user_id),
    )
    return entity


async def unlink(db: AsyncSession, channel: ChannelKind, user_id: UUID) -> None:
    """Снять привязку пользователя в канале."""
    links = [item for item in await repo.list_for_user(db, user_id) if item.channel == channel]
    if not links:
        raise NotFoundError("Привязка не найдена")
    for item in links:
        await db.delete(item)
    await db.commit()


async def resolve(db: AsyncSession, channel: ChannelKind, external_id: str) -> User | None:
    """Определить пользователя по собеседнику.

    ``None`` означает «чат не привязан либо запись отключена»: собеседник в этом
    случае получает предложение привязаться, а не молчание.
    """
    found = await repo.get_link(db, channel, external_id)
    if found is None or not found.user.is_active:
        return None
    return found.user
