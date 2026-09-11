"""Воркер бота Telegram (M13).

Длинный опрос: Telegram держит запрос открытым, пока не появится обновление.
Вебхук потребовал бы публичного адреса с действующим сертификатом, которого у
внутренней системы поддержки обычно нет, — и через прокси он всё равно не
работал бы.

Смещение подтверждения хранится в Valkey, а не в памяти процесса: Telegram
выдаёт неподтверждённые обновления сутки, и после перезапуска воркер иначе
разобрал бы их заново.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from loguru import logger

from app.core.config import settings
from app.integrations.telegram import TelegramClient, TelegramError
from app.services import telegram as service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

# Последнее подтверждённое обновление. Ключ один на установку: бот тоже один.
_OFFSET_KEY = "telegram:offset"


async def poll_once(db: AsyncSession, valkey: Valkey, client: TelegramClient) -> int:
    """Забрать порцию обновлений и ответить на них.

    Возвращает число обработанных сообщений: ненулевое означает, что очередь
    обновлений не пуста и следующий проход можно начать немедленно.
    """
    raw = cast("str | None", await valkey.get(_OFFSET_KEY))
    offset = int(raw) if raw is not None else None

    try:
        updates = await client.poll(offset)
    except TelegramError as exc:
        # Недоступность Bot API — обычное дело за прокси. Воркер не падает:
        # остальные его циклы к Telegram отношения не имеют.
        logger.warning("Telegram недоступен: {reason}", reason=exc)
        return 0

    if not updates:
        return 0

    for update in updates:
        try:
            reply = await service.handle(db, valkey, update)
            await client.send(reply.chat_id, reply.text)
        except TelegramError as exc:
            # Ответ не ушёл: собеседник заблокировал бота или оборвалась сеть.
            # Обновление всё равно подтверждаем — повторять разбор бессмысленно,
            # заявка уже заведена.
            logger.warning("Ответ в Telegram не доставлен: {reason}", reason=exc)
        except Exception:
            logger.exception("Сообщение Telegram не обработано")
            await db.rollback()

    # Подтверждаем всю порцию разом: смещение на единицу больше последнего
    # разобранного — так требует Bot API.
    await valkey.set(_OFFSET_KEY, str(max(item.update_id for item in updates) + 1))
    return len(updates)


async def build_client() -> TelegramClient | None:
    """Собрать клиент бота, если он настроен.

    ``None`` означает «бот выключен»: воркер тогда не поднимает цикл вовсе, а не
    опрашивает несуществующий адрес.
    """
    if not settings.telegram_enabled:
        return None
    try:
        client = TelegramClient(settings)
    except TelegramError as exc:  # pragma: no cover — токен проверен выше
        logger.warning("Бот Telegram не настроен: {reason}", reason=exc)
        return None

    try:
        name = await client.check()
    except TelegramError as exc:
        # Проверка при запуске: ошибка в токене или недоступный прокси иначе
        # обнаружились бы первым сообщением пользователя, которое пропало бы.
        logger.warning("Bot API не отвечает: {reason}", reason=exc)
        return client

    logger.info("Бот Telegram подключён: @{name}", name=name or "неизвестно")
    return client
