"""Приём заявок из внешних каналов (M13).

Общая часть для почты, чата и Alertmanager: превратить сообщение снаружи в
заявку или комментарий. Сами каналы отличаются только тем, как опознать
отправителя и где взять текст, — а правила заведения заявки, расчёт сроков SLA,
маршрутизация и журнал одни и те же и живут в ``services.tickets``.

Учётная запись отправителя, которого мы не знаем, заводится без пароля: это
заявитель, а не сотрудник, и локального пароля у него быть не должно —
вход остаётся за порталом и внешними источниками личности.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from app.core.deps import ROLE_USER, STAFF_ROLES, CurrentUser
from app.core.errors import NotFoundError, RuleViolationError
from app.db.models import User, UserRole
from app.domain.identity import normalize_email
from app.repositories import reference as reference_repo
from app.repositories import tickets as tickets_repo
from app.repositories import users as users_repo
from app.schemas.tickets import TicketCreate
from app.services import tickets as tickets_service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import Comment, Ticket
    from app.domain.channels import TicketSource

# Тема заявки не короче пяти символов — так требует схема. Письмо без темы и
# сообщение из чата вполне могут её не иметь.
MIN_SUBJECT = 5
FALLBACK_SUBJECT = "Обращение без темы"

# Тело тоже не короче пяти символов. Пустое сообщение — не повод отказать: сам
# факт обращения важнее, а подробности спросит сотрудник.
FALLBACK_BODY = "Текст обращения не распознан."


async def actor_for(db: AsyncSession, user: User) -> CurrentUser:
    """Собрать актора для действия без HTTP-сессии.

    Поля сессии остаются пустыми намеренно: они нужны выходу из системы и отзыву
    токена, а канал приёма ни того, ни другого не делает. Роли настоящие — от
    них зависит и видимость чужих заявок, и право оставить внутреннюю заметку.
    """
    roles = await users_repo.role_names(db, user.id)
    return CurrentUser(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        roles=frozenset(roles),
        session_id="",
        token_id="",  # nosec B106 — идентификатор токена, а не пароль: сессии здесь нет
        token_expires_at=0.0,
    )


async def ensure_user(
    db: AsyncSession, email: str, full_name: str | None, *, create: bool, role: str = ROLE_USER
) -> User | None:
    """Найти отправителя по адресу, при необходимости заведя запись.

    ``None`` означает «неизвестен, и заводить запрещено»: обращение
    отбрасывается вызывающим, а не превращается в заявку без автора.

    ``role`` по умолчанию ``user``: отправитель письма — заявитель. Служебные
    записи интеграций заводятся с ролью сотрудника, иначе они не видят заявок,
    к которым им нужно добавить комментарий.
    """
    address = normalize_email(email)
    found = await users_repo.get_by_email(db, address)
    if found is not None:
        return found if found.is_active else None
    if not create:
        return None

    user = User(
        email=address,
        full_name=(full_name or address.partition("@")[0])[:255],
        # Пароля нет: это заявитель, опознанный каналом, а не входом в систему.
        password_hash=None,
    )
    db.add(user)
    await db.flush()

    assigned = await users_repo.get_role_by_name(db, role)
    if assigned is not None:
        db.add(UserRole(user_id=user.id, role_id=assigned.id))
    await db.flush()

    logger.info("Канал приёма: заведена учётная запись {user_id}", user_id=str(user.id))
    return user


async def priority_id(db: AsyncSession, code: str) -> int:
    """Перевести код приоритета в идентификатор.

    Каналы настраиваются кодами (``low``, ``high``): идентификатор зависит от
    порядка строк справочника и на разных стендах отличается.
    """
    priorities = await reference_repo.list_priorities(db)
    for priority in priorities:
        if priority.code == code:
            return priority.id
    if not priorities:
        raise RuleViolationError("Справочник приоритетов не заполнен")
    # Настройка указывает на несуществующий код — берём наименьший вес, но
    # сообщаем: молча подставленный приоритет никто не заметит.
    logger.warning("Приоритет {code} не найден в справочнике", code=code)
    return min(priorities, key=lambda item: item.weight).id


def _clean(value: str | None, minimum: int, fallback: str) -> str:
    """Привести текст к требованиям схемы."""
    text = (value or "").strip()
    return text if len(text) >= minimum else fallback


async def open_ticket(
    db: AsyncSession,
    valkey: Valkey,
    *,
    requester: User,
    subject: str | None,
    body: str | None,
    source: TicketSource,
    priority_code: str,
    alert_fingerprint: str | None = None,
) -> Ticket:
    """Завести заявку от имени отправителя."""
    payload = TicketCreate(
        subject=_clean(subject, MIN_SUBJECT, FALLBACK_SUBJECT)[:200],
        body=_clean(body, MIN_SUBJECT, FALLBACK_BODY),
        priority_id=await priority_id(db, priority_code),
    )
    return await tickets_service.create(
        db,
        valkey,
        payload,
        await actor_for(db, requester),
        source=source,
        alert_fingerprint=alert_fingerprint,
    )


async def add_reply(
    db: AsyncSession,
    valkey: Valkey,
    *,
    ticket_id: int,
    author: User,
    body: str | None,
    source: TicketSource,
) -> Comment:
    """Добавить ответ к существующей заявке.

    Внутренней заметкой ответ из канала не становится никогда, даже от
    сотрудника: он писал заявителю, а не коллегам, и скрывать его от адресата
    означало бы потерять переписку.
    """
    return await tickets_service.add_comment(
        db,
        valkey,
        ticket_id,
        _clean(body, 1, FALLBACK_BODY),
        is_internal=False,
        user=await actor_for(db, author),
        source=source,
    )


async def visible_ticket(db: AsyncSession, ticket_id: int, user: User) -> Ticket:
    """Найти заявку, доступную этому пользователю.

    Правила видимости те же, что и в API: канал не должен становиться обходным
    путём к чужой переписке.
    """
    ticket = await tickets_repo.get(db, ticket_id)
    if ticket is None:
        raise NotFoundError("Заявка не найдена")

    roles = await users_repo.role_names(db, user.id)
    if not (roles & STAFF_ROLES) and ticket.requester_id != user.id:
        raise NotFoundError("Заявка не найдена")
    return ticket
