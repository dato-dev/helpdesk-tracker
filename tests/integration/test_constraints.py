"""Ограничения целостности, которые SQLite не проверяет.

Быстрые тесты идут на SQLite: он не применяет ON DELETE, игнорирует часть
CHECK-ограничений и хранит время без зоны. Поэтому правила из DATA-04, DATA-07 и
DATA-09 проверяются только здесь, на настоящем PostgreSQL.
"""

from __future__ import annotations

from datetime import UTC, date, time
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.db.models import (
    Attachment,
    BusinessCalendar,
    CalendarHoliday,
    CalendarWorkday,
    ChannelLink,
    Comment,
    Notification,
    SLAPolicy,
    Ticket,
    TicketHistory,
    TrackerOperation,
)
from app.domain.channels import ChannelKind
from app.domain.notifications import NotificationChannel, NotificationStatus
from app.domain.trackers import OperationKind
from tests import factories

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration


# --- Правила удаления (DATA-07) -------------------------------------------- #


async def test_requester_deletion_is_restricted(pg_session: AsyncSession) -> None:
    """Пользователя с заявками удалить нельзя: у заявки должен остаться автор.

    Поэтому учётные записи отключаются флагом is_active, а не удаляются.
    """
    user = await factories.create_user(pg_session)
    await factories.create_ticket(pg_session, requester_id=user.id)
    await pg_session.flush()

    with pytest.raises(IntegrityError):
        await pg_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": str(user.id)})


async def test_assignee_deletion_releases_ticket(pg_session: AsyncSession) -> None:
    """Удаление исполнителя возвращает заявку в общую очередь, а не удаляет её."""
    requester = await factories.create_user(pg_session)
    agent = await factories.create_user(pg_session)
    ticket = await factories.create_ticket(
        pg_session, requester_id=requester.id, assignee_id=agent.id
    )
    await pg_session.flush()

    await pg_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": str(agent.id)})
    await pg_session.flush()
    await pg_session.refresh(ticket)

    assert ticket.assignee_id is None


async def test_ticket_deletion_cascades_to_comments(pg_session: AsyncSession) -> None:
    """Удаление заявки уносит переписку и журнал: они без неё бессмысленны."""
    user = await factories.create_user(pg_session)
    ticket = await factories.create_ticket(pg_session, requester_id=user.id)
    await factories.create_comment(pg_session, ticket_id=ticket.id, author_id=user.id)
    pg_session.add(
        TicketHistory(ticket_id=ticket.id, actor_id=user.id, field="status_id", new_value="2")
    )
    await pg_session.flush()

    await pg_session.execute(text("DELETE FROM tickets WHERE id = :id"), {"id": ticket.id})
    await pg_session.flush()

    assert (await pg_session.execute(select(Comment))).scalars().all() == []
    assert (await pg_session.execute(select(TicketHistory))).scalars().all() == []


async def test_history_survives_actor_removal(pg_session: AsyncSession) -> None:
    """Журнал переживает удаление учётной записи, теряя лишь ссылку на автора."""
    requester = await factories.create_user(pg_session)
    actor = await factories.create_user(pg_session)
    ticket = await factories.create_ticket(pg_session, requester_id=requester.id)
    entry = TicketHistory(ticket_id=ticket.id, actor_id=actor.id, field="status_id", new_value="2")
    pg_session.add(entry)
    await pg_session.flush()

    await pg_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": str(actor.id)})
    await pg_session.flush()
    await pg_session.refresh(entry)

    assert entry.actor_id is None
    assert entry.field == "status_id"


async def test_used_status_cannot_be_deleted(pg_session: AsyncSession) -> None:
    """Статус, на который ссылаются заявки, удалить нельзя.

    Иначе заявка осталась бы в несуществующем состоянии.
    """
    user = await factories.create_user(pg_session)
    ticket = await factories.create_ticket(pg_session, requester_id=user.id)
    await pg_session.flush()

    with pytest.raises(IntegrityError):
        await pg_session.execute(
            text("DELETE FROM ticket_statuses WHERE id = :id"), {"id": ticket.status_id}
        )


# --- CHECK-ограничения (DATA-09) ------------------------------------------- #


async def test_sla_resolution_cannot_precede_response(pg_session: AsyncSession) -> None:
    """Политика, требующая решить раньше, чем ответить, противоречива."""
    pg_session.add(SLAPolicy(name="Противоречивая", first_response_mins=120, resolution_mins=60))
    with pytest.raises(IntegrityError):
        await pg_session.flush()


async def test_sla_norms_must_be_positive(pg_session: AsyncSession) -> None:
    """Нулевой норматив означал бы срок, наступивший в момент создания."""
    pg_session.add(SLAPolicy(name="Нулевая", first_response_mins=0, resolution_mins=0))
    with pytest.raises(IntegrityError):
        await pg_session.flush()


async def test_attachment_size_must_be_positive(pg_session: AsyncSession) -> None:
    """Вложение нулевого размера — признак сбоя загрузки."""
    user = await factories.create_user(pg_session)
    ticket = await factories.create_ticket(pg_session, requester_id=user.id)
    await pg_session.flush()

    pg_session.add(
        Attachment(
            ticket_id=ticket.id,
            author_id=user.id,
            file_name="пустой.txt",
            file_size=0,
            storage_url="s3://bucket/пустой.txt",
        )
    )
    with pytest.raises(IntegrityError):
        await pg_session.flush()


async def test_unknown_notification_channel_rejected(pg_session: AsyncSession) -> None:
    """Канал доставки ограничен перечислением на уровне базы.

    Проверка в схеме pydantic защищает только путь через API; запись из воркера
    или миграции ограничивает уже сама база.
    """
    with pytest.raises(IntegrityError):
        await pg_session.execute(
            text(
                "INSERT INTO notifications (channel, payload, status) "
                "VALUES ('голубиная-почта', 'текст', 'queued')"
            )
        )


async def test_known_notification_channel_accepted(pg_session: AsyncSession) -> None:
    """Запись через ORM проходит CHECK-ограничение."""
    pg_session.add(
        Notification(
            channel=NotificationChannel.EMAIL,
            payload="текст",
            status=NotificationStatus.QUEUED,
        )
    )
    await pg_session.flush()
    stored = (await pg_session.execute(select(Notification))).scalars().one()
    assert stored.channel is NotificationChannel.EMAIL


async def test_enum_stored_as_value_not_member_name(pg_session: AsyncSession) -> None:
    """В базе лежит значение перечисления, а не имя его члена.

    SQLAlchemy по умолчанию пишет имя (``EMAIL``), тогда как CHECK-ограничение
    миграции, ответ API и очередь воркера оперируют значением (``email``).
    Проверка идёт сырым SQL: через ORM подмена не видна — он преобразует
    прочитанное обратно в член перечисления.
    """
    pg_session.add(
        Notification(
            channel=NotificationChannel.WEBHOOK,
            payload="текст",
            status=NotificationStatus.QUEUED,
        )
    )
    await pg_session.flush()

    row = (await pg_session.execute(text("SELECT channel, status FROM notifications"))).one()
    assert row[0] == "webhook"
    assert row[1] == "queued"


# --- Каналы приёма заявок (M13) --------------------------------------------- #


async def test_alert_fingerprint_is_unique(pg_session: AsyncSession) -> None:
    """Два инцидента по одному алерту база не примет.

    Это и есть дедупликация: проверка «сначала посчитаем, потом вставим» между
    двумя своими запросами пропустила бы второй экземпляр воркера.
    """
    user = await factories.create_user(pg_session)
    await factories.create_ticket(pg_session, requester_id=user.id, alert_fingerprint="9f2c1a4b")
    await pg_session.flush()

    with pytest.raises(IntegrityError):
        await factories.create_ticket(
            pg_session, requester_id=user.id, alert_fingerprint="9f2c1a4b"
        )


async def test_tickets_without_alert_are_not_constrained(pg_session: AsyncSession) -> None:
    """Обычные заявки под уникальность не попадают.

    Индекс частичный: иначе вторая заявка с портала столкнулась бы с первой —
    у обеих ``alert_fingerprint`` пуст.
    """
    user = await factories.create_user(pg_session)
    await factories.create_ticket(pg_session, requester_id=user.id)
    await factories.create_ticket(pg_session, requester_id=user.id)
    await pg_session.flush()


async def test_one_chat_links_to_one_account(pg_session: AsyncSession) -> None:
    """Один и тот же собеседник не привязывается дважды.

    Иначе следующее уведомление ушло бы обоим владельцам — или не тому из них.
    """
    first = await factories.create_user(pg_session)
    second = await factories.create_user(pg_session)
    await pg_session.flush()

    for owner in (first, second):
        pg_session.add(
            ChannelLink(channel=ChannelKind.TELEGRAM, external_id="918273645", user_id=owner.id)
        )
    with pytest.raises(IntegrityError):
        await pg_session.flush()


async def test_chat_channel_limited_to_known_kinds(pg_session: AsyncSession) -> None:
    """Канал привязки ограничен перечислением на уровне базы."""
    user = await factories.create_user(pg_session)
    await pg_session.flush()

    with pytest.raises(IntegrityError):
        await pg_session.execute(
            text(
                "INSERT INTO channel_links (channel, external_id, user_id) "
                "VALUES ('голубиная-почта', '1', :user_id)"
            ),
            {"user_id": user.id},
        )


async def test_mattermost_is_a_known_notification_channel(pg_session: AsyncSession) -> None:
    """Канал ``mattermost`` принят CHECK-ограничением.

    Ограничение расширяется миграцией: добавить значение в перечисление Python
    и забыть про базу — способ уронить воркер на первой же отправке.
    """
    pg_session.add(
        Notification(
            channel=NotificationChannel.MATTERMOST,
            payload="текст",
            status=NotificationStatus.QUEUED,
        )
    )
    await pg_session.flush()


# --- Связи с трекерами задач (M12) ------------------------------------------- #


async def test_one_issue_links_to_one_ticket(pg_session: AsyncSession) -> None:
    """Одна задача трекера — одна связь.

    Повторный вебхук о той же задаче не должен заводить вторую строку: дальше
    по ней шли бы два комментария в две заявки.
    """
    user = await factories.create_user(pg_session)
    first = await factories.create_ticket(pg_session, requester_id=user.id)
    second = await factories.create_ticket(pg_session, requester_id=user.id)
    tracker = await factories.create_tracker(pg_session)
    await pg_session.flush()

    await factories.create_link(
        pg_session, ticket_id=first.id, connection_id=tracker.id, external_id="17"
    )
    await pg_session.flush()

    # Фабрика сама делает flush, поэтому нарушение всплывает на ней.
    with pytest.raises(IntegrityError):
        await factories.create_link(
            pg_session, ticket_id=second.id, connection_id=tracker.id, external_id="17"
        )


async def test_links_without_issue_are_not_constrained(pg_session: AsyncSession) -> None:
    """Связи без идентификатора задачи под уникальность не попадают.

    Индекс частичный намеренно: связь заводится до обращения к трекеру, и
    сравнивать между собой ещё не созданные задачи не с чем.
    """
    user = await factories.create_user(pg_session)
    ticket = await factories.create_ticket(pg_session, requester_id=user.id)
    tracker = await factories.create_tracker(pg_session)
    await pg_session.flush()

    for _ in range(2):
        await factories.create_link(
            pg_session, ticket_id=ticket.id, connection_id=tracker.id, external_id=None
        )
    await pg_session.flush()


async def test_operations_die_with_their_link(pg_session: AsyncSession) -> None:
    """Удаление связи уносит её операции.

    Операция без связи бессмысленна: выполнять её некуда, и оставлять в очереди
    значило бы копить работу, которую никто никогда не заберёт.
    """
    user = await factories.create_user(pg_session)
    ticket = await factories.create_ticket(pg_session, requester_id=user.id)
    tracker = await factories.create_tracker(pg_session)
    await pg_session.flush()
    link = await factories.create_link(pg_session, ticket_id=ticket.id, connection_id=tracker.id)
    await pg_session.flush()

    pg_session.add(TrackerOperation(link_id=link.id, kind=OperationKind.ADD_COMMENT, payload="{}"))
    await pg_session.flush()

    await pg_session.delete(link)
    await pg_session.flush()

    rows = await pg_session.execute(select(TrackerOperation))
    assert list(rows.scalars().all()) == []


async def test_unknown_tracker_kind_rejected(pg_session: AsyncSession) -> None:
    """Вид трекера ограничен перечислением на уровне базы."""
    with pytest.raises(IntegrityError):
        await pg_session.execute(
            text(
                "INSERT INTO tracker_connections (code, name, kind, base_url, project) "
                "VALUES ('x', 'X', 'голубиная-почта', 'https://x', 'a/b')"
            )
        )


# --- Время с зоной (DATA-04) ----------------------------------------------- #


async def test_timestamps_round_trip_with_timezone(pg_session: AsyncSession) -> None:
    """Время читается из базы с зоной, а не naive.

    На SQLite это проверить нельзя: он хранит дату строкой без смещения, и в
    быстрых тестах зона проставляется шимом.
    """
    user = await factories.create_user(pg_session)
    ticket = await factories.create_ticket(pg_session, requester_id=user.id)
    await pg_session.flush()
    await pg_session.refresh(ticket)

    assert ticket.created_at.tzinfo is not None
    assert ticket.created_at.utcoffset() == UTC.utcoffset(None)


async def test_server_default_fills_created_at(pg_session: AsyncSession) -> None:
    """Вставка в обход приложения тоже получает отметку времени.

    server_default защищает от записей из миграции, скрипта или psql.
    """
    user = await factories.create_user(pg_session)
    await pg_session.flush()

    await pg_session.execute(
        text(
            "INSERT INTO tickets (subject, body, requester_id, status_id, priority_id) "
            "VALUES ('Заявка из psql', 'Описание проблемы', :uid, 1, 1)"
        ),
        {"uid": str(user.id)},
    )
    created = await pg_session.scalar(
        select(Ticket.created_at).where(Ticket.subject == "Заявка из psql")
    )
    assert created is not None
    assert created.tzinfo is not None


# --- Рабочий календарь (M15) ------------------------------------------------ #


async def test_calendar_in_use_cannot_be_deleted(pg_session: AsyncSession) -> None:
    """Календарь, на который ссылается политика SLA, удалить нельзя.

    Иначе её сроки молча вернулись бы к круглосуточному отсчёту, и никто бы
    этого не заметил до первого разбора нарушений.
    """
    calendar = BusinessCalendar(name=factories.unique("Календарь"), timezone="Europe/Moscow")
    pg_session.add(calendar)
    await pg_session.flush()
    pg_session.add(
        SLAPolicy(
            name=factories.unique("Политика"),
            first_response_mins=60,
            resolution_mins=480,
            calendar_id=calendar.id,
        )
    )
    await pg_session.flush()

    with pytest.raises(IntegrityError):
        await pg_session.execute(
            text("DELETE FROM business_calendars WHERE id = :id"), {"id": calendar.id}
        )


async def test_schedule_dies_with_its_calendar(pg_session: AsyncSession) -> None:
    """Расписание и исключения уходят вместе с календарём.

    Строки расписания без календаря не значат ничего: CASCADE здесь не
    удобство, а отсутствие мусора.
    """
    calendar = BusinessCalendar(name=factories.unique("Календарь"), timezone="Europe/Moscow")
    calendar.workdays.append(CalendarWorkday(weekday=0, starts_at=time(9), ends_at=time(18)))
    calendar.holidays.append(
        CalendarHoliday(day=date(2026, 1, 1), name="Новый год", is_working=False)
    )
    pg_session.add(calendar)
    await pg_session.flush()

    await pg_session.execute(
        text("DELETE FROM business_calendars WHERE id = :id"), {"id": calendar.id}
    )

    left = await pg_session.scalar(
        text("SELECT count(*) FROM calendar_workdays WHERE calendar_id = :id"),
        {"id": calendar.id},
    )
    assert left == 0


async def test_one_exception_per_day(pg_session: AsyncSession) -> None:
    """Две записи на одну дату невозможны.

    Два противоречащих правила на один день неразрешимы, и выбирать между ними
    было бы гаданием.
    """
    calendar = BusinessCalendar(name=factories.unique("Календарь"), timezone="Europe/Moscow")
    pg_session.add(calendar)
    await pg_session.flush()
    pg_session.add(CalendarHoliday(calendar_id=calendar.id, day=date(2026, 1, 1), name="Первая"))
    await pg_session.flush()

    pg_session.add(CalendarHoliday(calendar_id=calendar.id, day=date(2026, 1, 1), name="Вторая"))
    with pytest.raises(IntegrityError):
        await pg_session.flush()


async def test_reversed_interval_is_rejected_by_the_database(pg_session: AsyncSession) -> None:
    """Интервал, кончающийся раньше начала, не вставляется.

    Проверка приложения его уже отвергает; CHECK нужен для вставок в обход —
    из миграции, скрипта или psql.
    """
    calendar = BusinessCalendar(name=factories.unique("Календарь"), timezone="Europe/Moscow")
    pg_session.add(calendar)
    await pg_session.flush()

    with pytest.raises(IntegrityError):
        await pg_session.execute(
            text(
                "INSERT INTO calendar_workdays (calendar_id, weekday, starts_at, ends_at) "
                "VALUES (:id, 0, '18:00', '09:00')"
            ),
            {"id": calendar.id},
        )
