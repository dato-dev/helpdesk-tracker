"""Автомаршрутизация заявок по командам.

Правило простое и объявляется данными, а не кодом: у категории есть команда,
заявка в этой категории попадает в её очередь. Дальше внутри команды
выбирается исполнитель — тот, у кого меньше открытых заявок.

Выбор исполнителя вынесен сюда чистой функцией: «кому назначить» — правило
предметной области, и проверять его перебором вариантов надо без базы.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from uuid import UUID


@dataclass(frozen=True, slots=True)
class AgentLoad:
    """Текущая загрузка сотрудника: сколько заявок в работе."""

    user_id: UUID
    open_tickets: int


def pick_assignee(candidates: Iterable[AgentLoad]) -> UUID | None:
    """Выбрать исполнителя с наименьшей загрузкой.

    ``None`` означает «оставить в общей очереди команды»: пустая команда — это
    не ошибка, заявку возьмёт первый освободившийся вручную.

    При равной загрузке побеждает меньший идентификатор. Произвольный выбор
    выглядел бы честнее, но делает поведение невоспроизводимым: один и тот же
    набор данных давал бы в тесте разный результат.
    """
    ranked = sorted(candidates, key=lambda item: (item.open_tickets, item.user_id.bytes))
    return ranked[0].user_id if ranked else None
