"""Доступ к данным правил автоматизации (M15)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import and_, select
from sqlalchemy.orm import selectinload

from app.db.models import (
    AutomationAction,
    AutomationCondition,
    AutomationRule,
    AutomationRun,
    Ticket,
)

if TYPE_CHECKING:
    from collections.abc import Collection

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.domain.automation import TriggerKind

# Условия и действия нужны всегда: правило без них не правило. Связи объявлены
# с lazy="raise", поэтому загрузка явная.
_WITH_PARTS = (
    selectinload(AutomationRule.conditions),
    selectinload(AutomationRule.actions),
)


async def get(db: AsyncSession, rule_id: int) -> AutomationRule | None:
    """Найти правило вместе с условиями и действиями."""
    rows = await db.execute(
        select(AutomationRule).where(AutomationRule.id == rule_id).options(*_WITH_PARTS)
    )
    return rows.scalars().first()


async def by_name(db: AsyncSession, name: str) -> AutomationRule | None:
    """Найти правило по имени."""
    rows = await db.execute(select(AutomationRule).where(AutomationRule.name == name))
    return rows.scalars().first()


async def listing(db: AsyncSession) -> list[AutomationRule]:
    """Все правила в порядке применения."""
    rows = await db.execute(
        select(AutomationRule)
        .order_by(AutomationRule.position, AutomationRule.id)
        .options(*_WITH_PARTS)
    )
    return list(rows.scalars().all())


async def active_for(db: AsyncSession, triggers: Collection[TriggerKind]) -> list[AutomationRule]:
    """Действующие правила указанных триггеров, в порядке применения.

    Отключённые не возвращаются: отключение — это способ остановить правило,
    не теряя журнал его применений.
    """
    rows = await db.execute(
        select(AutomationRule)
        .where(AutomationRule.is_active.is_(True))
        .where(AutomationRule.trigger.in_([str(item) for item in triggers]))
        .order_by(AutomationRule.position, AutomationRule.id)
        .options(*_WITH_PARTS)
    )
    return list(rows.scalars().all())


async def add(db: AsyncSession, rule: AutomationRule) -> AutomationRule:
    """Сохранить правило."""
    db.add(rule)
    await db.flush()
    return rule


async def replace_parts(
    db: AsyncSession,
    rule: AutomationRule,
    conditions: list[AutomationCondition],
    actions: list[AutomationAction],
) -> None:
    """Заменить условия и действия целиком.

    Целиком, а не по одному: правило правят как единое целое, и частичное
    обновление оставило бы условие от прежней версии рядом с действием от новой.
    """
    rule.conditions.clear()
    rule.conditions.extend(conditions)
    rule.actions.clear()
    rule.actions.extend(actions)
    await db.flush()


async def remove(db: AsyncSession, rule: AutomationRule) -> None:
    """Удалить правило вместе с журналом применений."""
    await db.delete(rule)
    await db.flush()


async def applied_rule_ids(db: AsyncSession, ticket_id: int) -> set[int]:
    """Правила, уже применённые к заявке.

    Одним запросом на заявку, а не проверкой на каждое правило: правил
    десятки, а проход по заявке один.
    """
    rows = await db.execute(
        select(AutomationRun.rule_id).where(AutomationRun.ticket_id == ticket_id)
    )
    return set(rows.scalars().all())


async def record_run(db: AsyncSession, rule_id: int, ticket_id: int) -> None:
    """Отметить применение правила к заявке."""
    db.add(AutomationRun(rule_id=rule_id, ticket_id=ticket_id))
    await db.flush()


async def runs_for(db: AsyncSession, ticket_id: int) -> list[AutomationRun]:
    """Журнал применений по заявке, свежие первыми."""
    rows = await db.execute(
        select(AutomationRun)
        .where(AutomationRun.ticket_id == ticket_id)
        .order_by(AutomationRun.created_at.desc())
    )
    return list(rows.scalars().all())


async def candidates_for_time_rules(
    db: AsyncSession, *, excluded_status_ids: Collection[int], limit: int
) -> list[int]:
    """Номера заявок, которые стоит проверить временными правилами.

    Отбираются только незакрытые: у обработанной заявки «прошло два часа без
    ответа» не значит ничего. Полная проверка условий идёт в сервисе — здесь
    только сужение выборки, чтобы проход не читал всю историю.
    """
    rows = await db.execute(
        select(Ticket.id)
        .where(Ticket.status_id.notin_(excluded_status_ids))
        .order_by(Ticket.updated_at.asc())
        .limit(limit)
    )
    return list(rows.scalars().all())


async def unapplied_ticket_ids(
    db: AsyncSession, rule_id: int, ticket_ids: Collection[int]
) -> set[int]:
    """Из переданных заявок — те, к которым правило ещё не применялось."""
    if not ticket_ids:
        return set()
    rows = await db.execute(
        select(AutomationRun.ticket_id).where(
            and_(AutomationRun.rule_id == rule_id, AutomationRun.ticket_id.in_(ticket_ids))
        )
    )
    return set(ticket_ids) - set(rows.scalars().all())


async def recent_tickets(db: AsyncSession, limit: int) -> list[int]:
    """Последние заявки — выборка для «сухого прогона».

    Свежие, а не случайные: прогон показывают человеку, и он должен узнавать в
    нём заявки, которые видел.
    """
    rows = await db.execute(select(Ticket.id).order_by(Ticket.id.desc()).limit(limit))
    return list(rows.scalars().all())


__all__ = [
    "active_for",
    "add",
    "applied_rule_ids",
    "by_name",
    "candidates_for_time_rules",
    "get",
    "listing",
    "recent_tickets",
    "record_run",
    "remove",
    "replace_parts",
    "runs_for",
    "unapplied_ticket_ids",
]
