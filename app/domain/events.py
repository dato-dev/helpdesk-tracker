"""Типы событий заявки.

Событие — единственная точка, где сходятся три получателя: поток SSE в
браузере, очередь уведомлений и исходящие webhook. Раньше их имена были
строковыми константами в ``services.events``, и подписка webhook на событие
сверялась бы с произвольной строкой: опечатка в настройке эндпоинта означала
бы молчание вместо ошибки.
"""

from __future__ import annotations

from enum import StrEnum


class TicketEvent(StrEnum):
    """Событие жизненного цикла заявки.

    Значения попадают в тело webhook и в поле ``type`` кадра SSE, поэтому
    переименование члена — несовместимое изменение контракта.
    """

    CREATED = "ticket.created"
    UPDATED = "ticket.updated"
    STATUS_CHANGED = "ticket.status_changed"
    ASSIGNED = "ticket.assigned"
    COMMENT_ADDED = "ticket.comment_added"
    SLA_BREACHED = "ticket.sla_breached"


# События, о которых внешняя система может попросить уведомлять её по webhook.
# Совпадает с полным набором: ограничений по видимости на уровне типа события
# нет — они есть на уровне полезной нагрузки (внутренние заметки не уходят).
SUBSCRIBABLE_EVENTS = frozenset(TicketEvent)
