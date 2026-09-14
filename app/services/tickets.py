"""Бизнес-правила работы с заявками.

Слой не знает об HTTP: он поднимает доменные исключения, которые
``app.core.errors`` превращает в ответы.

С milestone M10 каждое изменение заявки протоколируется целиком (DATA-08), а не
только смена статуса, и каждое порождает событие — для живого обновления
интерфейса и для очереди уведомлений.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from loguru import logger

from app.core import metrics
from app.core.clock import utcnow
from app.core.errors import NotFoundError, PermissionDeniedError, RuleViolationError
from app.db.models import Comment, Ticket
from app.domain import audit, routing
from app.domain.automation import TriggerKind
from app.domain.channels import TicketSource
from app.domain.tickets import (
    SLA_PAUSED_STATUSES,
    TERMINAL_STATUSES,
    SlaDeadlines,
    TicketStatusCode,
    allowed_transitions,
    can_transition,
    compute_sla_deadlines,
    is_overdue,
    shift_deadlines,
)
from app.domain.worktime import working_minutes_between
from app.repositories import reference as reference_repo
from app.repositories import teams as teams_repo
from app.repositories import tickets as tickets_repo
from app.repositories import users as users_repo
from app.services import automation as automation_service
from app.services import calendars as calendars_service
from app.services import events
from app.services import notifications as notify

if TYPE_CHECKING:
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.core.deps import CurrentUser
    from app.db.models import TicketHistory, User
    from app.domain.events import TicketEvent
    from app.schemas.tickets import TicketAssign, TicketCreate, TicketStatusChange, TicketUpdate

# Роли, которым можно поручить заявку. Назначить исполнителем заявителя нельзя:
# заявка ушла бы из очереди поддержки, оставаясь нерешённой.
_ASSIGNABLE_ROLES = frozenset({"admin", "agent"})


def _scope_for(user: CurrentUser) -> UUID | None:
    """Вернуть ограничение выборки по заявителю.

    Сотрудники поддержки работают со всеми заявками, остальные — только со
    своими.
    """
    return None if user.is_staff else user.id


async def _closed_status_ids(db: AsyncSession) -> list[int]:
    """Идентификаторы статусов, в которых заявка считается обработанной."""
    return await reference_repo.status_ids_for_codes(db, [str(code) for code in TERMINAL_STATUSES])


async def notify_event(
    db: AsyncSession,
    valkey: Valkey,
    ticket: Ticket,
    *,
    event: TicketEvent,
    actor_id: UUID | None,
    is_internal: bool = False,
    **data: object,
) -> None:
    """Разослать событие обоими путями: в поток SSE и в очередь уведомлений.

    Публичная: тем же путём уведомляет автотриаж (M14), когда назначает
    исполнителя, — иначе о поручении от системы сотрудник узнал бы, только
    открыв список заявок.

    Пути разные по гарантиям и потому не заменяют друг друга. SSE обновляет
    открытый экран и допускает потерю; очередь доводит письмо и webhook до
    получателя с повторами. Внутренняя заметка уходит только в поток, где есть
    фильтрация по ролям: в письме заявителю ей не место.
    """
    await events.publish(
        valkey,
        events.build(
            event,
            ticket_id=ticket.id,
            requester_id=ticket.requester_id,
            actor_id=actor_id,
            is_internal=is_internal,
            **data,
        ),
    )
    if is_internal:
        return

    await notify.publish(
        db,
        valkey,
        notify.EventContext(
            event=event,
            ticket_id=ticket.id,
            ticket_subject=ticket.subject,
            actor_id=actor_id,
            recipients=notify.collect_recipients(ticket, exclude=actor_id),
            recipient_ids=notify.collect_recipient_ids(ticket, exclude=actor_id),
            data={key: str(value) for key, value in data.items()},
        ),
    )


async def get_visible(db: AsyncSession, ticket_id: int, user: CurrentUser) -> Ticket:
    """Найти заявку с проверкой права её видеть."""
    ticket = await tickets_repo.get(db, ticket_id)
    if ticket is None or (not user.is_staff and ticket.requester_id != user.id):
        raise NotFoundError("Заявка не найдена")
    return ticket


async def search(
    db: AsyncSession,
    user: CurrentUser,
    *,
    query: str | None,
    priority_id: int | None,
    status_id: int | None,
    assignee_id: UUID | None = None,
    team_id: int | None = None,
    limit: int,
    offset: int,
) -> tuple[list[Ticket], int]:
    """Вернуть страницу доступных пользователю заявок."""
    return await tickets_repo.search(
        db,
        requester_id=_scope_for(user),
        query=query,
        priority_id=priority_id,
        status_id=status_id,
        assignee_id=assignee_id,
        team_id=team_id,
        limit=limit,
        offset=offset,
    )


async def route(db: AsyncSession, ticket: Ticket) -> UUID | None:
    """Определить команду и исполнителя новой заявки.

    Правило маршрутизации задано данными: у категории указана команда. Пустая
    категория или категория без команды оставляют заявку в общей очереди — это
    штатный исход, а не ошибка настройки.

    Внутри команды выбирается наименее загруженный сотрудник. Смысл в том, чтобы
    у заявки сразу был ответственный: нераспределённая заявка не «чужая» ни для
    кого и потому ждёт дольше всех.
    """
    if ticket.category_id is None:
        return None

    category = await reference_repo.get_category(db, ticket.category_id)
    if category is None or category.team_id is None:
        return None

    team = await teams_repo.get(db, category.team_id)
    if team is None or not team.is_active:
        return None

    ticket.team_id = team.id
    closed = await _closed_status_ids(db)
    loads = await teams_repo.agent_loads(db, team.id, closed_status_ids=closed)
    return routing.pick_assignee(loads)


async def create(
    db: AsyncSession,
    valkey: Valkey,
    payload: TicketCreate,
    user: CurrentUser,
    *,
    source: TicketSource = TicketSource.WEB,
    alert_fingerprint: str | None = None,
) -> Ticket:
    """Создать заявку от имени текущего пользователя и рассчитать сроки SLA.

    ``source`` и ``alert_fingerprint`` заполняют каналы приёма (M13): заявка
    приходит письмом, из чата или от Alertmanager. Значения по умолчанию
    соответствуют вебу — так вызов из API остаётся прежним.
    """
    if await reference_repo.get_priority(db, payload.priority_id) is None:
        raise RuleViolationError("Указан несуществующий приоритет")

    if payload.category_id is not None and (
        await reference_repo.get_category(db, payload.category_id) is None
    ):
        raise RuleViolationError("Указана несуществующая категория")

    status_new = await reference_repo.get_status_by_code(db, TicketStatusCode.NEW)
    if status_new is None:
        raise RuleViolationError("Справочник статусов не заполнен")

    now = utcnow()
    ticket = Ticket(
        subject=payload.subject,
        body=payload.body,
        requester_id=user.id,
        status_id=status_new.id,
        priority_id=payload.priority_id,
        category_id=payload.category_id,
        sla_policy_id=payload.sla_policy_id,
        source=source,
        alert_fingerprint=alert_fingerprint,
        created_at=now,
        updated_at=now,
    )

    if payload.sla_policy_id is not None:
        policy = await reference_repo.get_sla(db, payload.sla_policy_id)
        if policy is None:
            raise RuleViolationError("Указана несуществующая политика SLA")
        # Рабочий календарь политики: без него отсчёт круглосуточный, как до
        # M15. С ним заявка, поступившая в пятницу вечером, начинает
        # расходовать норматив в понедельник утром (ADR-0016).
        schedule = await calendars_service.schedule_for(db, policy.calendar_id)
        deadlines = compute_sla_deadlines(
            now, policy.first_response_mins, policy.resolution_mins, schedule
        )
        ticket.first_response_due_at = deadlines.first_response_due_at
        ticket.due_at = deadlines.resolution_due_at

    ticket.assignee_id = await route(db, ticket)

    created = await tickets_repo.add(db, ticket)
    metrics.tickets_created_total.labels(priority=str(payload.priority_id)).inc()

    changeset = uuid.uuid4()
    entries = tickets_repo.build_history(
        created.id,
        actor_id=user.id,
        action=audit.AuditAction.CREATED,
        changes=[audit.FieldChange("subject", None, created.subject)],
        changeset_id=changeset,
    )
    if created.team_id is not None:
        entries += tickets_repo.build_history(
            created.id,
            actor_id=None,
            action=audit.AuditAction.ROUTED,
            changes=[
                audit.FieldChange("team_id", None, audit.render(created.team_id)),
                audit.FieldChange("assignee_id", None, audit.render(created.assignee_id)),
            ],
            changeset_id=changeset,
        )
    await tickets_repo.record_history(db, entries)
    # Правила применяются до уведомлений: исполнитель, назначенный правилом,
    # обязан попасть в письмо о создании, иначе следом ушло бы второе письмо
    # о назначении (ADR-0017).
    await automation_service.apply_rules(db, valkey, created, TriggerKind.CREATED, now=now)
    await db.commit()

    logger.info(
        "Создана заявка #{ticket_id}",
        ticket_id=created.id,
        priority_id=payload.priority_id,
        sla_policy_id=payload.sla_policy_id,
        team_id=created.team_id,
    )
    reloaded = await tickets_repo.get(db, created.id) or created
    await notify_event(db, valkey, reloaded, event=events.TICKET_CREATED, actor_id=user.id)
    return reloaded


async def update(
    db: AsyncSession, valkey: Valkey, ticket_id: int, payload: TicketUpdate, user: CurrentUser
) -> Ticket:
    """Обновить поля заявки.

    ``exclude_unset``: не присланное поле остаётся прежним, а не обнуляется.
    Схема обновления не содержит ни заявителя, ни статуса, поэтому переписать
    их этим вызовом нельзя (SEC-11).
    """
    ticket = await get_visible(db, ticket_id, user)
    changes = payload.model_dump(exclude_unset=True)

    if "priority_id" in changes and (
        await reference_repo.get_priority(db, changes["priority_id"]) is None
    ):
        raise RuleViolationError("Указан несуществующий приоритет")

    if changes.get("category_id") is not None and (
        await reference_repo.get_category(db, changes["category_id"]) is None
    ):
        raise RuleViolationError("Указана несуществующая категория")

    # Снимок до правки: журнал должен содержать прежние значения, а после
    # setattr восстановить их уже неоткуда (DATA-08).
    before = audit.snapshot(ticket)
    for field, value in changes.items():
        setattr(ticket, field, value)

    diff = audit.diff(before, audit.snapshot(ticket))
    if not diff:
        return ticket

    ticket.updated_at = utcnow()
    await tickets_repo.record_history(
        db,
        tickets_repo.build_history(
            ticket_id, actor_id=user.id, action=audit.AuditAction.UPDATED, changes=diff
        ),
    )
    # Правила на изменение — до сохранения: их правки попадают в ту же
    # транзакцию и в то же уведомление. Изменения, сделанные самими правилами,
    # новым событием не считаются — каскада нет (ADR-0017).
    await automation_service.apply_rules(db, valkey, ticket, TriggerKind.UPDATED)
    saved = await tickets_repo.save(db, ticket)

    logger.info(
        "Заявка #{ticket_id}: изменены поля {fields}",
        ticket_id=ticket_id,
        fields=",".join(change.field for change in diff),
    )
    await notify_event(
        db,
        valkey,
        saved,
        event=events.TICKET_UPDATED,
        actor_id=user.id,
        fields=",".join(change.field for change in diff),
    )
    return saved


async def assign(
    db: AsyncSession, valkey: Valkey, ticket_id: int, payload: TicketAssign, user: CurrentUser
) -> Ticket:
    """Назначить или снять исполнителя.

    ``assignee_id = null`` возвращает заявку в очередь команды: сотрудник ушёл в
    отпуск, заявку должен подхватить другой.
    """
    ticket = await get_visible(db, ticket_id, user)

    assignee: User | None = None
    if payload.assignee_id is not None:
        assignee = await _validated_assignee(db, payload.assignee_id)

    previous = ticket.assignee_id
    if previous == payload.assignee_id:
        return ticket

    ticket.assignee_id = payload.assignee_id
    ticket.updated_at = utcnow()
    await tickets_repo.record_history(
        db,
        tickets_repo.build_history(
            ticket_id,
            actor_id=user.id,
            action=audit.AuditAction.ASSIGNED,
            changes=[
                audit.FieldChange(
                    "assignee_id",
                    audit.render(previous),
                    audit.render(assignee.id if assignee else None),
                )
            ],
        ),
    )
    saved = await tickets_repo.save(db, ticket)

    logger.info(
        "Заявка #{ticket_id}: исполнитель {assignee_id}",
        ticket_id=ticket_id,
        assignee_id=str(payload.assignee_id) if payload.assignee_id else None,
    )
    await notify_event(
        db,
        valkey,
        saved,
        event=events.TICKET_ASSIGNED,
        actor_id=user.id,
        assignee_id=str(payload.assignee_id) if payload.assignee_id else "",
    )
    return saved


async def _validated_assignee(db: AsyncSession, assignee_id: UUID) -> User:
    """Проверить, что кандидата действительно можно назначить исполнителем."""
    assignee = await users_repo.get(db, assignee_id)
    if assignee is None or not assignee.is_active:
        raise RuleViolationError("Исполнитель не найден или отключён")
    if not (await users_repo.role_names(db, assignee_id) & _ASSIGNABLE_ROLES):
        raise RuleViolationError("Исполнителем может быть только сотрудник поддержки")
    return assignee


async def _pause_or_resume(
    db: AsyncSession, ticket: Ticket, target: TicketStatusCode, now: datetime
) -> list[audit.FieldChange]:
    """Приостановить или возобновить отсчёт SLA при смене статуса (M15).

    Уход в ожидание ответа заявителя только запоминает момент: пока ждём, время
    идёт не против поддержки, и эскалация в этом статусе всё равно не
    срабатывает (ADR-0004).

    Возврат в работу сдвигает оба срока на рабочее время паузы. Без сдвига
    заявка, провисевшая в ожидании неделю, возвращалась бы уже просроченной —
    по вине заявителя.

    Возвращает изменения для журнала: срок поменяла система, и человек, который
    увидит новую дату, вправе узнать почему.
    """
    if target in SLA_PAUSED_STATUSES:
        if ticket.sla_paused_at is None:
            ticket.sla_paused_at = now
        return []

    paused_at = ticket.sla_paused_at
    ticket.sla_paused_at = None
    if paused_at is None or ticket.sla_policy_id is None:
        return []
    if ticket.first_response_due_at is None or ticket.due_at is None:
        return []

    policy = await reference_repo.get_sla(db, ticket.sla_policy_id)
    if policy is None:  # pragma: no cover — политику защищает внешний ключ
        return []

    schedule = await calendars_service.schedule_for(db, policy.calendar_id)
    if schedule is None:
        # Без календаря «рабочее время» равно календарному: пауза считается
        # целиком, как её и прожил заявитель.
        minutes = int((now - paused_at).total_seconds() // 60)
    else:
        minutes = working_minutes_between(paused_at, now, schedule)

    shifted = shift_deadlines(
        SlaDeadlines(
            first_response_due_at=ticket.first_response_due_at,
            resolution_due_at=ticket.due_at,
        ),
        minutes,
        schedule,
    )
    if shifted.resolution_due_at == ticket.due_at:
        return []

    changes = [
        audit.FieldChange(
            "first_response_due_at",
            audit.render(ticket.first_response_due_at),
            audit.render(shifted.first_response_due_at),
        ),
        audit.FieldChange(
            "due_at", audit.render(ticket.due_at), audit.render(shifted.resolution_due_at)
        ),
    ]
    ticket.first_response_due_at = shifted.first_response_due_at
    ticket.due_at = shifted.resolution_due_at

    logger.info(
        "Заявка #{ticket_id}: сроки сдвинуты на {minutes} мин после ожидания ответа",
        ticket_id=ticket.id,
        minutes=minutes,
    )
    return changes


async def change_status(
    db: AsyncSession,
    valkey: Valkey,
    ticket_id: int,
    payload: TicketStatusChange,
    user: CurrentUser,
) -> Ticket:
    """Сменить статус заявки с проверкой допустимости перехода.

    Раньше принимался любой ``status_id``: заявка попадала из «Новой» сразу в
    «Решена», минуя работу, или возвращалась из «Закрыта» в «Новая».
    """
    ticket = await get_visible(db, ticket_id, user)

    target = await reference_repo.get_status(db, payload.status_id)
    if target is None:
        raise RuleViolationError("Указан несуществующий статус")

    current = await reference_repo.get_status(db, ticket.status_id)
    if current is None:
        raise RuleViolationError("Текущий статус заявки отсутствует в справочнике")

    if current.id == target.id:
        return ticket

    try:
        current_code = TicketStatusCode(current.code)
        target_code = TicketStatusCode(target.code)
    except ValueError as exc:
        raise RuleViolationError(f"Статус '{exc.args[0]}' не описан в модели переходов") from exc

    if not can_transition(current_code, target_code):
        allowed = ", ".join(sorted(allowed_transitions(current_code)))
        raise RuleViolationError(
            f"Переход '{current_code}' → '{target_code}' недопустим. Разрешены: {allowed}"
        )

    # Просрочка фиксируется и здесь: заявка гарантированно перечитана, а сроки
    # актуальны. Фоновый контроль (`services.sla`) находит нарушения у заявок,
    # которых никто не трогает, — сценарии дополняют друг друга, и отметка
    # `*_breached_at` не даёт учесть одно нарушение дважды.
    if target_code not in SLA_PAUSED_STATUSES:
        now = utcnow()
        if is_overdue(now, ticket.first_response_due_at):
            metrics.sla_breaches_total.labels(kind="first_response").inc()
        if is_overdue(now, ticket.due_at):
            metrics.sla_breaches_total.labels(kind="resolution").inc()

    metrics.ticket_status_transitions_total.labels(
        from_status=current.code, to_status=target.code
    ).inc()
    logger.info(
        "Заявка #{ticket_id}: {old} -> {new}",
        ticket_id=ticket_id,
        old=current.code,
        new=target.code,
    )

    previous = ticket.status_id
    ticket.status_id = target.id
    ticket.updated_at = utcnow()

    # Отметка решения ставится один раз (M15): заявка, переоткрытая и решённая
    # снова, не должна улучшать показатель «среднее время решения» повторно.
    if target_code in TERMINAL_STATUSES and ticket.resolved_at is None:
        ticket.resolved_at = ticket.updated_at

    changeset = uuid.uuid4()
    entries = tickets_repo.build_history(
        ticket_id,
        actor_id=user.id,
        action=audit.AuditAction.STATUS_CHANGED,
        changes=[audit.FieldChange("status_id", audit.render(previous), audit.render(target.id))],
        changeset_id=changeset,
    )
    # Сдвиг сроков после паузы — изменение системы, а не человека: он следствие
    # перехода, а не решение того, кто его выполнил.
    entries += tickets_repo.build_history(
        ticket_id,
        actor_id=None,
        action=audit.AuditAction.UPDATED,
        changes=await _pause_or_resume(db, ticket, target_code, utcnow()),
        changeset_id=changeset,
    )
    await tickets_repo.record_history(db, entries)
    saved = await tickets_repo.save(db, ticket)
    await notify_event(
        db,
        valkey,
        saved,
        event=events.TICKET_STATUS_CHANGED,
        actor_id=user.id,
        status_id=target.id,
        status=target.code,
    )
    return saved


async def delete(db: AsyncSession, ticket_id: int, user: CurrentUser) -> None:
    """Удалить заявку."""
    ticket = await get_visible(db, ticket_id, user)
    await tickets_repo.remove(db, ticket)


async def list_comments(db: AsyncSession, ticket_id: int, user: CurrentUser) -> list[Comment]:
    """Вернуть переписку по заявке с учётом видимости внутренних заметок."""
    await get_visible(db, ticket_id, user)
    return await tickets_repo.list_comments(db, ticket_id, include_internal=user.is_staff)


async def add_comment(
    db: AsyncSession,
    valkey: Valkey,
    ticket_id: int,
    body: str,
    *,
    is_internal: bool,
    user: CurrentUser,
    source: TicketSource = TicketSource.WEB,
) -> Comment:
    """Добавить комментарий от имени текущего пользователя."""
    ticket = await get_visible(db, ticket_id, user)

    # Заявитель не может создать внутреннюю заметку: он бы записал сообщение,
    # которое затем сам же не увидит, а сотрудники приняли бы его за служебное.
    if is_internal and not user.is_staff:
        raise PermissionDeniedError("Внутренние комментарии доступны только сотрудникам")

    now = utcnow()
    comment = Comment(
        ticket_id=ticket_id,
        author_id=user.id,
        body=body,
        is_internal=is_internal,
        source=source,
        created_at=now,
    )
    db.add(comment)

    # Отметка первого ответа. Внутренняя заметка им не считается: заявитель её
    # не видит, а значит и ответа не получил. Отметка гасит срок первого ответа
    # для воркера эскалации.
    if ticket.first_responded_at is None and user.id != ticket.requester_id and not is_internal:
        ticket.first_responded_at = now

    await tickets_repo.record_history(
        db,
        tickets_repo.build_history(
            ticket_id,
            actor_id=user.id,
            action=audit.AuditAction.COMMENTED,
            changes=[audit.FieldChange("comment", None, "internal" if is_internal else "public")],
            at=now,
        ),
    )
    await db.commit()
    await db.refresh(comment)

    await notify_event(
        db,
        valkey,
        ticket,
        event=events.TICKET_COMMENT_ADDED,
        actor_id=user.id,
        is_internal=is_internal,
        comment_id=comment.id,
    )
    return comment


async def delete_comment(db: AsyncSession, comment_id: int, user: CurrentUser) -> None:
    """Удалить свой комментарий. Администратор может удалить любой."""
    comment = await tickets_repo.get_comment(db, comment_id)
    if comment is None:
        raise NotFoundError("Комментарий не найден")
    if comment.author_id != user.id and not user.is_admin:
        raise PermissionDeniedError("Можно удалять только свои комментарии")
    await db.delete(comment)
    await db.commit()


async def list_history(db: AsyncSession, ticket_id: int, user: CurrentUser) -> list[TicketHistory]:
    """Вернуть журнал изменений доступной пользователю заявки."""
    await get_visible(db, ticket_id, user)
    return await tickets_repo.list_history(db, ticket_id)
