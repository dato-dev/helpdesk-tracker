"""Воркер контроля сроков SLA.

Расписание и ничего больше: правило «что считать нарушением» живёт в
``domain.tickets``, разбор пачки — в ``services.sla``. Такое разделение позволяет
проверить эскалацию, не запуская воркер.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.services import sla as service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey


async def escalate(db: AsyncSession, valkey: Valkey, *, batch_size: int) -> int:
    """Выполнить один проход по просроченным заявкам."""
    return await service.escalate_overdue(db, valkey, limit=batch_size)
