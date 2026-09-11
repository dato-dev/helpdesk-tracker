"""Фоновый контроль сроков SLA и эскалация.

Смена статуса фиксирует просрочку заявки, к которой кто-то прикоснулся. Но
именно забытые заявки нарушают сроки чаще всего: никто не меняет им статус, и
без отдельного прохода нарушение обнаруживается только тогда, когда заявитель
приходит спрашивать сам.

Проход идемпотентен: отметки ``first_response_breached_at`` и
``resolution_breached_at`` не дают учесть одно нарушение дважды, сколько бы раз
воркер ни выполнился и сколько бы реплик его ни работало.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from loguru import logger

from app.core import metrics
from app.core.clock import utcnow
from app.domain import audit
from app.domain.tickets import (
    SLA_PAUSED_STATUSES,
    TERMINAL_STATUSES,
    SlaBreachKind,
    TicketStatusCode,
    needs_escalation,
)
from app.repositories import reference as reference_repo
from app.repositories import teams as teams_repo
from app.repositories import tickets as tickets_repo
from app.services import events
from app.services import notifications as notify

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import Ticket

# Сколько заявок разбирать за один проход. Ограничение защищает от ситуации,
# когда воркер простоял сутки: без него первый же проход после восстановления
# попытался бы разослать тысячи писем одной пачкой.
DEFAULT_BATCH = 200


async def _excluded_status_ids(db: AsyncSession) -> list[int]:
    """Статусы, при которых нарушение срока не эскалируется.

    Терминальные — заявка уже обработана; приостановленные — ждём ответа
    заявителя, и время идёт не против поддержки.
    """
    codes = [str(code) for code in TERMINAL_STATUSES | SLA_PAUSED_STATUSES]
    return await reference_repo.status_ids_for_codes(db, codes)


async def _recipients(db: AsyncSession, ticket: Ticket) -> tuple[str, ...]:
    """Кому сообщать о нарушении срока.

    Эскалация адресована поддержке, а не заявителю: письмо «мы нарушили срок»
    не приближает решение, зато сообщает наружу внутренние нормативы. Если
    исполнителя нет, письмо уходит всей команде — заявка не должна остаться без
    адресата именно потому, что её никто не взял.
    """
    if ticket.assignee is not None and ticket.assignee.is_active:
        return (ticket.assignee.email,)
    if ticket.team_id is None:
        return ()
    return tuple(
        member.user.email
        for member in await teams_repo.members(db, ticket.team_id)
        if member.user.is_active
    )


def _recipient_ids(ticket: Ticket) -> tuple[UUID, ...]:
    """Кого уведомлять в мессенджере о нарушении срока.

    Только исполнитель: рассылать эскалацию всей команде в чат — верный способ
    добиться, чтобы её перестали читать. Почтой она уходит шире.
    """
    if ticket.assignee_id is None:
        return ()
    return (ticket.assignee_id,)


def _detect(ticket: Ticket, status: TicketStatusCode, now: datetime) -> list[SlaBreachKind]:
    """Определить, какие сроки заявки нарушены и ещё не зафиксированы."""
    breaches: list[SlaBreachKind] = []
    if needs_escalation(
        now=now,
        status=status,
        due_at=ticket.first_response_due_at,
        breached_at=ticket.first_response_breached_at,
        satisfied_at=ticket.first_responded_at,
    ):
        breaches.append(SlaBreachKind.FIRST_RESPONSE)
    if needs_escalation(
        now=now,
        status=status,
        due_at=ticket.due_at,
        breached_at=ticket.resolution_breached_at,
    ):
        breaches.append(SlaBreachKind.RESOLUTION)
    return breaches


async def escalate_overdue(db: AsyncSession, valkey: Valkey, *, limit: int = DEFAULT_BATCH) -> int:
    """Найти заявки с нарушенными сроками, зафиксировать нарушение и оповестить.

    Возвращает число эскалированных заявок — по нему воркер понимает, стоит ли
    сразу идти на следующий проход или можно подождать.
    """
    now = utcnow()
    candidates = await tickets_repo.list_pending_escalation(
        db, now=now, excluded_status_ids=await _excluded_status_ids(db), limit=limit
    )

    escalated = 0
    for ticket in candidates:
        try:
            status = TicketStatusCode(ticket.status.code)
        except ValueError:
            # Статус, которого нет в модели переходов: заведён вручную в обход
            # приложения. Эскалировать по нему нельзя — неизвестно, считается ли
            # заявка обработанной.
            logger.warning(
                "Заявка #{ticket_id}: статус {code} не описан в модели переходов",
                ticket_id=ticket.id,
                code=ticket.status.code,
            )
            continue

        breaches = _detect(ticket, status, now)
        if not breaches:
            continue

        changes = []
        for kind in breaches:
            if kind is SlaBreachKind.FIRST_RESPONSE:
                ticket.first_response_breached_at = now
            else:
                ticket.resolution_breached_at = now
            changes.append(audit.FieldChange(f"sla_{kind}", None, audit.render(now)))
            metrics.sla_breaches_total.labels(kind=str(kind)).inc()
            metrics.sla_escalations_total.labels(kind=str(kind)).inc()

        # actor_id=None: у эскалации нет человека-автора, её выполнила система.
        await tickets_repo.record_history(
            db,
            tickets_repo.build_history(
                ticket.id,
                actor_id=None,
                action=audit.AuditAction.SLA_BREACHED,
                changes=changes,
                at=now,
            ),
        )
        await db.commit()

        kinds = ",".join(str(kind) for kind in breaches)
        logger.warning(
            "Заявка #{ticket_id}: нарушен срок ({kinds})", ticket_id=ticket.id, kinds=kinds
        )

        await events.publish(
            valkey,
            events.build(
                events.TICKET_SLA_BREACHED,
                ticket_id=ticket.id,
                requester_id=ticket.requester_id,
                actor_id=None,
                kinds=kinds,
            ),
        )
        await notify.publish(
            db,
            valkey,
            notify.EventContext(
                event=events.TICKET_SLA_BREACHED,
                ticket_id=ticket.id,
                ticket_subject=ticket.subject,
                actor_id=None,
                recipients=await _recipients(db, ticket),
                recipient_ids=_recipient_ids(ticket),
                data={"kinds": kinds, "assignee_id": str(ticket.assignee_id or "")},
            ),
        )
        escalated += 1

    return escalated
