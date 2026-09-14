"""Воркер правил автоматизации по времени (M15).

Расписание и ничего больше: сами правила живут в ``services.automation``.

Отдельный цикл рядом с контролем SLA и по той же причине: заявку, к которой
никто не притрагивается, событие не догонит. «Нет ответа сутки» и «висит в
новых полчаса» — состояния, которые видит только фоновый проход.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.services import automation as service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey


async def run_once(db: AsyncSession, valkey: Valkey, *, batch_size: int) -> int:
    """Выполнить один проход по правилам, срабатывающим от времени."""
    return await service.run_time_rules(db, valkey, limit=batch_size)
