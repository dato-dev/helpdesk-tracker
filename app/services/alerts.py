"""Инциденты из алертов Prometheus (M13).

Логичное продолжение наблюдаемости из M8: система, которая следит за собой,
умеет заводить инциденты и по чужим алертам.

Два свойства, без которых интеграция вредна:

* **дедупликация.** Alertmanager повторяет сообщение, пока алерт активен. Без
  ключа за ночь недоступности накопились бы сотни одинаковых заявок, и разбирать
  пришлось бы не инцидент, а очередь.
* **автозакрытие.** Alertmanager сообщает и о разрешении. Заявка, которую надо
  закрывать вручную, обесценивает автоматику: дежурный всё равно проверяет
  каждую.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from app.core import metrics
from app.core.config import settings
from app.domain import alerts as domain
from app.domain.channels import TicketSource
from app.domain.tickets import TicketStatusCode
from app.repositories import reference as reference_repo
from app.repositories import tickets as tickets_repo
from app.schemas.tickets import TicketStatusChange
from app.services import intake
from app.services import tickets as tickets_service

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.db.models import Ticket, User


@dataclass(frozen=True, slots=True)
class AlertReport:
    """Итог разбора сообщения Alertmanager."""

    created: int = 0
    duplicated: int = 0
    closed: int = 0
    skipped: int = 0


async def _requester(db: AsyncSession) -> User:
    """Учётная запись, от имени которой заводятся инциденты.

    Отдельная и без пароля: у инцидента должен быть автор, но им не может быть
    живой человек — алерт приходит сам по себе, в три часа ночи.
    """
    user = await intake.ensure_user(
        db, settings.ALERT_REQUESTER_EMAIL, "Prometheus Alertmanager", create=True
    )
    if user is None:  # pragma: no cover — create=True всегда возвращает запись
        raise RuntimeError("Не удалось подготовить учётную запись для инцидентов")
    return user


async def handle(db: AsyncSession, valkey: Valkey, alerts: list[domain.Alert]) -> AlertReport:
    """Разобрать группу алертов."""
    if not alerts:
        return AlertReport()

    requester = await _requester(db)
    mapping = domain.parse_severity_mapping(settings.ALERT_SEVERITY_PRIORITIES)
    created = duplicated = closed = skipped = 0

    for alert in alerts:
        existing = await tickets_repo.get_by_fingerprint(db, alert.fingerprint)

        if alert.status is domain.AlertStatus.RESOLVED:
            if existing is None:
                # Разрешение алерта, которого мы не видели: сообщение о начале
                # потерялось или пришло до подключения интеграции.
                skipped += 1
                continue
            if await _close(db, valkey, existing, alert, requester):
                closed += 1
            else:
                skipped += 1
            continue

        if existing is not None:
            duplicated += 1
            continue

        ticket = await intake.open_ticket(
            db,
            valkey,
            requester=requester,
            subject=domain.subject(alert),
            body=domain.body(alert),
            source=TicketSource.ALERTMANAGER,
            priority_code=domain.priority_code(alert, mapping, settings.ALERT_DEFAULT_PRIORITY),
            alert_fingerprint=alert.fingerprint,
        )
        created += 1
        metrics.tickets_from_channel_total.labels(source=str(TicketSource.ALERTMANAGER)).inc()
        logger.info(
            "Заведён инцидент #{ticket_id} по алерту {name}",
            ticket_id=ticket.id,
            name=alert.name,
        )

    return AlertReport(created=created, duplicated=duplicated, closed=closed, skipped=skipped)


async def _close(
    db: AsyncSession, valkey: Valkey, ticket: Ticket, alert: domain.Alert, requester: User
) -> bool:
    """Закрыть инцидент по разрешению алерта.

    Сначала комментарий, потом смена статуса: закрытая заявка без объяснения,
    почему она закрыта, ничем не лучше открытой.
    """
    current = await reference_repo.get_status(db, ticket.status_id)
    if current is not None and current.code == TicketStatusCode.CLOSED:
        return False

    closed_status = await reference_repo.get_status_by_code(db, TicketStatusCode.CLOSED)
    if closed_status is None:  # pragma: no cover — справочник заполняет миграция
        return False

    await intake.add_reply(
        db,
        valkey,
        ticket_id=ticket.id,
        author=requester,
        body=domain.resolution_note(alert),
        source=TicketSource.ALERTMANAGER,
    )
    await tickets_service.change_status(
        db,
        valkey,
        ticket.id,
        TicketStatusChange(status_id=closed_status.id),
        await intake.actor_for(db, requester),
    )
    logger.info("Инцидент #{ticket_id} закрыт: алерт разрешён", ticket_id=ticket.id)
    return True
