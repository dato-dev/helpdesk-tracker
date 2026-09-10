"""Бот Telegram: разбор команд и ответы (M13).

Команд немного и они простые — бот здесь не заменяет портал, а закрывает случай
«надо завести заявку прямо сейчас, а ноутбук закрыт».

Всё, что бот делает от имени человека, проходит через тот же сервисный слой, что
и веб-интерфейс: правила видимости заявок, расчёт сроков и журнал изменений
одинаковы. Канал не должен становиться обходным путём к чужой переписке.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from loguru import logger

from app.core import metrics
from app.core.config import settings
from app.core.errors import DomainError
from app.domain.channels import ChannelKind, TicketSource
from app.services import channels as channels_service
from app.services import intake

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import User
    from app.integrations.telegram import Update

HELP = (
    "Команды:\n"
    "/link КОД — привязать чат к учётной записи (код выдаётся в веб-интерфейсе)\n"
    "/new текст обращения — завести заявку\n"
    "/status НОМЕР — посмотреть состояние заявки\n"
    "/help — эта справка"
)

UNLINKED = (
    "Чат не привязан к учётной записи. Откройте профиль в веб-интерфейсе, "
    "получите код и отправьте его командой /link КОД."
)


@dataclass(frozen=True, slots=True)
class Reply:
    """Ответ бота собеседнику."""

    chat_id: int
    text: str


def _split(text: str) -> tuple[str, str]:
    """Разделить сообщение на команду и остаток.

    Имя бота в команде (``/new@helpdesk_bot``) отсекается: Telegram добавляет
    его в групповых чатах, где ботов может быть несколько.
    """
    head, _, tail = text.strip().partition(" ")
    command = head.split("@", 1)[0].lower()
    return command, tail.strip()


async def handle(db: AsyncSession, valkey: Valkey, update: Update) -> Reply:
    """Разобрать сообщение и вернуть ответ."""
    command, argument = _split(update.text)

    if command in {"/start", "/help"}:
        return Reply(update.chat_id, HELP)
    if command == "/link":
        return await _link(db, valkey, update, argument)
    return await _authenticated(db, valkey, update, command, argument)


async def _authenticated(
    db: AsyncSession, valkey: Valkey, update: Update, command: str, argument: str
) -> Reply:
    """Обработать команду, требующую привязанного чата."""
    user = await channels_service.resolve(db, ChannelKind.TELEGRAM, str(update.chat_id))
    if user is None:
        return Reply(update.chat_id, UNLINKED)

    handlers = {
        "/new": lambda: _create(db, valkey, update, user, argument),
        "/status": lambda: _status(db, update, user, argument),
    }
    action = handlers.get(command)
    if action is None:
        return Reply(update.chat_id, HELP)

    try:
        return await action()
    except DomainError as exc:
        # Доменная ошибка — это ответ пользователю, а не сбой: «заявка не
        # найдена» он должен увидеть словами.
        return Reply(update.chat_id, exc.detail)


async def _link(db: AsyncSession, valkey: Valkey, update: Update, code: str) -> Reply:
    """Привязать чат по одноразовому коду."""
    if not code:
        return Reply(update.chat_id, "Укажите код: /link КОД")

    user_id = await channels_service.redeem_code(valkey, code)
    if user_id is None:
        # Один и тот же ответ на неверный и на просроченный код: различать их
        # значило бы подсказывать перебирающему, что он на верном пути.
        return Reply(update.chat_id, "Код не найден или уже использован")

    try:
        await channels_service.link(
            db,
            ChannelKind.TELEGRAM,
            external_id=str(update.chat_id),
            user_id=UUID(user_id),
            display_name=update.sender_name,
        )
    except DomainError as exc:
        return Reply(update.chat_id, exc.detail)

    return Reply(update.chat_id, "Чат привязан. Теперь можно заводить заявки командой /new")


async def _create(db: AsyncSession, valkey: Valkey, update: Update, user: User, text: str) -> Reply:
    """Завести заявку из чата."""
    if not text:
        return Reply(update.chat_id, "Опишите обращение: /new не работает принтер")

    # Тема — первая строка, тело — сообщение целиком: в чате пишут сплошным
    # текстом, и отрывать от него «тему» значило бы потерять половину смысла.
    subject = text.splitlines()[0]
    ticket = await intake.open_ticket(
        db,
        valkey,
        requester=user,
        subject=subject,
        body=text,
        source=TicketSource.TELEGRAM,
        priority_code=settings.INBOX_DEFAULT_PRIORITY,
    )
    metrics.tickets_from_channel_total.labels(source=str(TicketSource.TELEGRAM)).inc()
    logger.info("Telegram: заведена заявка #{ticket_id}", ticket_id=ticket.id)

    return Reply(
        update.chat_id,
        f"Заявка #{ticket.id} принята.\n{settings.public_base_url}/tickets/{ticket.id}",
    )


async def _status(db: AsyncSession, update: Update, user: User, argument: str) -> Reply:
    """Показать состояние заявки."""
    raw = argument.lstrip("#").strip()
    if not raw.isdigit():
        return Reply(update.chat_id, "Укажите номер заявки: /status 42")

    ticket = await intake.visible_ticket(db, int(raw), user)
    return Reply(
        update.chat_id,
        f"Заявка #{ticket.id}: {ticket.subject}\n"
        f"Статус: {ticket.status.name}\n"
        f"{settings.public_base_url}/tickets/{ticket.id}",
    )
