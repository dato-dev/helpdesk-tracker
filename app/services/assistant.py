"""Генеративная помощь сотруднику: черновик ответа и сводка переписки (M14).

Обоснование решений — [ADR-0015](../../docs/adr/0015-generative-assistance.md).
Коротко: модель вызывается только по нажатию сотрудника, её вывод остаётся
черновиком, а сам факт обращения попадает в журнал заявки.

Заявителю обе функции недоступны. Черновик пишется **для** сотрудника и **от**
имени службы поддержки; сводка составляется для того, кто принимает заявку в
работу.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from app.core import metrics
from app.core.config import settings
from app.core.errors import RuleViolationError
from app.domain import audit
from app.domain.assistant import (
    DRAFT_SYSTEM,
    SUMMARY_SYSTEM,
    Message,
    draft_prompt,
    summary_prompt,
    transcript,
)
from app.integrations.llm import LlmError
from app.repositories import tickets as tickets_repo
from app.repositories import triage as triage_repo
from app.services import rate_limit
from app.services import tickets as tickets_service
from app.services.triage import Similar

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from valkey.asyncio import Valkey

    from app.core.deps import CurrentUser
    from app.db.models import Ticket
    from app.integrations.llm import Completer

# Сколько похожих решённых заявок показывать модели. Больше трёх — это уже не
# опора, а пересказ половины архива в каждом запросе.
SIMILAR_LIMIT = 3

# Имена в переписке для модели. Настоящие не нужны: черновик обращается к
# заявителю безлично, а сводка описывает ход работы, а не людей. Заодно из
# запроса уходят имена сотрудников.
_REQUESTER = "Заявитель"
_AGENT = "Поддержка"


@dataclass(frozen=True, slots=True)
class Generated:
    """Ответ модели вместе с тем, на что он опирался.

    ``based_on`` пуст у сводки: она опирается на саму заявку. У черновика это
    заявки, чьи решения видела модель, — сотрудник вправе их проверить, а
    проверить он может только то, что ему назвали.
    """

    text: str
    model: str
    based_on: list[Similar]


async def _guard(valkey: Valkey, user: CurrentUser, kind: str) -> None:
    """Проверить, не исчерпал ли сотрудник свой лимит обращений.

    Ограничение на человека, а не на систему: общий лимит один сотрудник
    выбрал бы за всех. Генерация платная, и зажатая кнопка не должна стоить
    организации счёта.
    """
    allowed = await rate_limit.allow(
        valkey,
        "llm",
        str(user.id),
        settings.LLM_RATE_LIMIT,
        settings.LLM_RATE_WINDOW_SECONDS,
    )
    if not allowed:
        metrics.llm_requests_total.labels(kind=kind, outcome="throttled").inc()
        raise RuleViolationError("Слишком много обращений к модели. Подождите и попробуйте снова")


async def _messages(db: AsyncSession, ticket: Ticket) -> list[Message]:
    """Собрать переписку заявки в виде, пригодном для модели.

    Автор заменяется ролью: модели важно, кто говорит — заявитель или
    поддержка, — а имена в запросе ей ни к чему.
    """
    comments = await tickets_repo.list_comments(db, ticket.id, include_internal=True)
    return [
        Message(
            author=_REQUESTER if item.author_id == ticket.requester_id else _AGENT,
            body=item.body,
            is_internal=item.is_internal,
        )
        for item in comments
    ]


async def _solved(db: AsyncSession, ticket: Ticket) -> list[Similar]:
    """Найти похожие закрытые заявки, чтобы было на что опереться.

    Без вектора заявки соседей не найти — это обычное состояние первых секунд
    её жизни, а не ошибка: черновик тогда пишется по одному тексту обращения.
    """
    if ticket.embedding is None:
        return []

    rows = await triage_repo.labelled_neighbours(
        db, ticket.embedding, exclude_id=ticket.id, limit=SIMILAR_LIMIT
    )
    return [
        Similar(ticket=item, distance=distance)
        for item, distance in rows
        if distance <= settings.TRIAGE_MAX_DISTANCE
    ]


async def _record(
    db: AsyncSession, ticket_id: int, user: CurrentUser, *, kind: str, model: str
) -> None:
    """Записать обращение к модели в журнал заявки.

    Не «автоматическое решение» — решения система здесь не принимает, — а
    выход данных заявителя за периметр. Автор указан настоящий: у отправки
    всегда есть инициатор, и он обязан быть виден.
    """
    await tickets_repo.record_history(
        db,
        tickets_repo.build_history(
            ticket_id,
            actor_id=user.id,
            action=audit.AuditAction.AI_ASSISTED,
            changes=[audit.FieldChange(kind, None, model)],
            changeset_id=uuid.uuid4(),
        ),
    )
    await db.commit()


def _available(completer: Completer | None) -> Completer:
    """Убедиться, что поставщик настроен.

    Ненастроенный — не отказ сервера, а отсутствующая функция: интерфейс кнопку
    не показывает, но запрос мог прийти и мимо него.
    """
    if completer is None:
        raise RuleViolationError("Генеративная модель не настроена")
    return completer


async def _ask(completer: Completer, system: str, prompt: str, *, kind: str) -> str:
    """Спросить модель, посчитав исход."""
    try:
        text = await completer.complete(system, prompt)
    except LlmError as exc:
        metrics.llm_requests_total.labels(kind=kind, outcome="failed").inc()
        logger.warning("Модель не ответила: {reason}", reason=exc)
        raise RuleViolationError(f"Модель недоступна: {exc}") from exc

    metrics.llm_requests_total.labels(kind=kind, outcome="ok").inc()
    return text


async def draft_reply(
    db: AsyncSession,
    valkey: Valkey,
    ticket_id: int,
    user: CurrentUser,
    *,
    completer: Completer | None,
) -> Generated:
    """Составить черновик ответа заявителю по похожим решённым заявкам.

    Возвращает текст, а не комментарий: черновик попадает в поле ввода, откуда
    сотрудник правит и отправляет его сам. Заявителю от системы не уходит
    ничего.
    """
    model = _available(completer)
    ticket = await tickets_service.get_visible(db, ticket_id, user)
    await _guard(valkey, user, "draft")

    similar = await _solved(db, ticket)
    prompt = draft_prompt(
        subject=ticket.subject,
        body=ticket.body,
        conversation=transcript(await _messages(db, ticket), include_internal=True),
        solved=[
            transcript(await _messages(db, item.ticket), include_internal=False) for item in similar
        ],
    )

    text = await _ask(model, DRAFT_SYSTEM, prompt, kind="draft")
    await _record(db, ticket_id, user, kind="draft", model=model.model)

    logger.info(
        "Заявка #{ticket_id}: составлен черновик ответа по {count} похожим заявкам",
        ticket_id=ticket_id,
        count=len(similar),
    )
    return Generated(text=text, model=model.model, based_on=similar)


async def summarize(
    db: AsyncSession,
    valkey: Valkey,
    ticket_id: int,
    user: CurrentUser,
    *,
    completer: Completer | None,
) -> Generated:
    """Составить сводку переписки для принимающего заявку сотрудника.

    Внутренние заметки в сводку входят: её читает сотрудник, который и так
    вправе их видеть, а обсуждение причины обычно и есть самое полезное в
    длинной переписке.
    """
    model = _available(completer)
    ticket = await tickets_service.get_visible(db, ticket_id, user)
    await _guard(valkey, user, "summary")

    messages = await _messages(db, ticket)
    if not messages:
        # Сводить нечего: описание заявки сотрудник читает и так, а обращение к
        # модели ради его пересказа — потраченные деньги.
        raise RuleViolationError("В заявке нет переписки: сводить нечего")

    prompt = summary_prompt(
        subject=ticket.subject,
        body=ticket.body,
        conversation=transcript(messages, include_internal=True),
    )

    text = await _ask(model, SUMMARY_SYSTEM, prompt, kind="summary")
    await _record(db, ticket_id, user, kind="summary", model=model.model)

    logger.info("Заявка #{ticket_id}: составлена сводка переписки", ticket_id=ticket_id)
    return Generated(text=text, model=model.model, based_on=[])
