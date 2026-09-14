"""Правила связи заявки с задачей во внешнем трекере (M12).

Здесь только то, что выражается без обращения к базе и к сети: что считать
допустимым состоянием связи, во что превращать состояние задачи, как выглядит
ссылка на заявку и как найти её в чужом тексте.

Разделение владения описано в [ADR-0012](../../docs/adr/0012-issue-tracker-links.md):
трекер — владелец состояния задачи, система — владелец состояния заявки.
Поэтому функции ниже возвращают *предложение* перехода, а применит его
``services.tickets.change_status`` со своими проверками — или откажет.
"""

from __future__ import annotations

import re
from enum import StrEnum

from app.domain.tickets import TicketStatusCode

__all__ = [
    "REFERENCE_PATTERN",
    "LinkKind",
    "LinkState",
    "OperationKind",
    "OperationStatus",
    "TrackerKind",
    "build_reference",
    "find_ticket_ids",
    "is_echo",
    "issue_body",
    "issue_title",
    "proposed_status",
    "search_query",
]


class TrackerKind(StrEnum):
    """Вид внешнего трекера.

    Отделён от ``ProviderKind`` и ``ChannelKind``: там источники личности и
    способы связаться с человеком, здесь — системы, где живёт работа.
    """

    GITLAB = "gitlab"
    GITHUB = "github"
    JIRA = "jira"


class LinkKind(StrEnum):
    """Что именно связано с заявкой.

    ``merge_request`` покрывает и pull request GitHub: это одна сущность под
    двумя именами, и заводить для неё второе значение значило бы требовать от
    каждого читающего кода помнить, какое из них про какой трекер.
    """

    ISSUE = "issue"
    MERGE_REQUEST = "merge_request"


class LinkState(StrEnum):
    """Состояние связанной задачи на стороне трекера.

    ``unknown`` — не «ошибка», а «мы ещё не знаем»: связь заведена, но ответа
    от трекера пока не было.
    """

    PENDING = "pending"
    OPEN = "open"
    CLOSED = "closed"
    MERGED = "merged"
    UNKNOWN = "unknown"


# Состояния, в которых задача считается завершённой и предлагает перевести
# заявку. ``merged`` здесь потому, что влитая ветка — это и есть «сделано».
COMPLETED_STATES = frozenset({LinkState.CLOSED, LinkState.MERGED})


class OperationKind(StrEnum):
    """Что операция делает в трекере."""

    CREATE_ISSUE = "create_issue"
    ADD_COMMENT = "add_comment"
    CLOSE_ISSUE = "close_issue"


class OperationStatus(StrEnum):
    """Состояние операции в очереди.

    Повторяет модель уведомлений (ARCH-06): захват в работу — переход
    ``queued``/``error`` → ``running`` одним UPDATE с условием на текущее
    значение.
    """

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    DEAD = "dead"


TERMINAL_OPERATION_STATUSES = frozenset({OperationStatus.DONE, OperationStatus.DEAD})

# Состояния, из которых воркер вправе забрать операцию в работу.
CLAIMABLE_OPERATION_STATUSES = frozenset({OperationStatus.QUEUED, OperationStatus.ERROR})


# Префикс ссылки на заявку. Короткий и не встречающийся в обычном тексте: по
# нему разработчик в трекере понимает, откуда пришла задача, а мы — находим
# свои задачи поиском, когда связь потерялась.
REFERENCE_PREFIX = "HD"

# Ссылка целиком: HD-123. Границы слова обязательны — иначе «SHD-12» и
# «HD-123456» в чужом тексте сойдут за наши номера.
REFERENCE_PATTERN = re.compile(rf"\b{REFERENCE_PREFIX}-(\d+)\b")

# Верхняя граница номера. Номер заявки — bigint, но подряд идущие цифры в
# чужом тексте бывают любыми, и превращать «HD-99999999999999999999» в
# обращение к базе незачем.
_MAX_TICKET_ID = 2**63 - 1

# Предел длины заголовка задачи. У GitLab 255, у Jira 255, у GitHub 256 —
# берём наименьший общий, чтобы не выяснять это по отказу при создании.
MAX_TITLE = 255


def build_reference(ticket_id: int) -> str:
    """Собрать ссылку на заявку для вставки в трекер."""
    return f"{REFERENCE_PREFIX}-{ticket_id}"


def find_ticket_ids(*texts: str | None) -> list[int]:
    """Найти номера заявок в тексте — в описании задачи, ветки, merge request.

    Порядок сохраняется, повторы схлопываются: один и тот же номер обычно
    упомянут и в заголовке, и в описании, а завести связь он должен один раз.
    """
    found: list[int] = []
    for text in texts:
        if not text:
            continue
        for raw in REFERENCE_PATTERN.findall(text):
            ticket_id = int(raw)
            if ticket_id > _MAX_TICKET_ID or ticket_id in found:
                continue
            found.append(ticket_id)
    return found


def search_query(ticket_id: int) -> str:
    """Собрать запрос, которым задача ищется в трекере по ссылке на заявку.

    Нужен перед созданием: операция могла выполниться, а ответ — потеряться, и
    повтор завёл бы вторую задачу. Поиск по ссылке — последний рубеж на случай,
    когда и связь в базе не сохранилась.
    """
    return build_reference(ticket_id)


def issue_title(ticket_id: int, subject: str) -> str:
    """Собрать заголовок задачи.

    Номер заявки идёт в заголовок ради человека, который смотрит список задач;
    связь он не хранит — её хранит ``ticket_links``. Заголовок правят, и
    разбирать его обратно было бы ошибкой.
    """
    reference = build_reference(ticket_id)
    # Минус разделяющий пробел: иначе предел превышался бы ровно на него.
    room = MAX_TITLE - len(reference) - 1
    return f"{reference} {subject.strip()[:room]}".strip()


def issue_body(ticket_id: int, body: str, ticket_url: str) -> str:
    """Собрать описание задачи.

    Ссылка на заявку — и адресом, и в виде ``HD-123``: по адресу переходит
    человек, а по метке задача находится поиском.
    """
    return "\n\n".join(
        [
            body.strip(),
            "---",
            f"Заявка {build_reference(ticket_id)}: {ticket_url}",
        ]
    )


def proposed_status(state: LinkState, *, current: TicketStatusCode) -> TicketStatusCode | None:
    """Предложить статус заявки по состоянию связанной задачи.

    ``None`` означает «менять нечего»: состояние не завершающее либо заявка уже
    там, куда её предлагают перевести.

    Завершённая задача предлагает ``resolved``, а не ``closed``. Разработчик
    знает, что починил; знает ли это заявитель — вопрос отдельный, и закрытие
    остаётся за человеком.

    Переоткрытая задача возвращает заявку в работу, но только из ``resolved``:
    заявку, которую заявитель уже подтвердил и закрыл, внешняя система
    воскрешать не должна.
    """
    if state in COMPLETED_STATES:
        if current in {TicketStatusCode.RESOLVED, TicketStatusCode.CLOSED}:
            return None
        return TicketStatusCode.RESOLVED

    if state is LinkState.OPEN and current is TicketStatusCode.RESOLVED:
        return TicketStatusCode.IN_PROGRESS

    return None


def is_echo(author_id: str | None, *, our_account_id: str | None) -> bool:
    """Проверить, не наше ли это собственное действие вернулось вебхуком.

    Второй рубеж защиты от петли. Первый — журнал созданного нами: он точнее, но
    не покрывает объекты, заведённые до подключения интеграции. Этот покрывает,
    но ошибается, если человек ходит в трекер тем же служебным токеном, — и
    потому одного его тоже мало.
    """
    if author_id is None or our_account_id is None:
        return False
    return author_id == our_account_id
