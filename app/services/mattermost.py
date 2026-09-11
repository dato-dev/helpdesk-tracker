"""Slash-команда Mattermost (M13).

Команда приходит обычной формой, а не JSON: так устроены slash-команды
Mattermost. Подлинность подтверждается токеном, который Mattermost выдаёт при
создании команды и присылает в каждом запросе.

Собеседник опознаётся так же, как в Telegram, — одноразовым кодом из
веб-интерфейса. Идентификатор пользователя Mattermost уникален внутри установки,
но ничего не говорит о том, кто это в нашей системе: адрес почты slash-команда
не передаёт.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from loguru import logger

from app.core import metrics
from app.core.config import settings
from app.core.errors import AuthenticationError, DomainError
from app.domain import secrets as secrets_domain
from app.domain.channels import ChannelKind, TicketSource
from app.services import channels as channels_service
from app.services import intake

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import User

HELP = (
    "Использование:\n"
    "`link КОД` — привязать учётную запись (код выдаётся в веб-интерфейсе)\n"
    "`new текст обращения` — завести заявку\n"
    "`status НОМЕР` — посмотреть состояние заявки"
)

UNLINKED = (
    "Учётная запись не привязана. Откройте профиль в веб-интерфейсе, получите код "
    "и отправьте его командой `link КОД`."
)


@dataclass(frozen=True, slots=True)
class Command:
    """Разобранная slash-команда."""

    token: str
    user_id: str
    user_name: str | None
    text: str


def verify(command: Command) -> None:
    """Проверить подлинность запроса."""
    expected = settings.MATTERMOST_COMMAND_TOKEN
    if expected is None:
        raise AuthenticationError("Интеграция с Mattermost не настроена")
    if not secrets_domain.matches(expected.get_secret_value(), command.token):
        logger.warning("Mattermost: неверный токен slash-команды")
        raise AuthenticationError("Неверный токен команды")


async def handle(db: AsyncSession, valkey: Valkey, command: Command) -> str:
    """Разобрать команду и вернуть текст ответа."""
    verb, _, argument = command.text.strip().partition(" ")
    verb = verb.lower()
    argument = argument.strip()

    if verb == "link":
        return await _link(db, valkey, command, argument)

    user = await channels_service.resolve(db, ChannelKind.MATTERMOST, command.user_id)
    if user is None:
        return UNLINKED

    try:
        if verb == "new":
            return await _create(db, valkey, user, argument)
        if verb == "status":
            return await _status(db, user, argument)
    except DomainError as exc:
        # Доменная ошибка — это ответ пользователю, а не сбой: «заявка не
        # найдена» он должен увидеть словами.
        return exc.detail

    return HELP


async def _link(db: AsyncSession, valkey: Valkey, command: Command, code: str) -> str:
    """Привязать учётную запись Mattermost по одноразовому коду."""
    if not code:
        return "Укажите код: `link КОД`"

    user_id = await channels_service.redeem_code(valkey, code)
    if user_id is None:
        # Один ответ на неверный и на просроченный код: различать их значило бы
        # подсказывать перебирающему, что он на верном пути.
        return "Код не найден или уже использован"

    try:
        await channels_service.link(
            db,
            ChannelKind.MATTERMOST,
            external_id=command.user_id,
            user_id=UUID(user_id),
            display_name=command.user_name,
        )
    except DomainError as exc:
        return exc.detail

    return "Учётная запись привязана. Теперь заявки можно заводить командой `new`"


async def _create(db: AsyncSession, valkey: Valkey, user: User, text: str) -> str:
    """Завести заявку из чата."""
    if not text:
        return "Опишите обращение: `new не работает принтер`"

    ticket = await intake.open_ticket(
        db,
        valkey,
        requester=user,
        # Тема — первая строка, тело — сообщение целиком: в чате пишут сплошным
        # текстом, и отрывать от него «тему» значило бы потерять половину смысла.
        subject=text.splitlines()[0],
        body=text,
        source=TicketSource.MATTERMOST,
        priority_code=settings.INBOX_DEFAULT_PRIORITY,
    )
    metrics.tickets_from_channel_total.labels(source=str(TicketSource.MATTERMOST)).inc()
    logger.info("Mattermost: заведена заявка #{ticket_id}", ticket_id=ticket.id)

    return f"Заявка #{ticket.id} принята: {settings.public_base_url}/tickets/{ticket.id}"


async def _status(db: AsyncSession, user: User, argument: str) -> str:
    """Показать состояние заявки."""
    raw = argument.lstrip("#").strip()
    if not raw.isdigit():
        return "Укажите номер заявки: `status 42`"

    ticket = await intake.visible_ticket(db, int(raw), user)
    return (
        f"Заявка #{ticket.id}: {ticket.subject}\n"
        f"Статус: {ticket.status.name}\n"
        f"{settings.public_base_url}/tickets/{ticket.id}"
    )
