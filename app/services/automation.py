"""Правила автоматизации: применение, предпросмотр, справочник (M15).

Обоснование — [ADR-0017](../../docs/adr/0017-automation-rules.md). Три вещи,
которые держат этот модуль:

**Каскада нет.** Правила выполняются один проход по событию, которое произвёл
человек или внешний канал; изменения, сделанные самими правилами, новым
событием не считаются. Цикл невозможен структурно, а не потому, что счётчик
досчитал до трёх.

**Правило применяется к заявке не более одного раза.** Это и ограничение, и
ответ на вопрос «почему у заявки такой приоритет»: `automation_runs` хранит
след, а уникальный индекс не даёт повторить.

**Снимок один на всех.** Условия проверяет чистая функция над словарём, и
предпросмотр собирает такой же словарь по исторической заявке. Отдельная
реализация прогона врала бы ровно на границах условий.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from loguru import logger
from sqlalchemy.exc import IntegrityError

from app.core import metrics
from app.core.clock import utcnow
from app.core.errors import ConflictError, NotFoundError, RuleViolationError
from app.db.models import AutomationAction, AutomationCondition, AutomationRule
from app.domain import audit
from app.domain.automation import (
    TIME_TRIGGERS,
    Action,
    ActionKind,
    Condition,
    ConditionField,
    NotifyTarget,
    Operator,
    TriggerKind,
    matches,
    supported_operators,
)
from app.domain.tickets import TERMINAL_STATUSES
from app.repositories import automation as repo
from app.repositories import reference as reference_repo
from app.repositories import teams as teams_repo
from app.repositories import tickets as tickets_repo
from app.repositories import users as users_repo
from app.services import events
from app.services import notifications as notify

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import Ticket
    from app.schemas.automation import RuleIn

# Сколько заявок проверять за один проход воркера и сколько показывать в
# «сухом прогоне». Оба предела существуют по одной причине: проход не должен
# превращаться в чтение всей истории.
TIME_BATCH = 200
PREVIEW_SAMPLE = 200


@dataclass(frozen=True, slots=True)
class Applied:
    """Что правило сделало с заявкой."""

    rule_id: int
    rule_name: str
    changes: list[audit.FieldChange] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PreviewMatch:
    """Заявка, попавшая под правило при «сухом прогоне»."""

    ticket_id: int
    subject: str
    # Что изменилось бы. Пустой список означает, что заявка уже в нужном
    # состоянии: правило совпало, но менять нечего.
    changes: list[audit.FieldChange] = field(default_factory=list)


def _conditions(rule: AutomationRule) -> list[Condition]:
    """Перевести строки условий в доменные объекты."""
    return [
        Condition(field=item.field, operator=item.operator, value=item.value)
        for item in rule.conditions
    ]


def _actions(rule: AutomationRule) -> list[Action]:
    """Перевести строки действий в доменные объекты."""
    return [Action(kind=item.kind, value=item.value) for item in rule.actions]


async def snapshot(db: AsyncSession, ticket: Ticket, now: datetime) -> dict[str, Any]:
    """Собрать снимок заявки для проверки условий.

    Вычисляемые поля («минут без ответа») считаются здесь: доменная функция
    получает готовые значения и не знает ни о базе, ни о текущем времени.

    ``minutes_without_reply`` отсчитывается от последнего ответа поддержки, а
    если его не было — от создания заявки: заявка, на которую никто не ответил
    ни разу, ждёт дольше всех, и правило обязано это видеть.
    """
    status = await reference_repo.get_status(db, ticket.status_id)
    replied_at = ticket.first_responded_at or ticket.created_at

    return {
        str(ConditionField.STATUS): status.code if status else None,
        str(ConditionField.PRIORITY_ID): ticket.priority_id,
        str(ConditionField.CATEGORY_ID): ticket.category_id,
        str(ConditionField.TEAM_ID): ticket.team_id,
        str(ConditionField.ASSIGNEE_ID): str(ticket.assignee_id) if ticket.assignee_id else None,
        str(ConditionField.SOURCE): str(ticket.source),
        str(ConditionField.SUBJECT): ticket.subject,
        str(ConditionField.MINUTES_SINCE_CREATED): _minutes(now - ticket.created_at),
        str(ConditionField.MINUTES_SINCE_UPDATED): _minutes(now - ticket.updated_at),
        str(ConditionField.MINUTES_WITHOUT_REPLY): _minutes(now - replied_at),
    }


def _minutes(value: Any) -> int:
    """Перевести промежуток в целые минуты."""
    return int(value.total_seconds() // 60)


def _plan(ticket: Ticket, actions: list[Action]) -> list[audit.FieldChange]:
    """Посчитать, что действия изменили бы в заявке, ничего не меняя.

    Отдельно от применения, потому что этим же занят предпросмотр. Действие,
    не меняющее значения, в список не попадает: запись «приоритет 2 → 2» в
    журнале только мешает.
    """
    changes: list[audit.FieldChange] = []
    for item in actions:
        field_name = _FIELD_BY_ACTION.get(item.kind)
        if field_name is None:
            # `notify` ничего в заявке не меняет — он уходит в очередь.
            continue
        current = getattr(ticket, field_name)
        new_value = item.value or None
        if str(current or "") == str(new_value or ""):
            continue
        changes.append(
            audit.FieldChange(field_name, audit.render(current), audit.render(new_value))
        )
    return changes


_FIELD_BY_ACTION: dict[ActionKind, str] = {
    ActionKind.SET_PRIORITY: "priority_id",
    ActionKind.SET_CATEGORY: "category_id",
    ActionKind.SET_TEAM: "team_id",
    ActionKind.ASSIGN: "assignee_id",
}


def _cast(field_name: str, value: str) -> Any:
    """Привести значение действия к типу колонки.

    Значения хранятся строками — в одном столбце и номер приоритета, и
    идентификатор исполнителя. Приведение здесь, а не в модели: колонка знает
    свой тип, а строка условия — нет.
    """
    if value == "":
        return None
    if field_name == "assignee_id":
        return uuid.UUID(value)
    return int(value)


async def _notify_target(
    db: AsyncSession, valkey: Valkey, ticket: Ticket, target: str, rule_name: str
) -> None:
    """Поставить уведомление о срабатывании правила.

    Адресат — только исполнитель или команда: свободный адрес в правиле был бы
    способом вынести переписку наружу, а проверять его было бы некому.
    """
    recipients: tuple[str, ...] = ()
    recipient_ids: tuple[uuid.UUID, ...] = ()

    if target == NotifyTarget.ASSIGNEE and ticket.assignee_id is not None:
        assignee = await users_repo.get(db, ticket.assignee_id)
        if assignee is not None and assignee.is_active:
            recipients = (assignee.email,)
            recipient_ids = (assignee.id,)
    elif target == NotifyTarget.TEAM and ticket.team_id is not None:
        members = await teams_repo.members(db, ticket.team_id)
        recipients = tuple(item.user.email for item in members if item.user.is_active)

    if not recipients:
        # Некому: заявка без исполнителя или без команды. Это не ошибка
        # правила — просто адресата нет, и уведомление не ставится.
        return

    await notify.publish(
        db,
        valkey,
        notify.EventContext(
            event=events.TICKET_UPDATED,
            ticket_id=ticket.id,
            ticket_subject=ticket.subject,
            # Автор — система: правило не человек, и письмо не должно выглядеть
            # как чьё-то действие.
            actor_id=None,
            recipients=recipients,
            recipient_ids=recipient_ids,
            data={"rule": rule_name},
        ),
    )


async def apply_rules(
    db: AsyncSession,
    valkey: Valkey,
    ticket: Ticket,
    trigger: TriggerKind,
    *,
    now: datetime | None = None,
) -> list[Applied]:
    """Применить к заявке правила заданного триггера.

    Один проход: изменения, сделанные здесь, новых правил не запускают. Уже
    применённые к этой заявке правила пропускаются.

    Ничего не коммитит: изменения заявки и след применения обязаны попасть в ту
    же транзакцию, что и само событие, — иначе правило сработало бы по заявке,
    которой в базе не оказалось.
    """
    rules = await repo.active_for(db, [trigger])
    if not rules:
        return []

    moment = now or utcnow()
    already = await repo.applied_rule_ids(db, ticket.id)
    state = await snapshot(db, ticket, moment)

    applied: list[Applied] = []
    for rule in rules:
        if rule.id in already or not matches(state, _conditions(rule)):
            continue

        actions = _actions(rule)
        changes = _plan(ticket, actions)
        for change in changes:
            setattr(ticket, change.field, _cast(change.field, change.new_value or ""))

        for item in actions:
            if item.kind is ActionKind.NOTIFY:
                await _notify_target(db, valkey, ticket, item.value, rule.name)

        try:
            await repo.record_run(db, rule.id, ticket.id)
        except IntegrityError:
            # Тот же проход в другой реплике опередил нас. Уникальный индекс —
            # последний рубеж, и отказ здесь означает «уже применено».
            await db.rollback()
            continue

        metrics.automation_runs_total.labels(trigger=str(trigger)).inc()
        applied.append(Applied(rule_id=rule.id, rule_name=rule.name, changes=changes))
        logger.info(
            "Заявка #{ticket_id}: сработало правило «{rule}»",
            ticket_id=ticket.id,
            rule=rule.name,
        )

    if applied:
        entries = tickets_repo.build_history(
            ticket.id,
            # actor_id=None: изменение внесло правило, а не человек. Агент
            # обязан это различать, иначе пойдёт искать коллегу.
            actor_id=None,
            action=audit.AuditAction.AUTOMATED,
            changes=[change for item in applied for change in item.changes],
            changeset_id=uuid.uuid4(),
            at=moment,
        )
        await tickets_repo.record_history(db, entries)

    return applied


async def run_time_rules(db: AsyncSession, valkey: Valkey, *, limit: int = TIME_BATCH) -> int:
    """Проход по правилам, срабатывающим от времени.

    Заявку, к которой никто не притрагивается, событие не догонит — её видит
    только фоновый проход, как и нарушение срока SLA (ADR-0004).

    Возвращает число заявок, к которым что-то применилось.
    """
    rules = await repo.active_for(db, TIME_TRIGGERS)
    if not rules:
        return 0

    closed = await reference_repo.status_ids_for_codes(
        db, [str(code) for code in TERMINAL_STATUSES]
    )
    candidates = await repo.candidates_for_time_rules(db, excluded_status_ids=closed, limit=limit)

    touched = 0
    for ticket_id in candidates:
        ticket = await tickets_repo.get(db, ticket_id)
        if ticket is None:  # pragma: no cover — заявку удалили между запросами
            continue

        applied: list[Applied] = []
        for trigger in sorted(TIME_TRIGGERS):
            applied += await apply_rules(db, valkey, ticket, trigger)

        if applied:
            await db.commit()
            touched += 1

    return touched


# --- Справочник правил ---------------------------------------------------------- #


def _validated(payload: RuleIn) -> None:
    """Проверить правило до сохранения.

    Оператор, не подходящий полю, и действие без значения отвергаются здесь:
    правило, сохранённое с «приоритет содержит 3», не сработает никогда, и
    понять почему будет негде.
    """
    for item in payload.conditions:
        allowed = supported_operators(item.field)
        if item.operator not in allowed:
            names = ", ".join(sorted(str(value) for value in allowed))
            raise RuleViolationError(
                f"Оператор «{item.operator}» не подходит полю «{item.field}». Допустимы: {names}"
            )
        empty_check = item.operator in {Operator.IS_EMPTY, Operator.IS_NOT_EMPTY}
        if not empty_check and item.value == "":
            raise RuleViolationError(f"У условия по полю «{item.field}» не задано значение")

    if not payload.actions:
        raise RuleViolationError("У правила должно быть хотя бы одно действие")

    for action in payload.actions:
        if action.kind is ActionKind.NOTIFY:
            if action.value not in {str(value) for value in NotifyTarget}:
                raise RuleViolationError("Уведомить можно исполнителя или команду")
        elif action.value == "":
            raise RuleViolationError(f"У действия «{action.kind}» не задано значение")

    if payload.trigger in TIME_TRIGGERS and not _has_time_condition(payload):
        # Правило по времени без условия на время сработало бы сразу на всех
        # незакрытых заявках — обычно это не то, что имел в виду человек.
        raise RuleViolationError("Правило по времени должно содержать условие на прошедшее время")


_TIME_FIELDS = frozenset(
    {
        ConditionField.MINUTES_SINCE_CREATED,
        ConditionField.MINUTES_SINCE_UPDATED,
        ConditionField.MINUTES_WITHOUT_REPLY,
    }
)


def _has_time_condition(payload: RuleIn) -> bool:
    """Есть ли у правила условие на прошедшее время."""
    return any(item.field in _TIME_FIELDS for item in payload.conditions)


def _parts(payload: RuleIn) -> tuple[list[AutomationCondition], list[AutomationAction]]:
    """Развернуть условия и действия в строки таблиц."""
    conditions = [
        AutomationCondition(field=item.field, operator=item.operator, value=item.value)
        for item in payload.conditions
    ]
    actions = [AutomationAction(kind=item.kind, value=item.value) for item in payload.actions]
    return conditions, actions


async def listing(db: AsyncSession) -> list[AutomationRule]:
    """Все правила в порядке применения."""
    return await repo.listing(db)


async def get(db: AsyncSession, rule_id: int) -> AutomationRule:
    """Найти правило или сообщить, что его нет."""
    rule = await repo.get(db, rule_id)
    if rule is None:
        raise NotFoundError("Правило не найдено")
    return rule


async def create(db: AsyncSession, payload: RuleIn) -> AutomationRule:
    """Завести правило."""
    _validated(payload)
    if await repo.by_name(db, payload.name) is not None:
        raise ConflictError("Правило с таким названием уже есть")

    conditions, actions = _parts(payload)
    rule = AutomationRule(
        name=payload.name,
        trigger=payload.trigger,
        is_active=payload.is_active,
        position=payload.position,
    )
    rule.conditions.extend(conditions)
    rule.actions.extend(actions)
    await repo.add(db, rule)
    await db.commit()

    logger.info("Заведено правило автоматизации «{name}»", name=rule.name)
    return await get(db, rule.id)


async def update(db: AsyncSession, rule_id: int, payload: RuleIn) -> AutomationRule:
    """Изменить правило целиком.

    Журнал применений при этом не очищается: правило, применённое к заявке
    прежней редакцией, повторно к ней не применится. Иначе правка правила
    означала бы новый проход по всему архиву.
    """
    _validated(payload)
    rule = await get(db, rule_id)

    existing = await repo.by_name(db, payload.name)
    if existing is not None and existing.id != rule_id:
        raise ConflictError("Правило с таким названием уже есть")

    rule.name = payload.name
    rule.trigger = payload.trigger
    rule.is_active = payload.is_active
    rule.position = payload.position
    conditions, actions = _parts(payload)
    await repo.replace_parts(db, rule, conditions, actions)
    await db.commit()
    return await get(db, rule_id)


async def delete(db: AsyncSession, rule_id: int) -> None:
    """Удалить правило вместе с его журналом."""
    rule = await get(db, rule_id)
    await repo.remove(db, rule)
    await db.commit()


async def preview(
    db: AsyncSession, payload: RuleIn, *, sample: int = PREVIEW_SAMPLE
) -> list[PreviewMatch]:
    """«Сухой прогон»: показать, к каким заявкам правило подошло бы.

    Ничего не меняет и следов не оставляет. Считает тем же кодом, что и
    применение: снимок собирается той же функцией, условия проверяет та же —
    иначе прогон врал бы ровно на границах, ради которых его и смотрят.

    Правило проверяется до прогона: гонять по архиву заведомо нерабочее
    правило значит показывать пустой результат вместо объяснения.
    """
    _validated(payload)

    conditions = [
        Condition(field=item.field, operator=item.operator, value=item.value)
        for item in payload.conditions
    ]
    actions = [Action(kind=item.kind, value=item.value) for item in payload.actions]

    now = utcnow()
    found: list[PreviewMatch] = []
    for ticket_id in await repo.recent_tickets(db, sample):
        ticket = await tickets_repo.get(db, ticket_id)
        if ticket is None:  # pragma: no cover — заявку удалили между запросами
            continue
        if not matches(await snapshot(db, ticket, now), conditions):
            continue
        found.append(
            PreviewMatch(
                ticket_id=ticket.id, subject=ticket.subject, changes=_plan(ticket, actions)
            )
        )

    return found


async def history(db: AsyncSession, ticket_id: int) -> list[tuple[str, datetime]]:
    """Какие правила применялись к заявке и когда."""
    rules = {item.id: item.name for item in await repo.listing(db)}
    return [
        (rules.get(run.rule_id, f"#{run.rule_id}"), run.created_at)
        for run in await repo.runs_for(db, ticket_id)
    ]


__all__ = [
    "PREVIEW_SAMPLE",
    "TIME_BATCH",
    "Applied",
    "PreviewMatch",
    "apply_rules",
    "create",
    "delete",
    "get",
    "history",
    "listing",
    "preview",
    "run_time_rules",
    "snapshot",
    "update",
]
